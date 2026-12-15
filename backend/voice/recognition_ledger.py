"""
recognition_ledger - what the recogniser nearly heard, kept for the turns said to JARVIS.

2026-11-25: "set a reminder for four fifteen" was heard, twice and identically,
as "jarvis had a reminder for it" -- and what the recogniser nearly heard
could not be read afterwards. The daemon scores every word and sends its
alternatives (``recognition``), but they lived only on the turn's
``Utterance`` in memory; the turn trace keeps numbers by design.

Here each turn ADDRESSED to JARVIS, whose speaker check ended in one of the
policy's ``record_standings`` (the owner's voice, by default), leaves one
record: per word its confidence and alternatives, the weakest word's index,
and the turn's acoustics (``recognition.acoustic_metrics``). What was said
passes through THE seam for what this process keeps of speech
(``voice_memory.scrub``) -- the transcript and every alternative, read as one
text so a secret spoken across words is read whole. A record in which it
found anything keeps the numbers and no word (``redacted``).

The ledger is owner-local: ``<data>/asr_evidence/turns.json``, owner-only,
written durably (``durable_io.atomic_write_text``) and only off the loop. It
is bounded by the policy (``max_records``, ``max_age_s``): the oldest go first.
Every public function NEVER raises.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs as _sd
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs as _sd  # type: ignore[no-redef]

import logging
import time
from pathlib import Path
from typing import Any, Dict, FrozenSet, List, Mapping, Optional

from backend.core.bounded_ledger import BoundedLedger
from backend.voice.recognition import Recognition

logger = logging.getLogger(__name__)

#: The policy faults already said (each said once).
_SAID: set = set()


def _say_once(key: str, message: str, *args: Any) -> None:
    if key not in _SAID:
        _SAID.add(key)
        logger.warning(message, *args)


def policy() -> Optional[Dict[str, Any]]:
    """``asr_evidence``'s bounds and the standings whose turns are kept, or
    None when the policy does not hold them (nothing is then kept, said once)."""
    try:
        from backend.core import policy_file
        from backend.core.voice_gate import Standing
        found = policy_file.section("asr_evidence")
        max_records, max_age = int(found["max_records"]), float(found["max_age_s"])
        if max_records <= 0 or max_age <= 0:
            raise ValueError("max_records and max_age_s are positive")
        standings: FrozenSet[str] = frozenset(str(s) for s in found["record_standings"])
        unknown = standings - {s.value for s in Standing}
        if unknown:
            raise ValueError(f"not a speaker standing: {sorted(unknown)}")
        return {"max_records": max_records, "max_age_s": max_age, "record_standings": standings}
    except Exception as exc:  # noqa: BLE001
        _say_once("policy", "[RecognitionLedger] asr_evidence is not in the policy (%s): no recognition "
                  "evidence is kept", exc)
        return None


def ledger_path() -> Path:
    return _sd.get().data_dir / "asr_evidence" / "turns.json"


def record(turn_id: str, recognition: Recognition, *, standing: str, acoustics: Mapping[str, Any],
           now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The record a turn leaves, scrubbed (see the module docstring), or None
    when the text could not be read for secrets at all. NEVER raises."""
    try:
        from backend.core.voice_memory import scrub
        words = recognition.words
        said = " ".join(w.text for w in words)
        nearly = " ".join(a.text for w in words for a in w.alternatives)
        _clean, found = scrub(f"{said} {nearly}".strip())
        weakest = min(range(len(words)), key=lambda i: words[i].confidence) if words else None
        out: Dict[str, Any] = {
            "at": round(time.time() if now is None else now, 3), "turn": str(turn_id), "standing": str(standing),
            "confidence": round(recognition.confidence, 4),
            "min_word_confidence": round(recognition.min_word_confidence, 4),
            "weakest": weakest, "word_count": len(words), "acoustics": dict(acoustics),
        }
        if found:
            out["redacted"] = True                         # numbers only: no word of a turn that held a secret
            return out
        out["words"] = [{"text": w.text, "confidence": round(w.confidence, 4),
                         "mean_confidence": round(w.mean_confidence, 4),
                         "alternatives": [{"text": a.text, "delta_log_prob": round(a.delta_log_prob, 3)}
                                          for a in w.alternatives]} for w in words]
        return out
    except Exception:  # noqa: BLE001
        logger.debug("[RecognitionLedger] record not built", exc_info=True)
        return None


def _bounds() -> Optional[Dict[str, Any]]:
    found = policy()
    return None if found is None else {"max_records": found["max_records"], "max_age_s": found["max_age_s"]}


_LEDGER = BoundedLedger("asr_evidence.1", lambda: ledger_path(), _bounds)


def keep(turn_id: str, recognition: Optional[Recognition], *, standing: str, acoustics: Mapping[str, Any],
         now: Optional[float] = None) -> bool:
    """Keep one addressed turn's evidence when its *standing* is one the
    policy records. BLOCKS (a durable write): call it off the loop. True when
    a record was written. NEVER raises."""
    found = policy()
    if found is None or recognition is None or str(standing) not in found["record_standings"]:
        return False
    now = time.time() if now is None else now
    entry = record(turn_id, recognition, standing=standing, acoustics=acoustics, now=now)
    return _LEDGER.keep(entry, now=now)      # None (unbuilt) is no record


def records(now: Optional[float] = None) -> List[Dict[str, Any]]:
    """The kept records still inside the policy's bounds, oldest first. NEVER raises."""
    return _LEDGER.records(now)


def reset_for_tests() -> None:
    _LEDGER.reset()
    _SAID.clear()


__all__ = ["keep", "ledger_path", "policy", "record", "records", "reset_for_tests"]
