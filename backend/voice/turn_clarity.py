"""
turn_clarity - why a turn was hard to hear: from what was measured, and nothing else.

2027-01-01 02:01: a sentence said 54 dB over the room, with no audio lost,
was written down wrongly, and JARVIS answered that "the mic was shaky".
Nothing had measured that; the brain was told only that its recogniser was
unsure, and guessed why. Here an unsure turn's sound is judged by its own
figures against the policy's ``turn_clarity``:

* speech too little over the room (``min_snr_db``), samples at full scale
  (``max_clip_ratio``), the capture's gaps while it was said
  (``max_drop_count``): the sound is at fault, and which way is said;
* all three within bounds: the sound was clear, and the doubt is the
  recogniser's (``RECOGNITION_AMBIGUOUS``);
* no figure to judge by: nothing is claimed of the sound (``UNMEASURED``).

The note reaches the brains in the turn's moment tier
(``Utterance.channel_note``). Every public function NEVER raises.
"""
from __future__ import annotations

import enum
import io
import logging
import wave
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional

logger = logging.getLogger(__name__)


class TurnFailureReason(str, enum.Enum):
    """Why a turn was hard to hear, as measured."""

    LOW_SNR = "low_snr"
    CLIPPED = "clipped"
    AUDIO_LOST = "audio_lost"
    RECOGNITION_AMBIGUOUS = "recognition_ambiguous"
    UNMEASURED = "unmeasured"


_NO_BLAME = ("Never say or suggest that the microphone, the sound or the connection was bad. If it matters, say "
             "only that you are not sure you caught the words.")


@dataclass(frozen=True)
class Clarity:
    reason: TurnFailureReason
    snr_db: Optional[float] = None
    clip_ratio: Optional[float] = None
    drops: int = 0

    def note(self) -> str:
        """The moment tier's words: what was measured, and what may be said of it."""
        R = TurnFailureReason
        if self.reason is R.RECOGNITION_AMBIGUOUS:
            return (f"The sound of this request was measured and it was clear ({self.snr_db:.0f} dB over the room, "
                    f"no audio lost): the doubt is in how the words were recognised. {_NO_BLAME}")
        if self.reason is R.UNMEASURED:
            return f"How clear the sound of this request was is not known. {_NO_BLAME}"
        why = {R.LOW_SNR: f"their speech stood only {self.snr_db or 0:.0f} dB over the noise of the room",
               R.CLIPPED: f"{self.clip_ratio or 0:.1%} of it was too loud for the microphone and was cut off",
               R.AUDIO_LOST: f"the audio broke off {self.drops} time(s) while they spoke"}[self.reason]
        return (f"The sound of this request was measured and it was not clear: {why}. If you say why it was hard to "
                "hear, say this and nothing else.")

    def metrics(self) -> Dict[str, Any]:
        """Numbers and a fixed word: never a word of what was said."""
        return {"clarity": self.reason.value, "clip_ratio": self.clip_ratio, "capture_gaps": self.drops}


def policy() -> Optional[Dict[str, float]]:
    """``turn_clarity``, validated; None when it does not hold. NEVER raises."""
    try:
        from backend.core import policy_file
        found = policy_file.section("turn_clarity")
        out = {k: float(found[k]) for k in ("min_snr_db", "clip_level", "max_clip_ratio", "max_drop_count")}
        if not 0.0 < out["clip_level"] <= 1.0 or not 0.0 <= out["max_clip_ratio"] <= 1.0 or out["max_drop_count"] < 0:
            raise ValueError("clip_level in (0, 1], max_clip_ratio in [0, 1], max_drop_count at least 0")
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[TurnClarity] turn_clarity is not in the policy (%s): nothing is claimed of the sound", exc)
        return None


def clip_ratio(wav: Optional[bytes], clip_level: float) -> Optional[float]:
    """The share of a 16-bit WAV's samples at *clip_level* of full scale or
    past it; None when there is none to read."""
    if not wav:
        return None
    try:
        import numpy as np
        with wave.open(io.BytesIO(wav), "rb") as w:
            if w.getsampwidth() != 2:
                return None
            samples = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype("float32")
        return float(np.mean(np.abs(samples) >= clip_level * 32767.0)) if samples.size else None
    except Exception:  # noqa: BLE001 -- not a WAV: not measured
        logger.debug("[TurnClarity] audio not read", exc_info=True)
        return None


def _reason(snr: Optional[float], clipped: Optional[float], drops: int, found: Mapping[str, float]) -> TurnFailureReason:
    if drops > found["max_drop_count"]:
        return TurnFailureReason.AUDIO_LOST
    if clipped is not None and clipped > found["max_clip_ratio"]:
        return TurnFailureReason.CLIPPED
    if snr is None:
        return TurnFailureReason.UNMEASURED
    return TurnFailureReason.LOW_SNR if snr < found["min_snr_db"] else TurnFailureReason.RECOGNITION_AMBIGUOUS


def judge(acoustics: Any, wav: Optional[bytes], drops: int) -> Clarity:
    """Why an unsure turn was hard to hear: its acoustics
    (``recognition.acoustic_metrics``), its audio, and the capture's gaps
    while it was said. NEVER raises."""
    try:
        found = policy()
        if found is None:
            return Clarity(TurnFailureReason.UNMEASURED)
        snr = (acoustics or {}).get("snr_db")
        snr = float(snr) if isinstance(snr, (int, float)) and not isinstance(snr, bool) else None
        clipped = clip_ratio(wav, found["clip_level"])
        out = Clarity(_reason(snr, clipped, drops, found), snr, clipped, drops)
        logger.info("[TurnClarity] %s (%s dB over the room, clipped %s, %d gap(s))", out.reason.value, snr, clipped, drops)
        return out
    except Exception:  # noqa: BLE001 -- not judged: nothing is claimed
        logger.debug("[TurnClarity] not judged", exc_info=True)
        return Clarity(TurnFailureReason.UNMEASURED)


__all__ = ["Clarity", "TurnFailureReason", "clip_ratio", "judge", "policy"]
