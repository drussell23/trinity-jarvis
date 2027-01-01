"""
second_hearing - a second listen, only when the first was unsure (PR D-3).

2026-11-25: "set a reminder for four fifteen" was recognised, twice and
identically, as "jarvis had a reminder for it" -- its weakest word at 0.28 --
and the brains planned from the wrong words. The daemon's recogniser already
says how sure it was of every word (D-1, ``recognition``) and how clean the
turn's speech was (D-2, ``acoustics``). Here a turn whose weakest word lies in
the user's own low tail, and whose speech stood clear of the room, is heard a
second time -- locally, from the turn's echo-cancelled audio -- and when the
two hearings disagree, the brains are told both, labelled, in the turn's
moment tier (``Utterance.channel_note``; never ahead of a cached tier).

* The gate costs a clear turn nothing: no thread, no model, no token.
  "Unsure" is learned, not fixed: the policy's quantile of the owner's own
  weakest-word confidences (``recognition_ledger``), with a cold value until
  enough turns are kept. Speech under the policy's SNR is not re-heard (a
  second listen to the room hears the room).
* The second listen is faster-whisper on a cached model (never a download in
  a turn), off the loop, admitted by THE memory authority
  (``memory_budget_broker``): the model is loaded only under a grant for what
  it costs -- its cached files, times the policy's ``working_set_multiple`` --
  and it is not used while the machine pages or memory is critical
  (``MemoryBudgetBroker.strained``). It used the boot's "memory is abundant"
  check (live 2026-11-27: 21 of 21 turns refused on a 16 GB Mac), with
  ``condition_on_previous_text=False`` and the ``no_speech_prob`` /
  ``compression_ratio`` guards; bounded by the policy's timeout and stopped
  with the turn (``command_cancel.race``).
* Nothing replaces the recogniser's text: a disagreement is two labelled
  hearings; the brain asks when it matters.
* A cloud tier is NOT built: no paid lane here transcribes audio (DoubleWord
  and Claude take text and images). It is a refusal, not a fallback, until a
  provider is chosen.

Every public function NEVER raises.
"""
from __future__ import annotations

import asyncio
import io
import logging
import math
import re
import threading
import wave
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
#: One listen at a time: a listen past its turn's timeout runs on (a model
#: cannot be stopped mid-transcription), and the next unsure turn must not
#: start a second one beside it.
_LISTENING = threading.Lock()
_MODEL: Dict[Any, Any] = {}
#: model key -> the task loading it under its grant (one load per model).
_LOADING: Dict[Any, "asyncio.Future"] = {}
_SAID: set = set()
_WORDS = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)

#: Not heard again: the speech does not stand clear of the room.
UNCLEAR = "speech not clear of the room"

_KEYS = ("enabled", "low_tail_quantile", "min_records", "cold_min_word_confidence", "min_snr_db", "timeout_s",
         "model", "compute_type", "beam_size", "no_speech_prob_max", "compression_ratio_max", "language",
         "working_set_multiple")


def _say_once(key: str, message: str, *args: Any) -> None:
    if key not in _SAID:
        _SAID.add(key)
        logger.warning(message, *args)


def policy() -> Optional[Dict[str, Any]]:
    """``asr_second_hearing``, validated; None (no second listen, said once)
    when it does not hold."""
    try:
        from backend.core import policy_file
        found = policy_file.section("asr_second_hearing")
        out = {k: found[k] for k in _KEYS}
        out["enabled"] = bool(out["enabled"])
        for k in ("low_tail_quantile", "cold_min_word_confidence", "no_speech_prob_max"):
            out[k] = float(out[k])
            if not 0.0 < out[k] < 1.0:
                raise ValueError(f"{k} is a probability")
        for k in ("min_snr_db", "timeout_s", "compression_ratio_max", "working_set_multiple"):
            out[k] = float(out[k])
        if out["timeout_s"] <= 0 or out["compression_ratio_max"] <= 1 or out["working_set_multiple"] < 1:
            raise ValueError("timeout_s is positive, compression_ratio_max above 1, working_set_multiple 1+")
        out["min_records"], out["beam_size"] = int(out["min_records"]), int(out["beam_size"])
        if out["min_records"] < 1 or out["beam_size"] < 1:
            raise ValueError("min_records and beam_size are at least 1")
        out["model"], out["compute_type"], out["language"] = str(out["model"]), str(out["compute_type"]), str(out["language"])
        return out
    except Exception as exc:  # noqa: BLE001
        _say_once("policy", "[SecondHearing] asr_second_hearing is not in the policy (%s): no turn is heard twice", exc)
        return None


def unsure_below(found: Mapping[str, Any], records: Optional[List[Dict[str, Any]]] = None) -> float:
    """The weakest-word confidence under which a turn is unsure: the policy's
    quantile of the owner's own kept turns, or the cold value until there are
    ``min_records`` of them."""
    if records is None:
        from backend.voice import recognition_ledger
        records = recognition_ledger.records()
    values = sorted(float(r["min_word_confidence"]) for r in records
                    if isinstance(r.get("min_word_confidence"), (int, float)))
    if len(values) < found["min_records"]:
        return found["cold_min_word_confidence"]
    i = min(len(values) - 1, max(0, math.ceil(found["low_tail_quantile"] * len(values)) - 1))
    return values[i]


@dataclass(frozen=True)
class Gate:
    escalate: bool
    reason: str
    threshold: Optional[float] = None


def gate(recognition: Any, acoustics: Mapping[str, Any], found: Optional[Mapping[str, Any]] = None,
         records: Optional[List[Dict[str, Any]]] = None) -> Gate:
    """Should this turn be heard again? Pure, and cheap: a clear turn is
    answered here, from numbers it already carries. NEVER raises."""
    try:
        found = found if found is not None else policy()
        if found is None or not found["enabled"]:
            return Gate(False, "off")
        if recognition is None or not getattr(recognition, "words", ()):
            return Gate(False, "no recognition evidence")
        threshold = unsure_below(found, records)
        if recognition.min_word_confidence >= threshold:
            return Gate(False, "sure", threshold)
        snr = acoustics.get("snr_db")
        if not isinstance(snr, (int, float)) or snr < found["min_snr_db"]:
            return Gate(False, UNCLEAR, threshold)
        return Gate(True, "unsure", threshold)
    except Exception:  # noqa: BLE001
        logger.debug("[SecondHearing] gate not read", exc_info=True)
        return Gate(False, "gate fault")


def _words(text: str) -> tuple:
    return tuple(w.casefold() for w in _WORDS.findall(text or ""))


@dataclass(frozen=True)
class Hearing:
    """What a turn's second listen found, and what the brains are told of it."""

    first: str
    second: str
    #: The recogniser's least sure word and its confidence.
    weakest: str
    weakest_confidence: float
    #: How sure the second listen was: exp(mean log-probability) of what it kept.
    second_confidence: float

    @property
    def agree(self) -> bool:
        return _words(self.first) == _words(self.second)

    @property
    def second_won(self) -> bool:
        return not self.agree and self.second_confidence > self.weakest_confidence

    def note(self) -> str:
        """The moment tier's words: "" when both hearings agree."""
        if self.agree or not self.second.strip():
            return ""
        return (f"Your speech recogniser was unsure of this request (its least sure word, \"{self.weakest}\", "
                f"at {self.weakest_confidence:.0%}), so it was heard a second time. "
                f"First hearing: \"{self.first}\". Second hearing ({self.second_confidence:.0%} sure): "
                f"\"{self.second}\". They are two hearings of the same words: where they differ on something "
                "that matters -- a name, a number, a time, what to do -- ask the user which they meant "
                "before acting.")


def _audio(wav: bytes) -> Any:
    import numpy as np
    with wave.open(io.BytesIO(wav), "rb") as w:
        if w.getsampwidth() != 2 or w.getnchannels() != 1:
            raise ValueError("16-bit mono WAV expected")
        rate = w.getframerate()
        frames = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype("float32") / 32768.0
    if rate != 16000:
        raise ValueError(f"16 kHz expected, got {rate}")
    return frames


def _key(found: Mapping[str, Any]) -> tuple:
    return (found["model"], found["compute_type"])


def footprint_bytes(found: Mapping[str, Any]) -> int:
    """What loading the model costs: its cached files (never a download),
    times the policy's ``working_set_multiple``. Raises when it is not
    cached. BLOCKS (it reads the cache's directory)."""
    from pathlib import Path

    from faster_whisper.utils import download_model
    where = Path(download_model(found["model"], local_files_only=True))
    size = sum(f.stat().st_size for f in where.rglob("*") if f.is_file())
    if size <= 0:
        raise FileNotFoundError(f"no files for {found['model']!r} in {where}")
    return int(size * found["working_set_multiple"])


class NotAdmitted(Exception):
    """The second listen is not run now: why, in words."""


async def _load(found: Mapping[str, Any], grant: Any, cost: int) -> None:
    """Load the model under *grant*: committed once it is resident, rolled
    back if it is not. Runs on its own: a turn that times out or is stopped
    while it loads does not leave the grant behind (the thread finishes the
    load either way)."""
    key = _key(found)
    try:
        await asyncio.to_thread(_model, found)
    except BaseException:
        await grant.rollback("the model did not load")
        raise
    else:
        await grant.commit(cost)
    finally:
        _LOADING.pop(key, None)


async def admit(found: Mapping[str, Any]) -> None:
    """The model resident, and memory fit to use it -- loading it under a
    grant from the memory authority when it is not resident. Raises
    :class:`NotAdmitted` (why) otherwise."""
    from backend.core.memory_budget_broker import BudgetDeniedError, get_memory_budget_broker
    from backend.core.memory_types import BudgetPriority

    broker = get_memory_budget_broker()
    if broker is None:
        raise NotAdmitted("no memory authority is running")
    strained = await broker.strained(BudgetPriority.RUNTIME_INTERACTIVE)
    if strained:
        raise NotAdmitted(strained)
    key = _key(found)
    if key in _MODEL:
        return
    loading = _LOADING.get(key)
    if loading is None:
        try:
            cost = await asyncio.to_thread(footprint_bytes, found)
        except Exception as exc:  # noqa: BLE001
            raise NotAdmitted(f"the model is not cached ({type(exc).__name__})") from None
        try:
            grant = await broker.request(f"second_hearing:{found['model']}@v1", cost,
                                         BudgetPriority.RUNTIME_INTERACTIVE, broker.current_phase)
        except BudgetDeniedError as exc:
            raise NotAdmitted(f"memory: {exc.reason}") from None
        loading = asyncio.ensure_future(_load(found, grant, cost))
        _LOADING[key] = loading
    try:
        await asyncio.shield(loading)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise NotAdmitted(f"the model did not load ({type(exc).__name__})") from None


def _model(found: Mapping[str, Any]) -> Any:
    key = _key(found)
    with _LOCK:
        if key not in _MODEL:
            from faster_whisper import WhisperModel
            # A cached model only: a turn never starts a download.
            _MODEL[key] = WhisperModel(found["model"], device="cpu", compute_type=found["compute_type"],
                                       local_files_only=True)
        return _MODEL[key]


def listen(wav: bytes, found: Mapping[str, Any]) -> Optional[tuple]:
    """The second listen: (text, confidence) of the segments the guards keep,
    or None when nothing was kept. The model must be admitted first
    (:func:`admit`). BLOCKS (call it off the loop). Raises on a fault (the
    caller bounds and catches)."""
    if not _LISTENING.acquire(blocking=False):
        logger.info("[SecondHearing] not heard twice: an earlier listen is still running")
        return None
    try:
        segments, _info = _model(found).transcribe(
            _audio(wav), language=found["language"], beam_size=found["beam_size"],
            condition_on_previous_text=False, vad_filter=False)
        kept = [s for s in segments                    # the generator decodes here, under the lock
                if s.no_speech_prob <= found["no_speech_prob_max"]
                and s.compression_ratio <= found["compression_ratio_max"]]
    finally:
        _LISTENING.release()
    if not kept:
        return None
    text = " ".join(s.text.strip() for s in kept).strip()
    logp = sum(s.avg_logprob for s in kept) / len(kept)
    return (text, math.exp(logp)) if text else None


@dataclass(frozen=True)
class Outcome:
    escalated: bool
    hearing: Optional[Hearing] = None
    reason: str = ""

    @property
    def unsure(self) -> bool:
        """Were the words in doubt -- heard again for it, or not, because the
        speech did not stand clear of the room?"""
        return self.escalated or self.reason == UNCLEAR

    def metrics(self) -> Dict[str, Any]:
        """Numbers (and flags) for the turn trace: never a word of what was said."""
        injected = bool(self.hearing is not None and self.hearing.note())
        return {"escalated": self.escalated,
                "second_pass_won": bool(self.hearing is not None and self.hearing.second_won),
                "nbest_injected": injected}


async def hear(recognition: Any, acoustics: Mapping[str, Any], wav: Optional[bytes]) -> Outcome:
    """The turn's second hearing, when its gate says so: bounded by the
    policy's timeout and stopped with the turn. A clear turn returns at once.
    A cancellation of the turn passes through; nothing else. NEVER raises
    otherwise."""
    found = policy()
    decided = gate(recognition, acoustics, found)
    if found is None or not decided.escalate:
        return Outcome(False, reason=decided.reason)
    if not wav:
        return Outcome(True, reason="no turn audio")
    from backend.core.command_cancel import race

    async def admitted_listen() -> Optional[tuple]:
        await admit(found)
        return await asyncio.to_thread(listen, wav, found)
    try:
        heard = await race(asyncio.wait_for(admitted_listen(), timeout=found["timeout_s"]))
    except NotAdmitted as exc:
        logger.info("[SecondHearing] not heard twice: %s", exc)
        return Outcome(True, reason=f"not admitted: {exc}")
    except asyncio.TimeoutError:
        return Outcome(True, reason="timed out")
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 -- the first hearing stands
        from backend.core.command_cancel import CommandInterrupted
        if isinstance(exc, CommandInterrupted):
            raise
        logger.info("[SecondHearing] the second listen failed: %s", exc)
        return Outcome(True, reason="fault")
    if heard is None:
        return Outcome(True, reason="nothing kept")
    words = recognition.words
    weakest = min(words, key=lambda w: w.confidence)
    first = " ".join(w.text for w in words)
    return Outcome(True, Hearing(first, heard[0], weakest.text, weakest.confidence, heard[1]), reason="heard")


def reset_for_tests() -> None:
    with _LOCK:
        _MODEL.clear()
    _LOADING.clear()
    _SAID.clear()


__all__ = ["Gate", "Hearing", "Outcome", "gate", "hear", "listen", "policy", "reset_for_tests", "unsure_below"]
