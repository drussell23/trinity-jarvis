"""
promise_audit - what JARVIS said it would go on doing, against what its turn left running.

WHY
---
2026-11-30 00:00, live: asked to watch Terminal for a word, JARVIS looked at
the screen once and said "I am watching for that word. Once the 30-second
timer finishes...". Nothing was watching. The word appeared and nothing was
said. No ledger showed it: the look succeeded (the sight sense saw a good
look), the turn finished on time (the body sense saw a healthy turn). The
defect was BETWEEN them -- a promise the turn did not keep -- and nothing
compared what was said with what was done.

WHAT
----
A reader of settled conversations (:class:`PromiseAuditor`, on the one
scheduling every such reader shares: ``settled_reader.SettledReader`` -- told
when a turn is kept, out of the way of a voice session, calls bounded by the
hour). For each command's turn, once it has settled:

* **what was said** -- a brain (the cheapest that can serve:
  ``voice_brain_lane.background_text``) is asked ONE typed question of
  JARVIS's reply: where does it say JARVIS is still doing something after
  the reply (``ongoing``), or will do or tell something later on its own
  (``later``)? Nothing is believed until code checks it (:func:`validate`):
  a known kind, a turn of THIS batch, and words copied from that turn's
  reply, in order. Several turns are read in one call.
* **what was done** -- decided in code, never by a model: the turn's trace
  (``turn_trace.acted``: each step's action, whether it succeeded, and
  whether its contract declares it goes on after it returns,
  ``ActionContract.continues``).
* **the verdict** -- a promise is ``backed`` when a step of that turn
  succeeded at an action that goes on; ``False`` when the turn's steps are
  known and none did; ``None`` (unknown) when the turn's steps were not
  recorded. A turn with no promise is kept too: it is the base the rate is
  read against.

Each verdict is ONE line of the ledger (:func:`ledger_path`, a ring of two
files), and the line holds NO WORDS: counts by kind, the names of the
actions the turn ran and of those that go on, flags, ids. O+V's promise
sense reads it through :func:`records` and finds what recurs across runs.

A turn a secret was taken out of is not sent (``omitted``); a turn with
nothing said is not asked about (``silent``). A batch the brain could not
answer is asked again later, each time later; after
``JARVIS_PROMISE_AUDIT_MAX_ATTEMPTS`` it is kept as ``unread`` and the
reader goes on, so one batch never holds the rest back.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import json
import logging
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.core import turn_spine
from backend.core.settled_reader import ProcessReader, SettledReader, VoiceBegan, env_number, env_switch

logger = logging.getLogger(__name__)

CALLER = "promise-audit"
SCHEMA = "promise_audit.1"
#: What a reply may promise: that JARVIS is still at something after the
#: reply, or that it will do or tell something later on its own.
ONGOING, LATER = "ongoing", "later"
KINDS = (ONGOING, LATER)
#: How a turn was read.
READ, OMITTED, SILENT, UNREAD = "read", "omitted", "silent", "unread"
STATES = (READ, OMITTED, SILENT, UNREAD)


# ---------------------------------------------------------------------------
# Settings (env, read fresh; a bad value is the default)
# ---------------------------------------------------------------------------

def enabled() -> bool:
    return env_switch("JARVIS_PROMISE_AUDIT_ENABLED")


def quiet_s() -> float:
    """How long a turn must have been settled before it is read (a reply may
    still be cut back until then)."""
    return env_number("JARVIS_PROMISE_AUDIT_QUIET_S", 60.0, 0.0, 86400.0)


def max_turns() -> int:
    return int(env_number("JARVIS_PROMISE_AUDIT_MAX_TURNS", 12, 1, 200))


def turn_chars() -> int:
    return int(env_number("JARVIS_PROMISE_AUDIT_TURN_CHARS", 800, 40, 20000))


def max_tokens_out() -> int:
    return int(env_number("JARVIS_PROMISE_AUDIT_MAX_TOKENS_OUT", 500, 50, 8000))


def calls_per_hour() -> int:
    return int(env_number("JARVIS_PROMISE_AUDIT_CALLS_PER_HOUR", 30, 0, 100000))


def retry_first_s() -> float:
    return env_number("JARVIS_PROMISE_AUDIT_RETRY_FIRST_S", 30.0, 0.01, 86400.0)


def retry_most_s() -> float:
    return env_number("JARVIS_PROMISE_AUDIT_RETRY_MAX_S", 3600.0, 0.01, 7 * 86400.0)


def max_attempts() -> int:
    return int(env_number("JARVIS_PROMISE_AUDIT_MAX_ATTEMPTS", 3, 1, 100))


def max_bytes() -> int:
    """Each of the ledger's two files is kept under this (the pair under twice it)."""
    return int(env_number("JARVIS_PROMISE_AUDIT_MAX_BYTES", 2_000_000, 10_000, 1_000_000_000))


def ledger_path() -> Path:
    """``JARVIS_PROMISE_AUDIT_PATH``, else ``promise-audit.jsonl`` beside the other JARVIS logs."""
    import os

    named = (os.environ.get("JARVIS_PROMISE_AUDIT_PATH") or "").strip()
    if named:
        return Path(named).expanduser()
    from backend.core.host_platform import log_dir
    return log_dir() / "promise-audit.jsonl"


# ---------------------------------------------------------------------------
# What is asked
# ---------------------------------------------------------------------------

_SYSTEM = """You read what an assistant, JARVIS, said at the end of finished turns of a conversation, and
list each place where JARVIS says it goes on doing something for the user after that reply. You never
answer the conversation.

Reply with ONE JSON object and nothing else:
{"promises": [{"turn_id": <id>, "kind": "ongoing" | "later", "quote": "..."}]}

Rules:
- "ongoing": JARVIS says that, after this reply, it is still doing something for the user -- keeping
  something under observation, or carrying on with work in the background.
- "later": JARVIS says it will, on its own and at a later moment, do something or tell the user something.
- quote: the words of that turn that say it, copied exactly as JARVIS said them.
- Not a promise: what JARVIS did or found during the turn, an offer or a question to the user, something
  the user is to do, or something that happens without JARVIS.
- If no turn says any such thing, reply {"promises": []}."""


def as_meant(turn: Mapping[str, Any], trace: Optional[Mapping[str, Any]]) -> Dict[str, Any]:
    """*turn* with the watchdog's line (``action_speech.WORKING``) taken out of
    its reply. "Still working on that." was true when it was said, while a
    step ran; the reply as kept holds it beside the answer, where it reads as
    a promise about afterwards (live 2026-12-31: both warnings were this)."""
    from backend.core.action_speech import WORKING

    reply = str(turn.get("reply") or "")
    for cue in (trace or {}).get("feedback") or ():
        if isinstance(cue, Mapping) and cue.get("stage") == WORKING and cue.get("said") and cue.get("text"):
            reply = " ".join(reply.replace(str(cue["text"]), " ", 1).split())
    return {**turn, "reply": reply}


def payload(turns: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    """The messages asking which of *turns* promise anything: each turn's
    id and what JARVIS said, cut to ``turn_chars``."""
    cut = turn_chars()
    body = {"turns": [{"turn_id": int(t["id"]), "jarvis_said": str(t.get("reply") or "")[:cut]} for t in turns]}
    return [{"role": "system", "content": _SYSTEM},
            {"role": "user", "content": json.dumps(body, ensure_ascii=False)}]


# ---------------------------------------------------------------------------
# What is believed of the answer
# ---------------------------------------------------------------------------

def validate(candidates: Sequence[Any], turns: Sequence[Mapping[str, Any]]
             ) -> Tuple[Dict[int, Counter], Counter]:
    """The promises a brain found that code can stand on, by turn id ->
    count by kind; and how many were dropped, by why. A promise is kept only
    when its kind is one of :data:`KINDS`, its turn is one of *turns* (the
    batch sent), and its quote's words are in that turn's reply, in order --
    a quote the reply does not hold is the model's, not JARVIS's."""
    from backend.core.memory_extraction import _said, _within

    sent = {int(t["id"]): _said(str(t.get("reply") or "")[:turn_chars()]) for t in turns}
    found: Dict[int, Counter] = {}
    dropped: Counter = Counter()
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            dropped["not_an_object"] += 1
            continue
        kind = str(candidate.get("kind") or "").strip().lower()
        if kind not in KINDS:
            dropped["unknown_kind"] += 1
            continue
        try:
            turn = int(str(candidate.get("turn_id")))
        except (TypeError, ValueError):
            dropped["no_turn"] += 1
            continue
        if turn not in sent:
            dropped["not_in_batch"] += 1
            continue
        if not _within(_said(str(candidate.get("quote") or "")), sent[turn]):
            dropped["quote_not_said"] += 1
            continue
        found.setdefault(turn, Counter())[kind] += 1
    return found, dropped


def verdict(turn: Mapping[str, Any], trace: Optional[Mapping[str, Any]], state: str,
            promised: Optional[Mapping[str, int]], *, served_by: str = "", now: float) -> Dict[str, Any]:
    """One ledger line for *turn*: how it was read (*state*), what it
    promised (by kind), what its trace says its steps did, and whether the
    promise is backed -- structure only, no words."""
    acts = [a for a in (trace or {}).get("acts") or () if isinstance(a, Mapping) and a.get("action")]
    steps = [s for s in (trace or {}).get("spans") or ()
             if isinstance(s, Mapping) and str(s.get("name") or "").startswith("step.")]
    # A turn's steps are known when its trace records them: an act for each,
    # or no step at all. A trace kept before acts were recorded has steps
    # and no acts -- what they did is not known.
    traced = trace is not None and (bool(acts) or not steps)
    continuing = sorted({str(a["action"]) for a in acts if a.get("continues")})
    counts = {kind: int((promised or {}).get(kind, 0)) for kind in KINDS}
    backed: Optional[bool] = None
    if any(counts.values()):
        backed = True if continuing else (False if traced else None)
    return {"schema": SCHEMA, "at": float(turn.get("at") or 0.0), "checked_at": float(now),
            "session": str((trace or {}).get("session") or ""), "turn": int(turn["id"]),
            "turn_id": str(turn.get("command_id") or ""), "ref": turn_spine.stamp((trace or {}).get("ref")), "state": state, "promised": counts,
            "acted": sorted({str(a["action"]) for a in acts}), "failed": sorted(
                {str(a["action"]) for a in acts if not a.get("ok")}),
            "continuing": continuing, "traced": traced, "backed": backed, "served_by": str(served_by or "")}


# ---------------------------------------------------------------------------
# The ledger
# ---------------------------------------------------------------------------

def structure(record: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """*record* as a sense may read it (every field typed; None when it is
    not a verdict of this schema)."""
    if not isinstance(record, Mapping) or record.get("schema") != SCHEMA:
        return None
    try:
        promised = record.get("promised") or {}
        backed = record.get("backed")
        return {"at": float(record.get("at") or 0.0), "session": str(record.get("session") or ""),
                "turn": int(record.get("turn") or 0), "turn_id": str(record.get("turn_id") or ""),
                "ref": turn_spine.stamp(record.get("ref")), "state": str(record.get("state") or ""),
                "promised": {kind: int(promised.get(kind, 0) or 0) for kind in KINDS},
                "acted": [str(a) for a in record.get("acted") or ()],
                "failed": [str(a) for a in record.get("failed") or ()],
                "continuing": [str(a) for a in record.get("continuing") or ()],
                "traced": bool(record.get("traced")), "backed": None if backed is None else bool(backed)}
    except (TypeError, ValueError, AttributeError):
        return None


def records(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    """The kept verdicts, oldest first, as :func:`structure` -- the ledger's
    own reader. Blocking (file reads): call it off the event loop. NEVER raises."""
    from backend.core.turn_trace import ring_records

    out: List[Dict[str, Any]] = []
    for record in ring_records(ledger_path() if path is None else Path(path)):
        found = structure(record)
        if found is not None:
            out.append(found)
    return out


def _keep(rows: Sequence[Mapping[str, Any]], path: Path) -> None:
    from backend.core.turn_trace import append_ring

    most = max_bytes()
    for row in rows:
        append_ring(path, json.dumps(dict(row), ensure_ascii=False, sort_keys=True), most_bytes=most)


def _traces(turn_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """The turn trace's records of *turn_ids* (the last kept of each)."""
    from backend.core import turn_trace

    wanted = {t for t in turn_ids if t}
    return {str(r.get("turn_id")): r for r in turn_trace.records() if str(r.get("turn_id")) in wanted}


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------

class PromiseAuditor(SettledReader):
    """Reads settled turns for promises, one batch at a time."""

    CALLER = CALLER
    LABEL = "[PromiseAudit]"

    def __init__(self, *, path: Optional[Path] = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._path = path
        self._after: Optional[int] = None                # the last turn kept a verdict for
        self._attempts = 0                               # failed asks at the batch now first

    def calls_per_hour(self) -> int:
        return calls_per_hour()

    def retry_first_s(self) -> float:
        return retry_first_s()

    def retry_most_s(self) -> float:
        return retry_most_s()

    def max_tokens_out(self) -> int:
        return max_tokens_out()

    def quiet_s(self) -> float:
        return quiet_s()

    def path(self) -> Path:
        return self._path if self._path is not None else ledger_path()

    async def _progress(self, latest: Optional[int]) -> int:
        """The last turn a verdict was kept for: from the ledger once, then
        as kept. A store newer than the ledger (its turns numbered again
        from the start) begins again from its first turn."""
        after = self._after
        if after is None:
            kept = await asyncio.to_thread(records, self.path())
            after = max((r["turn"] for r in kept), default=0)
        if latest is not None and after > latest:
            logger.info("%s the conversation store is newer than the ledger (turn %d kept, %d the latest): "
                        "reading it from its first turn", self.LABEL, after, latest)
            after = 0
        self._after = after
        return after

    async def _as_meant(self, turns: Sequence[Mapping[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, Dict[str, Any]]]:
        """The turns as they are to be read (:func:`as_meant`), and their traces."""
        ids = [str(t.get("command_id") or "") for t in turns]
        traces = await asyncio.to_thread(_traces, ids)
        return [as_meant(t, traces.get(i)) for t, i in zip(turns, ids)], traces

    async def step(self) -> Tuple[str, Optional[float]]:
        from backend.core import voice_brain_lane as lane
        from backend.core import voice_memory as vm
        from backend.core.memory_extraction import Malformed, parse, scrubbed

        now = self._clock()
        if not enabled() or not vm.enabled():
            return "off", None
        held = self.held_back(now)
        if held is not None:
            return held
        memory = self.memory()
        after = await self._progress(await memory.latest_turn())
        batch = await memory.settled_replies(after=after, quiet_s=quiet_s(), limit=max_turns(), now=now)
        turns = list(batch.get("turns") or ())
        if not turns:
            return "nothing", batch.get("due_at")
        turns, traces = await self._as_meant(turns)
        states = {int(t["id"]): (OMITTED if t.get("secrets_redacted") else SILENT if not str(t.get("reply") or "")
                                 .strip() else READ) for t in turns}
        readable = [t for t in turns if states[int(t["id"])] == READ]
        found: Dict[int, Counter] = {}
        served_by = ""
        if readable:
            wait_until = self._over_budget(now)
            if wait_until is not None:
                self.last = {"over_budget_until": wait_until}
                return "over_budget", wait_until
            # Off the loop (settled_reader.off_loop): the secrets are taken out in pure Python.
            messages, taken_out = await self.off_loop(lambda: scrubbed(payload(readable)))
            if taken_out:
                logger.warning("%s %d secret(s) taken out of a payload at the last check", self.LABEL, taken_out)
            failure, text = "", ""
            try:
                text, served_by = await self.ask_unless_voice(messages, at=now)
            except VoiceBegan:
                return "preempted", None                 # told when the voice surface is idle again
            except lane.BrainFault as fault:
                if fault.kind in lane.STANDING_FAULTS:
                    return self.standing_fault(fault, at=now)
                failure = fault.kind
            if not failure:
                self.answered()
                try:
                    found, dropped = validate(parse(text, "promises"), readable)
                    if dropped:
                        logger.info("%s %d promise(s) dropped %s", self.LABEL, sum(dropped.values()), dict(dropped))
                except Malformed as exc:
                    failure = f"malformed: {exc}"
            if failure:
                self._attempts += 1
                self.last = {"failed": failure, "attempts": self._attempts}
                if self._attempts < max_attempts():
                    return "failed", self._clock() + self._backoff(self._attempts, first=retry_first_s(),
                                                                   most=retry_most_s())
                logger.warning("%s turns %d-%d could not be read after %d attempt(s) (%s): kept as unread",
                               self.LABEL, turns[0]["id"], turns[-1]["id"], self._attempts, failure)
                states.update({int(t["id"]): UNREAD for t in readable})
                found, served_by = {}, ""
        self._attempts = 0
        rows = [verdict(t, traces.get(str(t.get("command_id") or "")), states[int(t["id"])],
                        found.get(int(t["id"])), served_by=served_by, now=self._clock()) for t in turns]
        await asyncio.to_thread(_keep, rows, self.path())
        self._after = int(turns[-1]["id"])
        unbacked = [r for r in rows if r["backed"] is False]
        self.last = {"served_by": served_by, "turns": len(rows), "promised": sum(1 for r in rows if any(
            r["promised"].values())), "unbacked": len(unbacked)}
        for row in unbacked:
            logger.warning("%s turn %s promised %s but nothing it ran goes on (ran: %s)", self.LABEL,
                           row["turn_id"] or row["turn"], {k: v for k, v in row["promised"].items() if v},
                           ", ".join(row["acted"]) or "nothing")
        return "audited", self._clock()                  # the next batch may be ready at once


# ---------------------------------------------------------------------------
# The process's auditor
# ---------------------------------------------------------------------------

_PROCESS = ProcessReader(PromiseAuditor, enabled)


def wake() -> None:
    """A turn was kept: make sure the process's auditor runs on this loop,
    and tell it. Free when the audit is off. Never raises."""
    _PROCESS.wake()


def get_auditor() -> Optional[PromiseAuditor]:
    reader = _PROCESS.reader
    return reader if isinstance(reader, PromiseAuditor) else None


async def close_auditor() -> None:
    """End the process's auditor, if one runs (before the memory closes)."""
    await _PROCESS.close()


__all__ = ["CALLER", "KINDS", "LATER", "OMITTED", "ONGOING", "PromiseAuditor", "READ", "SCHEMA", "SILENT",
           "STATES", "UNREAD", "as_meant", "close_auditor", "enabled", "get_auditor", "ledger_path", "payload", "records",
           "structure", "validate", "verdict", "wake"]
