"""
hypothesis_lattice - an unsure turn as what was heard, what nearly was, and what may change (D-4.2).

The recogniser scores every word and keeps its alternatives (D-1); a second
listen may have heard it otherwise (D-3). The lattice puts that in one
place, for the arbiter (D-4.3), with two marks a later stage enforces
deterministically -- not on a model's word:

* ``locked``: a word heard at or above the policy's ``lock_min_confidence``
  and not at the wake-word junction. An arbiter may not change it. (A
  window title, a memory, any witness, cannot talk a sure word away.)
* ``editable``: everything else -- where the doubt is.
* ``wake_junction``: the policy's first ``wake_junction_words`` words after
  the wake word. 2026-11-25: "jarvis set a reminder" was heard as "jarvis had
  a reminder", twice -- the sibilant of "jarvis" runs into the next word. A
  junction word is never locked, however sure the recogniser was.

Local, pure, no model, no network. Every public function NEVER raises.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

LOCKED = "locked"
EDITABLE = "editable"


@dataclass(frozen=True)
class Slot:
    index: int
    heard: str
    confidence: float
    #: (text, log-probability below the word heard), most likely first.
    alternatives: Tuple[Tuple[str, float], ...]
    state: str
    wake_junction: bool = False

    def to_json(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"i": self.index, "heard": self.heard, "p": round(self.confidence, 3),
                               "state": self.state}
        if self.alternatives:
            out["alts"] = [[t, round(d, 2)] for t, d in self.alternatives]
        if self.wake_junction:
            out["wake_junction"] = True
        return out


@dataclass(frozen=True)
class Lattice:
    slots: Tuple[Slot, ...]
    #: The second listen's words (D-3), or None.
    second: Optional[str] = None
    confidence: float = 0.0
    min_word_confidence: float = 0.0

    @property
    def heard(self) -> str:
        return " ".join(s.heard for s in self.slots)

    @property
    def locked(self) -> Tuple[int, ...]:
        return tuple(s.index for s in self.slots if s.state == LOCKED)

    @property
    def editable(self) -> Tuple[int, ...]:
        return tuple(s.index for s in self.slots if s.state == EDITABLE)

    def to_json(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"heard": self.heard, "words": [s.to_json() for s in self.slots]}
        if self.second:
            out["second_hearing"] = self.second
        return out


def policy() -> Optional[Dict[str, Any]]:
    """``asr_lattice``, validated; None when it does not hold. NEVER raises."""
    try:
        from backend.core import policy_file
        found = policy_file.section("asr_lattice")
        out = {"lock_min_confidence": float(found["lock_min_confidence"]),
               "wake_junction_words": int(found["wake_junction_words"])}
        if not 0.0 < out["lock_min_confidence"] <= 1.0 or out["wake_junction_words"] < 0:
            raise ValueError("lock_min_confidence in (0, 1] and wake_junction_words at least 0")
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Lattice] asr_lattice is not in the policy (%s): no lattice is built", exc)
        return None


def junction(words: List[str], count: int) -> Tuple[int, ...]:
    """The indexes of the first *count* words after the wake word (none when
    no wake word is said). From the agent registry's own wake words."""
    if not words:
        return ()
    from backend.voice.agent_registry import wake_span
    text, starts, at = "", [], 0
    for w in words:
        starts.append(at)
        text += w + " "
        at = len(text)
    span = wake_span(text)
    if span is None:
        return ()
    after = [i for i, s in enumerate(starts) if s >= span[1]]
    return tuple(after[:count])


def is_locked(confidence: float, *, at_junction: bool, lock_min_confidence: float) -> bool:
    """THE lock rule: a word heard at or above the bar, and not one of the
    wake-word junction's (never locked, however sure). The lattice and the
    offline replay of it (``hearing_policy_replay``) both ask this."""
    return float(confidence) >= float(lock_min_confidence) and not at_junction


def build(recognition: Any, second: Optional[str] = None, found: Optional[Dict[str, Any]] = None) -> Optional[Lattice]:
    """The lattice of a turn's recognition (``recognition.Recognition``) and
    its second hearing, or None (no evidence, or no policy). NEVER raises."""
    try:
        found = found if found is not None else policy()
        words = tuple(getattr(recognition, "words", ()) or ())
        if found is None or not words:
            return None
        at_junction = set(junction([w.text for w in words], found["wake_junction_words"]))
        slots = tuple(
            Slot(index=i, heard=w.text, confidence=float(w.confidence),
                 alternatives=tuple((a.text, float(a.delta_log_prob)) for a in w.alternatives),
                 state=(LOCKED if is_locked(w.confidence, at_junction=i in at_junction,
                                            lock_min_confidence=found["lock_min_confidence"]) else EDITABLE),
                 wake_junction=i in at_junction)
            for i, w in enumerate(words))
        return Lattice(slots, (second or "").strip() or None, float(recognition.confidence),
                       float(recognition.min_word_confidence))
    except Exception:  # noqa: BLE001
        logger.debug("[Lattice] not built", exc_info=True)
        return None


__all__ = ["EDITABLE", "LOCKED", "Lattice", "Slot", "build", "is_locked", "junction", "policy"]
