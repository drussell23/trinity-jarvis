"""Reasoning-stream progress and adaptive think budgets (heavy-reasoner slice).

Why this exists
---------------
A live probe of Kimi K3 on DoubleWord realtime (2026-11-06) streamed 936 thinking
chunks over 195 s before the first answer token, then answered in 12 s. Three
things in the stack were misaligned with that shape:

* **Parsing.** The SSE reader recognised thinking only under ``delta.reasoning``;
  K3 sends it as ``delta.reasoning_content``. The stream looked like 195 s of
  bytes carrying no progress.
* **Timing.** The cognitive-stall watchdog used one flat budget (90 s) for every
  model, and the attempt budget gave a heavy model ``30 s × 2.5 = 75 s``. A
  binary heavy multiplier cannot fit a model whose thinking takes minutes.
* **Judgement.** A timed-out call was zero-shot quarantined as "unusable", and
  promotion demanded sub-200 ms latency: both read a model's *thinking time* as
  ill health.

This module is the single authority for those three concerns. The stream reader
(``DoublewordProvider``), the budget computations (``CandidateGenerator``), the
promotion ledger and the catalog classifier all consult it, so each rule is
defined once.

Design
------
* :func:`split_delta` normalises one SSE ``delta`` into answer text and thinking
  text, whatever field or shape the provider uses (string, list of parts, dict).
  The field registry is extensible by env without code changes.
* :class:`ReasoningStreamState` is the per-stream state machine
  (AWAITING → REASONING → ANSWERING). It answers "is this stream making
  progress", "how long has it been thinking", and "has it exceeded its budget".
  Interleaving is handled: once the answer has started, later thinking deltas
  are progress, never a stall.
* :class:`ReasoningLatencyLedger` learns, per model, robust envelopes of think
  time and answer time using the existing ``_RobustState`` estimator from
  ``dw_ttft_observer`` (EWMA log-median plus log-MAD; a single outlier moves it
  by a bounded step). A stream cut while still thinking is a **censored**
  observation: a lower bound on that model's think time, which raises the next
  budget instead of being discarded.
* Budgets are derived, never declared: the floor is the operator's existing
  ``JARVIS_DW_COGNITIVE_STALL_S``; the cold-start prior scales it by the existing
  heavy-model TTFT scalar; evidence (learned envelope, censored bound) takes over
  as soon as it exists; the existing thinking-aware TTFT knob
  (``JARVIS_STREAM_RUPTURE_TIMEOUT_THINKING_S``) is the hard ceiling.

Every public function NEVER raises; a fault degrades to the legacy behaviour.
"""
from __future__ import annotations

import enum
import json
import logging
import math
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SCHEMA_VERSION = "reasoning_latency.1"

# ---------------------------------------------------------------------------
# Delta normalisation
# ---------------------------------------------------------------------------

#: Field names providers use for streamed thinking. ``reasoning`` (DoubleWord's
#: Qwen family), ``reasoning_content`` (Moonshot Kimi, DeepSeek), and
#: ``reasoning_details`` (list of parts) are observed; ``thinking`` covers the
#: Anthropic-style name. Extend with ``JARVIS_DW_REASONING_DELTA_FIELDS``.
_BASE_REASONING_FIELDS: Tuple[str, ...] = (
    "reasoning", "reasoning_content", "reasoning_details", "thinking",
)
#: Keys under which a structured thinking part carries its text.
_PART_TEXT_KEYS: Tuple[str, ...] = ("text", "content", "thinking", "summary")


def reasoning_delta_fields() -> Tuple[str, ...]:
    """The thinking-field registry: built-ins plus ``JARVIS_DW_REASONING_DELTA_FIELDS``
    (CSV, appended; never replaces the built-ins). Re-read at call time."""
    fields = list(_BASE_REASONING_FIELDS)
    try:
        for f in os.environ.get("JARVIS_DW_REASONING_DELTA_FIELDS", "").split(","):
            f = f.strip()
            if f and f not in fields and f != "content":
                fields.append(f)
    except Exception:  # noqa: BLE001
        pass
    return tuple(fields)


def _text_of(value: Any, _depth: int = 0) -> str:
    """Text carried by a delta value of any observed shape. Bounded recursion so a
    pathological payload cannot recurse without limit."""
    if value is None or _depth > 4:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for k in _PART_TEXT_KEYS:
            v = value.get(k)
            if isinstance(v, str) and v:
                return v
        return ""
    if isinstance(value, (list, tuple)):
        return "".join(_text_of(v, _depth + 1) for v in value)
    return ""


@dataclass(frozen=True)
class DeltaParts:
    """One SSE delta split into the answer text and the thinking text."""
    content: str = ""
    reasoning: str = ""

    @property
    def progress(self) -> bool:
        """True when the delta carries any model output (thinking or answer)."""
        return bool(self.content or self.reasoning)


_EMPTY = DeltaParts()


def split_delta(delta: Any) -> DeltaParts:
    """Normalise one ``choices[0].delta`` into :class:`DeltaParts`. Both parts may
    be non-empty (a provider that interleaves in one chunk). NEVER raises."""
    try:
        if not isinstance(delta, dict):
            return _EMPTY
        content = _text_of(delta.get("content"))
        reasoning = "".join(_text_of(delta.get(f)) for f in reasoning_delta_fields())
        if not content and not reasoning:
            return _EMPTY
        return DeltaParts(content=content, reasoning=reasoning)
    except Exception:  # noqa: BLE001
        return _EMPTY


def delta_of(chunk: Any) -> Dict[str, Any]:
    """The first choice's ``delta`` from a parsed SSE chunk ({} when absent)."""
    try:
        choices = chunk.get("choices") if isinstance(chunk, dict) else None
        first = choices[0] if choices else {}
        d = first.get("delta") if isinstance(first, dict) else None
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def finish_reason_of(chunk: Any) -> str:
    """The first choice's ``finish_reason`` ("" while the stream runs)."""
    try:
        choices = chunk.get("choices") if isinstance(chunk, dict) else None
        first = choices[0] if choices else {}
        return str((first.get("finish_reason") if isinstance(first, dict) else "") or "")
    except Exception:  # noqa: BLE001
        return ""


# ---------------------------------------------------------------------------
# SSE framing (the one reader every DoubleWord stream uses)
# ---------------------------------------------------------------------------

class _SSEMark:
    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<sse {self.name}>"


#: The stream is over: ``data: [DONE]`` or the connection's end.
SSE_DONE = _SSEMark("done")
#: A line that carries no event: blank, a comment / keep-alive (``: ping``),
#: or another SSE field (``event:``, ``id:``, ``retry:``).
SSE_SKIP = _SSEMark("skip")
#: A ``data:`` line whose payload is not a JSON object.
SSE_MALFORMED = _SSEMark("malformed")


def parse_sse_line(line: Any) -> Any:
    """One line of an OpenAI-style SSE stream: the parsed chunk (a dict), or
    :data:`SSE_DONE` / :data:`SSE_SKIP` / :data:`SSE_MALFORMED`.

    Accepts ``data:`` with or without the space DoubleWord sends, bytes or
    text. NEVER raises."""
    try:
        text = line.decode("utf-8", errors="replace") if isinstance(line, (bytes, bytearray)) \
            else str(line)
        text = text.strip()
        if not text.startswith("data:"):
            return SSE_SKIP
        data = text[5:].strip()
        if data == "[DONE]":
            return SSE_DONE
        if not data:
            return SSE_SKIP
        chunk = json.loads(data)
        return chunk if isinstance(chunk, dict) else SSE_MALFORMED
    except Exception:  # noqa: BLE001 -- a bad line is data about the stream, not a fault
        return SSE_MALFORMED


async def read_sse_chunk(content: Any, timeout_s: float) -> Any:
    """The next event of a streaming response body (*content*: aiohttp's
    ``resp.content``), waiting at most *timeout_s* for its line: a parsed
    chunk, or one of the ``SSE_*`` marks (end of body is :data:`SSE_DONE`).

    Raises ``asyncio.TimeoutError`` when no line arrives in time -- the
    caller decides what a silence of that length means (first token, or
    inter-chunk stall) and must close the response."""
    import asyncio

    line = await asyncio.wait_for(content.readline(), timeout=timeout_s)
    if not line:
        return SSE_DONE
    return parse_sse_line(line)


@dataclass
class StreamedToolCall:
    """One tool call assembled from streamed ``delta.tool_calls`` fragments."""
    index: int
    call_id: str = ""
    name: str = ""
    arguments: str = ""

    def parsed_arguments(self) -> Dict[str, Any]:
        """The arguments as a JSON object. Raises ``ValueError`` when they
        are not one (a truncated or invalid stream must not be guessed at)."""
        raw = self.arguments.strip() or "{}"
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise ValueError(f"tool {self.name!r} arguments are not a JSON object")
        return value

    def partial_string(self, key: str) -> Tuple[str, bool]:
        """The string argument *key* as far as it has arrived: ``(text so
        far, complete)`` -- :func:`partial_string_argument`."""
        return partial_string_argument(self.arguments, key)


_JSON_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


def partial_string_argument(raw: str, key: str) -> Tuple[str, bool]:
    """The value of the top-level string field *key* in *raw* -- the text of
    a JSON object that may still be arriving -- decoded as far as it has
    come, and whether its closing quote has arrived. ``("", False)`` while
    the key has not appeared (or its value is not a string). A field inside
    a nested value, or a key's name inside another string, is never taken
    for it; an escape not yet complete is left for the next fragment.

    What lets a tool argument the user will HEAR (the fast brain's "say") be
    spoken while the call is still being written."""
    depth, i, n = 0, 0, len(raw or "")
    expect_key, current_key = False, None
    while i < n:
        c = raw[i]
        if c == '"':
            text, end, complete = _scan_string(raw, i + 1)
            if depth == 1 and expect_key:
                current_key, expect_key = text, False
            elif depth == 1 and current_key == key:
                return text, complete
            if not complete:
                return "", False
            i = end
            continue
        if c in "{[":
            depth += 1
            expect_key = depth == 1 and c == "{"
        elif c in "}]":
            depth -= 1
        elif c == "," and depth == 1:
            expect_key, current_key = True, None
        elif c == ":" and depth == 1:
            pass
        elif depth == 1 and not c.isspace() and current_key == key:
            return "", False                       # the value is not a string
        i += 1
    return "", False


def _scan_string(raw: str, i: int) -> Tuple[str, int, bool]:
    """Decode the JSON string whose body starts at *i*: (text, index after
    its closing quote, complete)."""
    out: List[str] = []
    n = len(raw)
    while i < n:
        c = raw[i]
        if c == '"':
            return "".join(out), i + 1, True
        if c == "\\":
            if i + 1 >= n:
                break                               # the escape is still arriving
            e = raw[i + 1]
            if e == "u":
                code = raw[i + 2:i + 6]
                if len(code) < 4:
                    break
                try:
                    out.append(chr(int(code, 16)))
                except ValueError:
                    out.append(code)
                i += 6
                continue
            out.append(_JSON_ESCAPES.get(e, e))
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out), n, False


class ToolCallAssembler:
    """Collects ``delta.tool_calls`` fragments (OpenAI streaming shape: an
    ``index`` per call, the id and name once, the arguments in pieces) into
    whole calls. NEVER raises while feeding."""

    def __init__(self) -> None:
        self._calls: Dict[int, StreamedToolCall] = {}

    def feed(self, delta: Any) -> bool:
        """Take one delta; True when it carried a tool-call fragment."""
        try:
            parts = delta.get("tool_calls") if isinstance(delta, dict) else None
            if not isinstance(parts, list) or not parts:
                return False
            for part in parts:
                if not isinstance(part, dict):
                    continue
                try:
                    index = int(part.get("index", len(self._calls)) or 0)
                except (TypeError, ValueError):
                    index = len(self._calls)
                call = self._calls.setdefault(index, StreamedToolCall(index=index))
                if part.get("id"):
                    call.call_id = str(part["id"])
                fn = part.get("function") if isinstance(part.get("function"), dict) else {}
                if fn.get("name"):
                    call.name += str(fn["name"]) if call.name != str(fn["name"]) else ""
                args = fn.get("arguments")
                if isinstance(args, str):
                    call.arguments += args
                elif isinstance(args, dict):  # a provider that sends them whole
                    call.arguments = json.dumps(args)
            return True
        except Exception:  # noqa: BLE001
            return False

    @property
    def seen(self) -> bool:
        return bool(self._calls)

    def calls(self) -> Tuple[StreamedToolCall, ...]:
        return tuple(self._calls[i] for i in sorted(self._calls))


# ---------------------------------------------------------------------------
# Per-stream state machine
# ---------------------------------------------------------------------------


class StreamPhase(str, enum.Enum):
    AWAITING = "awaiting"     # no model output yet (queue, prefill, network)
    REASONING = "reasoning"   # thinking, no answer text yet
    ANSWERING = "answering"   # answer text has started (thinking may continue)


class ReasoningStreamState:
    """Progress tracker for one streamed completion.

    Times are caller-supplied monotonic seconds, so the class is pure and
    deterministic under test. Edge cases, by construction:

    * Thinking stops and no answer starts: no new progress, so the transport
      watchdog (inter-chunk timeout, armed once progress began) ruptures the
      stream; this class never reports a stall for silence it cannot see.
    * Thinking and answer interleave: the first answer byte moves the phase to
      ANSWERING for good; later thinking deltas count as progress only.
    * A chunk carrying both: thinking is noted first, then the answer, so the
      measured think time is zero rather than negative.
    """

    __slots__ = (
        "started_at", "first_progress_at", "first_reasoning_at", "first_content_at",
        "last_progress_at", "reasoning_chunks", "content_chunks", "reasoning_chars",
        "completed",
    )

    def __init__(self, started_at: float) -> None:
        self.started_at = float(started_at)
        self.first_progress_at: Optional[float] = None
        self.first_reasoning_at: Optional[float] = None
        self.first_content_at: Optional[float] = None
        self.last_progress_at: Optional[float] = None
        self.reasoning_chunks = 0
        self.content_chunks = 0
        self.reasoning_chars = 0
        self.completed = False

    def observe(self, parts: DeltaParts, now: float) -> None:
        if not parts.progress:
            return
        if self.first_progress_at is None:
            self.first_progress_at = now
        if parts.reasoning:
            if self.first_reasoning_at is None:
                self.first_reasoning_at = now
            self.reasoning_chunks += 1
            self.reasoning_chars += len(parts.reasoning)
        if parts.content:
            if self.first_content_at is None:
                self.first_content_at = now
            self.content_chunks += 1
        self.last_progress_at = now

    def mark_completed(self) -> None:
        self.completed = True

    @property
    def phase(self) -> StreamPhase:
        if self.first_content_at is not None:
            return StreamPhase.ANSWERING
        if self.first_reasoning_at is not None:
            return StreamPhase.REASONING
        return StreamPhase.AWAITING

    @property
    def progress_started(self) -> bool:
        return self.first_progress_at is not None

    @property
    def reasoning_seen(self) -> bool:
        return self.first_reasoning_at is not None

    @property
    def content_seen(self) -> bool:
        return self.first_content_at is not None

    def think_elapsed_s(self, now: float) -> float:
        """Seconds spent thinking so far (or in total, once the answer started)."""
        if self.first_reasoning_at is None:
            return 0.0
        end = self.first_content_at if self.first_content_at is not None else now
        return max(0.0, end - self.first_reasoning_at)

    def think_s(self) -> Optional[float]:
        """Completed think duration, or None if the model did not think."""
        if self.first_reasoning_at is None or self.first_content_at is None:
            return None
        return max(0.0, self.first_content_at - self.first_reasoning_at)

    def answer_s(self, now: float) -> Optional[float]:
        """Seconds from the first answer byte to ``now`` (None before the answer)."""
        if self.first_content_at is None:
            return None
        return max(0.0, now - self.first_content_at)

    def stalled(self, now: float, budget_s: float) -> bool:
        """True when still thinking with no answer past ``budget_s`` (0 disables)."""
        return (
            budget_s > 0
            and self.phase is StreamPhase.REASONING
            and self.think_elapsed_s(now) > budget_s
        )

    def cut_while_reasoning(self) -> bool:
        """The stream ended (any cause) while still thinking: a censored sample."""
        return not self.completed and self.phase is StreamPhase.REASONING

    def rupture_phase(self) -> str:
        """Watchdog phase label: before any output it is the first-token wait; after
        output began (thinking or answer) a silence is an inter-chunk stall."""
        return "inter_chunk" if self.progress_started else "ttft"


# ---------------------------------------------------------------------------
# Per-model latency ledger (learned think and answer envelopes)
# ---------------------------------------------------------------------------


def _ttft_observer_math():
    """The shared robust estimator and its tunables (single source of truth)."""
    from backend.core.ouroboros.governance import dw_ttft_observer as _o
    return _o


def _ledger_path() -> Path:
    return Path(os.environ.get(
        "JARVIS_DW_REASONING_LATENCY_PATH", ".jarvis/dw_reasoning_latency.json",
    ).strip() or ".jarvis/dw_reasoning_latency.json")


def _censored_growth() -> float:
    """``JARVIS_DW_REASONING_CENSORED_GROWTH`` (default 1.5, must exceed 1): how far
    past a censored think time the next budget reaches. Geometric growth bounded
    by the ceiling, so a model in a genuine reasoning loop converges on the
    ceiling and cascades there instead of growing without limit."""
    try:
        g = float(os.environ.get("JARVIS_DW_REASONING_CENSORED_GROWTH", "1.5"))
        return g if g > 1.0 and math.isfinite(g) else 1.5
    except (TypeError, ValueError):
        return 1.5


class _ModelLatency:
    __slots__ = ("think", "answer", "censored_s", "max_think_s", "updated_unix",
                 "last_cut_op")

    def __init__(self) -> None:
        o = _ttft_observer_math()
        self.think = o._RobustState()
        self.answer = o._RobustState()
        self.censored_s = 0.0
        self.max_think_s = 0.0
        self.updated_unix = 0.0
        self.last_cut_op = ""

    def to_json(self) -> Dict[str, Any]:
        st = lambda s: {"lm": s.lm, "scale": s.scale, "n": s.n}  # noqa: E731
        return {"think": st(self.think), "answer": st(self.answer),
                "censored_s": self.censored_s, "max_think_s": self.max_think_s,
                "updated_unix": self.updated_unix}

    @classmethod
    def from_json(cls, raw: Dict[str, Any]) -> "_ModelLatency":
        m = cls()
        for name in ("think", "answer"):
            s = raw.get(name) or {}
            tgt = getattr(m, name)
            tgt.lm = float(s.get("lm", 0.0))
            tgt.scale = max(0.0, float(s.get("scale", 0.0)))
            tgt.n = max(0, int(s.get("n", 0)))
        m.censored_s = max(0.0, float(raw.get("censored_s", 0.0)))
        m.max_think_s = max(0.0, float(raw.get("max_think_s", 0.0)))
        m.updated_unix = float(raw.get("updated_unix", 0.0))
        return m


class ReasoningLatencyLedger:
    """Learned per-model think and answer envelopes, persisted atomically.

    Samples are in milliseconds inside the estimator (the shared
    ``_RobustState`` floors at 1 ms) and seconds at this API."""

    def __init__(self, path: Optional[Path] = None) -> None:
        self._path = path
        self._models: Dict[str, _ModelLatency] = {}
        self._lock = threading.RLock()
        self._loaded = False

    # -- persistence -------------------------------------------------------
    def _resolved_path(self) -> Path:
        return self._path or _ledger_path()

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        with self._lock:
            if self._loaded:
                return
            self._loaded = True
            try:
                p = self._resolved_path()
                if p.exists():
                    data = json.loads(p.read_text(encoding="utf-8"))
                    if data.get("schema") == SCHEMA_VERSION:
                        for mid, raw in (data.get("models") or {}).items():
                            self._models[str(mid)] = _ModelLatency.from_json(raw)
            except Exception:  # noqa: BLE001 — a corrupt file starts the ledger fresh
                logger.warning("[ReasoningLatency] state unreadable; starting fresh")

    def _save(self) -> None:
        try:
            payload = {"schema": SCHEMA_VERSION,
                       "models": {k: v.to_json() for k, v in self._models.items()}}
            _ttft_observer_math()._atomic_write(
                self._resolved_path(), json.dumps(payload, indent=1, sort_keys=True),
            )
        except Exception:  # noqa: BLE001 — persistence is best-effort
            logger.debug("[ReasoningLatency] save failed", exc_info=True)

    def _rec(self, model_id: str) -> _ModelLatency:
        rec = self._models.get(model_id)
        if rec is None:
            rec = self._models[model_id] = _ModelLatency()
        return rec

    # -- input -------------------------------------------------------------
    def record_completed(self, model_id: str, think_s: Optional[float],
                         answer_s: Optional[float]) -> None:
        """A stream that reached its answer. ``think_s`` None = the model did not
        think (nothing learned about thinking). NEVER raises."""
        if not model_id:
            return
        try:
            self._ensure_loaded()
            alpha = _ttft_observer_math()._forecast_alpha()
            with self._lock:
                rec = self._rec(model_id)
                if think_s is not None and think_s >= 0 and math.isfinite(think_s):
                    rec.think.update(think_s * 1000.0, alpha)
                    rec.max_think_s = max(rec.max_think_s, think_s)
                    if think_s >= rec.censored_s:
                        rec.censored_s = 0.0   # the lower bound is superseded
                if answer_s is not None and answer_s >= 0 and math.isfinite(answer_s):
                    rec.answer.update(answer_s * 1000.0, alpha)
                rec.updated_unix = time.time()
                self._save()
        except Exception:  # noqa: BLE001
            pass

    def record_censored(self, model_id: str, think_s: float, op_id: str = "") -> None:
        """The stream ended while the model was still thinking: its think time on
        this prompt is at least ``think_s``. NEVER raises."""
        if not model_id:
            return
        try:
            if not (think_s > 0 and math.isfinite(think_s)):
                return
            self._ensure_loaded()
            with self._lock:
                rec = self._rec(model_id)
                rec.censored_s = max(rec.censored_s, think_s)
                rec.max_think_s = max(rec.max_think_s, think_s)
                rec.last_cut_op = str(op_id or "")
                rec.updated_unix = time.time()
                self._save()
            logger.info("[ReasoningLatency] censored think sample model=%s >= %.1fs op=%s",
                        model_id, think_s, str(op_id)[:24])
        except Exception:  # noqa: BLE001
            pass

    # -- queries -----------------------------------------------------------
    def _get(self, model_id: str) -> Optional[_ModelLatency]:
        if not model_id:
            return None
        self._ensure_loaded()
        with self._lock:
            return self._models.get(model_id)

    def has_reasoning_evidence(self, model_id: str) -> bool:
        rec = self._get(model_id)
        return bool(rec and (rec.think.n > 0 or rec.censored_s > 0))

    def _envelope_s(self, state: Any) -> Optional[float]:
        o = _ttft_observer_math()
        _base, _band, ceil = state.envelope(o._forecast_k(), o._mad_consistency_const())
        return None if ceil is None else ceil / 1000.0

    def think_envelope_s(self, model_id: str) -> Optional[float]:
        rec = self._get(model_id)
        return None if rec is None else self._envelope_s(rec.think)

    def answer_envelope_s(self, model_id: str) -> Optional[float]:
        rec = self._get(model_id)
        return None if rec is None else self._envelope_s(rec.answer)

    def typical_think_s(self, model_id: str) -> Optional[float]:
        """Robust typical think time: the learned median once estimable, else the
        largest think time observed so far (completed or censored)."""
        rec = self._get(model_id)
        if rec is None:
            return None
        base = rec.think.baseline()
        if base is not None:
            return base / 1000.0
        return rec.max_think_s or None

    def censored_s(self, model_id: str) -> float:
        rec = self._get(model_id)
        return rec.censored_s if rec else 0.0

    def was_cut_while_reasoning(self, model_id: str, op_id: str) -> bool:
        """True when this op's stream for ``model_id`` was cut mid-thought. Accepts a
        truncated op id (callers log short ids)."""
        rec = self._get(model_id)
        if not rec or not rec.last_cut_op or not op_id:
            return False
        a, b = rec.last_cut_op, str(op_id)
        return a.startswith(b) or b.startswith(a)


_LEDGER: Optional[ReasoningLatencyLedger] = None
_LEDGER_LOCK = threading.Lock()


def get_reasoning_latency_ledger() -> ReasoningLatencyLedger:
    global _LEDGER
    if _LEDGER is None:
        with _LEDGER_LOCK:
            if _LEDGER is None:
                _LEDGER = ReasoningLatencyLedger()
    return _LEDGER


def reset_reasoning_latency_ledger_for_tests(
    ledger: Optional[ReasoningLatencyLedger] = None,
) -> None:
    global _LEDGER
    with _LEDGER_LOCK:
        _LEDGER = ledger


# ---------------------------------------------------------------------------
# Model classification (shared by budgets, promotion and routing)
# ---------------------------------------------------------------------------


def _min_effort_floor(model_id: str) -> str:
    """The reasoning-effort floor the provider already resolves (catalog, learned
    profile, static map). "none" when unknown."""
    try:
        from backend.core.ouroboros.governance.doubleword_provider import (
            _dw_model_min_effort, _EFFORT_ORDER,
        )
        floor = _dw_model_min_effort(model_id)
        return floor if floor in _EFFORT_ORDER else "none"
    except Exception:  # noqa: BLE001
        return "none"


def _top_effort() -> str:
    try:
        from backend.core.ouroboros.governance.doubleword_provider import _EFFORT_ORDER
        return _EFFORT_ORDER[-1]
    except Exception:  # noqa: BLE001
        return "high"


def is_reasoning_model(model_id: str) -> bool:
    """The model thinks before answering: observed thinking, or a provider-declared
    floor above "none" (it cannot turn thinking off)."""
    if not model_id:
        return False
    try:
        if get_reasoning_latency_ledger().has_reasoning_evidence(model_id):
            return True
    except Exception:  # noqa: BLE001
        pass
    return _min_effort_floor(model_id) != "none"


def is_deep_reasoner(model_id: str) -> bool:
    """The model's thinking routinely outlasts the default stall budget, or it is
    locked at the top reasoning effort. Such a model cannot meet latency-shaped
    gates (sub-second promotion, reflex routes) by construction, so it is judged by
    success rate and admitted only where deep thinking is affordable."""
    if not model_id:
        return False
    if _min_effort_floor(model_id) == _top_effort():
        return True
    try:
        from backend.core.ouroboros.governance.stream_rupture import (
            cognitive_stall_timeout_s,
        )
        base = cognitive_stall_timeout_s()
        typical = get_reasoning_latency_ledger().typical_think_s(model_id)
        return bool(base > 0 and typical is not None and typical > base)
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# Budgets
# ---------------------------------------------------------------------------


def _heavy_prior_scalar(model_id: str) -> float:
    """The existing heavy-model TTFT scalar for heavy models, else 1.0. Reuses the
    candidate generator's predicate and knob (single source of truth)."""
    try:
        from backend.core.ouroboros.governance import candidate_generator as cg
        if cg._is_heavy_model(model_id):
            s = cg._envf_or_default("JARVIS_PRIMARY_HEAVY_TTFT_SCALAR",
                                    cg._PRIMARY_HEAVY_TTFT_SCALAR_DEFAULT)
            return s if s >= 1.0 and math.isfinite(s) else 1.0
    except Exception:  # noqa: BLE001
        pass
    return 1.0


def think_budget_s(model_id: str) -> float:
    """Seconds a model may think with no answer before the cognitive-stall watchdog
    fires. 0 disables the watchdog (operator opt-out preserved).

        floor    = JARVIS_DW_COGNITIVE_STALL_S               (existing knob)
        prior    = floor × heavy TTFT scalar (heavy reasoners, before evidence)
        learned  = robust think-time envelope ceiling        (once estimable)
        censored = largest cut-while-thinking time × growth  (lower-bound evidence)
        budget   = min(max(floor, prior, learned, censored), ceiling)
        ceiling  = JARVIS_STREAM_RUPTURE_TIMEOUT_THINKING_S  (existing knob)

    NEVER raises; any fault returns the floor (the legacy behaviour)."""
    try:
        from backend.core.ouroboros.governance.stream_rupture import (
            cognitive_stall_timeout_s, stream_rupture_timeout_s,
        )
        floor = cognitive_stall_timeout_s()
    except Exception:  # noqa: BLE001
        return 90.0
    if floor <= 0:
        return 0.0
    try:
        if not model_id or not is_reasoning_model(model_id):
            return floor
        led = get_reasoning_latency_ledger()
        candidates = [floor, floor * _heavy_prior_scalar(model_id)]
        learned = led.think_envelope_s(model_id)
        if learned is not None:
            candidates.append(learned)
        cens = led.censored_s(model_id)
        if cens > 0:
            candidates.append(cens * _censored_growth())
        ceiling = stream_rupture_timeout_s(thinking_enabled=True)
        budget = max(candidates)
        if ceiling > floor:
            budget = min(budget, ceiling)
        return max(floor, budget)
    except Exception:  # noqa: BLE001
        return floor


def attempt_runway_s(model_id: str, legacy_budget_s: float) -> float:
    """Wall-clock runway one attempt on ``model_id`` needs. For a reasoning model it
    is its think budget plus its answer phase (learned envelope, or the legacy
    budget before evidence); otherwise the legacy budget unchanged. The callers
    still clamp the result by the op's own deadline and fallback reserve."""
    try:
        legacy = max(0.0, float(legacy_budget_s))
        if not model_id or not is_reasoning_model(model_id):
            return legacy
        think = think_budget_s(model_id)
        if think <= 0:
            return legacy
        answer = get_reasoning_latency_ledger().answer_envelope_s(model_id)
        return max(legacy, think + (answer if answer is not None else legacy))
    except Exception:  # noqa: BLE001
        return float(legacy_budget_s or 0.0)


# ---------------------------------------------------------------------------
# Route policy for deep reasoners
# ---------------------------------------------------------------------------


def reasoner_route_eligible(route_value: str, *, dw_rt_denied: bool = False) -> bool:
    """Where a deep reasoner may serve, given that it thinks for minutes:

      * COMPLEX               → yes (planning and multi-file work: its home)
      * STANDARD              → only as failover when DW realtime is denied
      * IMMEDIATE / VOICE     → no (first-token SLA)
      * BACKGROUND / SPECULATIVE → no (bulk thinking spend defeats the cheap lane)

    Pure; NEVER raises."""
    try:
        rv = str(route_value or "").strip().lower()
        if rv == "complex":
            return True
        if rv == "standard":
            return bool(dw_rt_denied)
        return False
    except Exception:  # noqa: BLE001
        return False


__all__ = [
    "DeltaParts", "split_delta", "delta_of", "finish_reason_of", "reasoning_delta_fields",
    "SSE_DONE", "SSE_SKIP", "SSE_MALFORMED", "parse_sse_line", "read_sse_chunk",
    "StreamedToolCall", "ToolCallAssembler", "partial_string_argument",
    "StreamPhase", "ReasoningStreamState",
    "ReasoningLatencyLedger", "get_reasoning_latency_ledger",
    "reset_reasoning_latency_ledger_for_tests",
    "is_reasoning_model", "is_deep_reasoner",
    "think_budget_s", "attempt_runway_s", "reasoner_route_eligible",
]
