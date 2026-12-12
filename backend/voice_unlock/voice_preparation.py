"""
voice_preparation - how a voice clip is prepared before it becomes an embedding,
the SAME way for a voiceprint and for everything compared with it.

An ECAPA embedding is only comparable with one made from audio prepared the
same way. Measured 2026-11-28 on the owner's 32 enrollment clips: cropping a
clip to its voice before the embedding lowered its score against a print
enrolled from WHOLE clips in 32 of 32 (median -0.094; the worst fell under
the "ask again" mark). So the preparation is a property of the print:

* every template records the preparation it was enrolled with
  (``provenance["preprocessing"]``: name, version, ``hash``);
* everything compared with it -- a turn being verified, a sample ACE learns,
  the impostor and adversarial sets its thresholds come from -- is prepared
  by THAT preparation (:func:`of_provenance`), and evidence prepared another
  way is not used for it;
* a print with no record is the legacy ``whole_clip`` preparation; a hash
  this build does not know prepares nothing (never a guess).

The preparations:

* ``whole_clip.v1`` -- the gate's WAV as the voice loop made it (the raw tap,
  ITU-T P.56 active-level normalised over the whole clip). The legacy form.
* ``voiced_spans.v1`` -- the clip's voice only: the capture's own speech spans
  (``Utterance.voiced_spans``, from the daemon's Silero decisions) when it
  says them, else enrollment's own speech/floor split
  (:func:`voiceprint_enrollment.speech_frames`) for a clip that has none (a
  rendered impostor voice, a recording file);
  joined, and normalised again over the voice alone. Operator decision
  2026-11-29. Both rules are part of its hash.

New prints are enrolled with the policy's preparation
(``voice_preparation.current``). Every function here NEVER raises.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import wave
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Preparation:
    """One way of preparing a clip; its ``hash`` names it in the ledger."""

    name: str
    version: int
    #: What it does, in words that are part of its identity (a change of rule is a new hash).
    rule: str
    #: SNR floor (dB) of the speech/floor split for a clip with no capture
    #: spans. Part of the hash: the enrollment quality check's floor is an
    #: operator setting, and a print must not be cropped one way and compared
    #: another because it moved. A different floor is a new version.
    split_snr_floor_db: float = 10.0

    @property
    def key(self) -> str:
        return f"{self.name}.v{self.version}"

    @property
    def hash(self) -> str:
        body = json.dumps({"name": self.name, "version": self.version, "rule": self.rule,
                           "split_snr_floor_db": self.split_snr_floor_db}, sort_keys=True)
        return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]

    def stamp(self) -> Dict[str, Any]:
        """What a template or an evidence set records of it."""
        return {"name": self.name, "version": self.version, "hash": self.hash}


#: Frame of the frame_classes split for a clip with no capture spans (the
#: enrollment quality check's own: 30 ms).
SPLIT_FRAME_S = 0.03

WHOLE_CLIP = Preparation("whole_clip", 1, "the gate WAV as made: raw tap, P.56 over the whole clip")
VOICED_SPANS = Preparation(
    "voiced_spans", 1,
    "the capture's speech spans, else speech_frames at 30 ms (one level: the whole clip); joined; "
    "P.56 over the voice")

PREPARATIONS: Dict[str, Preparation] = {p.hash: p for p in (WHOLE_CLIP, VOICED_SPANS)}
_BY_KEY: Dict[str, Preparation] = {p.key: p for p in PREPARATIONS.values()}


def current() -> Preparation:
    """The preparation new prints are enrolled with: policy
    ``voice_preparation.current`` (a ``name.vN`` key), else voiced spans."""
    try:
        from backend.core import policy_file

        key = str((policy_file.section("voice_preparation") or {}).get("current") or "")
        if key in _BY_KEY:
            return _BY_KEY[key]
        if key:
            logger.warning("[VoicePreparation] voice_preparation.current %r is not one this build knows: "
                           "%s is used", key, VOICED_SPANS.key)
    except Exception:  # noqa: BLE001
        logger.debug("[VoicePreparation] policy not read", exc_info=True)
    return VOICED_SPANS


def of_provenance(provenance: Any) -> Optional[Preparation]:
    """The preparation a template or an evidence set records: none recorded
    is the legacy whole clip; a hash this build does not know is None."""
    rec = provenance.get("preprocessing") if isinstance(provenance, dict) else None
    if not isinstance(rec, dict):
        return WHOLE_CLIP
    return PREPARATIONS.get(str(rec.get("hash") or ""))


def of_template(template: Any) -> Optional[Preparation]:
    return of_provenance(getattr(template, "provenance", None))


def prepared_like(provenance: Any, preparation: Optional[Preparation]) -> bool:
    """Whether evidence recorded with *provenance* was prepared as *preparation*
    (None: anything goes -- the caller does not compare embeddings)."""
    return preparation is None or of_provenance(provenance) == preparation


# -- preparing ---------------------------------------------------------------------------------------------

def _decode(wav: bytes) -> Optional[Tuple[np.ndarray, int]]:
    try:
        with wave.open(io.BytesIO(bytes(wav))) as w:
            if w.getsampwidth() != 2 or w.getnchannels() != 1:
                return None
            rate, frames = w.getframerate(), w.readframes(w.getnframes())
        n = len(frames) // 2
        return np.frombuffer(frames[: n * 2], dtype="<i2").astype(np.float32) / 32768.0, rate
    except Exception:  # noqa: BLE001
        return None


#: The verifier's PCM: what its converter returns (16 kHz, mono, 16-bit).
PCM_RATE = 16000


def is_wav(audio: Any) -> bool:
    """Whether *audio* is a 16-bit mono WAV :func:`prepare` can read (the
    gate's form); compressed browser audio is converted first."""
    return isinstance(audio, (bytes, bytearray)) and _decode(bytes(audio)) is not None


def wav_of_pcm16(pcm: bytes, rate: int) -> bytes:
    """Bare 16-bit mono PCM (the verifier's converter's output) as a WAV."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(rate))
        w.writeframes(bytes(pcm)[: len(pcm) // 2 * 2])
    return buf.getvalue()


def split_spans(samples: np.ndarray, rate: int, snr_floor_db: float = VOICED_SPANS.split_snr_floor_db,
                ) -> List[Tuple[int, int]]:
    """Speech spans of a clip that came with none: the speech frames of
    ``voiceprint_enrollment.speech_frames`` (the enrollment quality check's
    own split: frame_classes' louder class, when the SNR floor separates it),
    as sample ranges. A clip of one level throughout (no quieter class to
    split off: voice from end to end) is kept whole -- there is nothing to
    tell apart; a digitally silent one has no voice."""
    from backend.voice.voiceprint_enrollment import speech_frames

    if not len(samples) or not np.any(np.abs(samples) > 0):
        return []
    frame = max(1, int(round(rate * SPLIT_FRAME_S)))
    loud = speech_frames(samples, frame, snr_floor_db)
    if not loud.any() or loud.all():
        return [(0, len(samples))]
    spans: List[Tuple[int, int]] = []
    start = None
    for i, on in enumerate(loud):
        if on and start is None:
            start = i
        elif not on and start is not None:
            spans.append((start * frame, i * frame))
            start = None
    if start is not None:
        spans.append((start * frame, len(loud) * frame))
    return spans


def prepare(preparation: Optional[Preparation], wav: Optional[bytes],
            spans: Optional[Sequence[Tuple[int, int]]] = None) -> Optional[bytes]:
    """*wav* (the gate's 16-bit mono WAV) prepared by *preparation*, as a WAV
    the verifier decodes; None when it cannot be (an unknown preparation, no
    audio, no voice in it). *spans*: the capture's speech spans of this WAV,
    when it said them. NEVER raises."""
    try:
        if preparation is None or not wav:
            return None
        if preparation == WHOLE_CLIP:
            return bytes(wav)
        decoded = _decode(wav)
        if decoded is None:
            return None
        samples, rate = decoded
        use = list(spans) if spans is not None else split_spans(samples, rate, preparation.split_snr_floor_db)
        voiced = [samples[max(0, int(a)): min(len(samples), int(b))] for a, b in use]
        voiced = [v for v in voiced if v.size]
        if not voiced:
            return None
        joined = np.concatenate(voiced)
        from backend.audio.mac_voice_loop import pcm_f32le_to_wav16

        return pcm_f32le_to_wav16(joined.astype("<f4").tobytes(), rate, normalise=True)
    except Exception:  # noqa: BLE001 -- unprepared, never half-prepared
        logger.debug("[VoicePreparation] clip not prepared", exc_info=True)
        return None


# -- how the two croppers agree on live audio -------------------------------------------------------------

def span_agreement(wav: Optional[bytes], spans: Optional[Sequence[Tuple[int, int]]]) -> Optional[float]:
    """How much of the capture's speech the frame_classes split finds, as the
    overlap of the two over their union (0..1); None without both. Logged per
    live turn (numbers only) so the rule used for clips without spans is
    measured against the daemon's on real audio. NEVER raises."""
    try:
        if not wav or spans is None:
            return None
        decoded = _decode(wav)
        if decoded is None:
            return None
        samples, rate = decoded
        mine = np.zeros(len(samples), dtype=bool)
        for a, b in split_spans(samples, rate):
            mine[a:b] = True
        theirs = np.zeros(len(samples), dtype=bool)
        for a, b in spans:
            theirs[max(0, int(a)): min(len(samples), int(b))] = True
        union = int(np.count_nonzero(mine | theirs))
        return round(float(np.count_nonzero(mine & theirs)) / union, 4) if union else None
    except Exception:  # noqa: BLE001
        return None


__all__ = ["PCM_RATE", "PREPARATIONS", "Preparation", "SPLIT_FRAME_S", "is_wav", "wav_of_pcm16", "VOICED_SPANS", "WHOLE_CLIP", "current", "of_provenance",
           "of_template", "prepare", "prepared_like", "span_agreement", "split_spans"]
