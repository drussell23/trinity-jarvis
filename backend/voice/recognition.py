"""
recognition - how sure the recogniser was of what it heard, as jarvis-audiod measured it.

The daemon's decoder already scores every token it emits (the RNN-T joint's
softmax and its top-k); ``turn_end`` now carries that as ``recognition``
(JARVISAudio ``RecognitionEvidence``): per word, the probability of its least
sure token and the mean over its tokens, and the word as the recogniser would
have spelled it with each alternative at that token -- what it nearly heard.
Nothing is decoded twice.

:func:`parse` reads it from the payload, validated (a malformed field is no
evidence, never an error); :func:`metrics` gives the numbers a turn's trace
may keep -- no word of what was said. Every public function NEVER raises.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Alternative:
    text: str
    #: How much less probable than the word heard (a log-probability difference, <= 0).
    delta_log_prob: float


@dataclass(frozen=True)
class Word:
    text: str
    #: Probability of the word's least sure token, 0..1.
    confidence: float
    #: Mean probability over its tokens, 0..1.
    mean_confidence: float
    alternatives: Tuple[Alternative, ...] = ()


@dataclass(frozen=True)
class Recognition:
    words: Tuple[Word, ...]
    #: exp(mean log-probability over every token), 0..1.
    confidence: float
    #: The least sure word's confidence, 0..1 (1 with no words).
    min_word_confidence: float

    @property
    def alternatives(self) -> int:
        return sum(len(w.alternatives) for w in self.words)


def _probability(value: Any) -> Optional[float]:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    v = float(value)
    return v if math.isfinite(v) and 0.0 <= v <= 1.0 else None


def _word(raw: Any) -> Optional[Word]:
    if not isinstance(raw, dict) or not isinstance(raw.get("text"), str) or not raw["text"].strip():
        return None
    confidence, mean = _probability(raw.get("confidence")), _probability(raw.get("mean_confidence"))
    if confidence is None or mean is None:
        return None
    alts = []
    for a in raw.get("alternatives") or ():
        if not isinstance(a, dict) or not isinstance(a.get("text"), str) or not a["text"].strip():
            continue
        delta = a.get("delta_log_prob")
        if isinstance(delta, bool) or not isinstance(delta, (int, float)) or not math.isfinite(float(delta)):
            continue
        alts.append(Alternative(a["text"].strip(), min(0.0, float(delta))))
    return Word(raw["text"].strip(), confidence, mean, tuple(alts))


def parse(payload: Any) -> Optional[Recognition]:
    """The ``recognition`` of a ``turn_end`` payload, or None when the daemon
    sent none (an older daemon, a failed final pass) or it does not hold
    together. NEVER raises."""
    try:
        raw = payload.get("recognition") if isinstance(payload, dict) else None
        if not isinstance(raw, dict) or not isinstance(raw.get("words"), list):
            return None
        confidence, least = _probability(raw.get("confidence")), _probability(raw.get("min_word_confidence"))
        if confidence is None or least is None:
            return None
        words = tuple(w for w in (_word(x) for x in raw["words"]) if w is not None)
        if len(words) != len(raw["words"]):
            return None                                    # a word that does not hold: no partial evidence
        return Recognition(words, confidence, least)
    except Exception:  # noqa: BLE001
        logger.debug("[Recognition] evidence not read", exc_info=True)
        return None


def metrics(recognition: Optional[Recognition]) -> Dict[str, Any]:
    """What a turn's trace may keep of it: numbers only, never a word of what
    was said or nearly heard. {} without evidence."""
    if recognition is None:
        return {}
    return {"asr_confidence": round(recognition.confidence, 4),
            "min_word_conf": round(recognition.min_word_confidence, 4),
            "asr_words": len(recognition.words),
            "asr_alternatives": recognition.alternatives}


#: ``turn_end.acoustics`` (JARVISAudio ``TurnAcoustics``): the turn's own
#: audio in numbers -- dB figures, the bars it began under, whether its onset
#: was clipped -- as the trace keeps them.
_ACOUSTIC_DB = ("speech_rms_db", "ambient_db", "snr_db", "boundary_snr_db")
_ACOUSTIC_BARS = ("start_threshold", "continue_threshold", "speech_floor")


def acoustic_metrics(payload: Any) -> Dict[str, Any]:
    """The numbers of ``turn_end.acoustics`` a turn's trace keeps: finite dB
    figures, probabilities in 0..1 and the clipped-onset flag; anything else
    is left out. {} without it. NEVER raises."""
    try:
        raw = payload.get("acoustics") if isinstance(payload, dict) else None
        if not isinstance(raw, dict):
            return {}
        out: Dict[str, Any] = {}
        for key in _ACOUSTIC_DB:
            v = raw.get(key)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)):
                out[key] = round(float(v), 2)
        for key in _ACOUSTIC_BARS:
            v = _probability(raw.get(key))
            if v is not None:
                out[key] = round(v, 4)
        if isinstance(raw.get("clipped_onset"), bool):
            out["clipped_onset"] = raw["clipped_onset"]
        return out
    except Exception:  # noqa: BLE001
        logger.debug("[Recognition] acoustics not read", exc_info=True)
        return {}


__all__ = ["Alternative", "Recognition", "Word", "acoustic_metrics", "metrics", "parse"]
