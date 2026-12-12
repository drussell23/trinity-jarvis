"""
voiceprint_enrollment - learn the user's voice, so JARVIS can tell when it is them speaking (voice enrollment).

WHY THIS EXISTS
---------------
Every verification path compares an utterance against a stored voiceprint,
and on this host there was none: ``speaker_profiles`` held zero rows, the
service built an owner profile "awaiting enrollment", and boot told the
operator to "say 'JARVIS, learn my voice'" -- a request nothing handled. The
one enrollment tool, ``enroll_voice.py``, records from a microphone attached
to the server, which a person talking to the web app (in the room, or over
Remote Desktop from another machine) does not have.

The web app already sends the audio of every spoken command with the
command itself (``audio_data``, so the backend can verify the speaker). So
enrollment needs no recorder and no new transport: once the user asks JARVIS
to learn their voice, the next things they say ARE the samples.

ONE EXTRACTOR
-------------
A voiceprint is only comparable with the utterances it will be checked
against if both went through the same decoder and the same model. Samples
are therefore decoded and embedded by the verification service's own
methods (``_convert_audio_for_verification`` and
``_extract_speaker_embedding``), never by a second path.

WHAT IS CHECKED, PER SAMPLE
---------------------------
* quality -- the analyser ``enroll_voice.py`` always used (moved here so the
  backend can import it without that script's recorder and logging setup);
* consistency -- a sample far from the voice collected so far is refused,
  so a second person speaking mid-enrollment cannot blend into the print;
* ownership -- when a voiceprint already exists, the first sample must
  verify as it. Otherwise anyone at the microphone could replace the
  owner's voice with their own.

Each turn is ACCEPTED, NON_FATAL (too little clear speech of the owner in
it -- too short, JARVIS's own voice in it, nothing left once prepared:
never counted, nothing lost) or a FAULT (noisy, undecodable, another
voice). Before the print is stored, a sample far below the others'
leave-one-out scores is left out of it (:func:`consistent_samples`).

The session ends itself when enough SPEECH (not clips, not wall time) has
been heard, after a run of faults, or after a silence (a window that every
turn restarts); the user can also ask to stop, which the Mind judges from
their words. An operator session's accepted samples are kept as it goes
(``backend.voice_unlock.enrollment_staging``), so a run that ends early is
carried on from by the next. The bounds are the policy's
``voice_enrollment`` section (brain_selection_policy.yaml).

TWO WAYS IN, ONE DESK
---------------------
* By voice, from the web app (``begin``): replacing an existing voiceprint
  needs the first sample to verify as it.
* By the operator at the Mac (``begin_authorized``, from
  ``backend.voice_unlock.enroll_voiceprint`` through the audio daemon's raw
  tap): the logged-in operator running the command IS the authority --
  a voice that no longer verifies cannot be what authorises replacing the
  print it fails against. Samples are the daemon's ``voice_sample`` audio,
  normalised exactly as the gate scores it; an echo-contaminated one is
  refused.

Either way the print is stored with its capture CHANNEL and provenance in
the voiceprint ledger (``backend.voice_unlock.voiceprint_ledger``), and
whatever ``speaker_profiles`` held before is copied there first, so nothing
is ever overwritten without a restorable copy.
"""
from __future__ import annotations

import asyncio
import io
import logging
import os
import time
import wave
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

logger = logging.getLogger(__name__)

_SAMPLE_RATE = 16000  # what the verification decoder produces and ECAPA expects
#: The same, public: the rate of the PCM the verifier hands on.
VERIFIER_SAMPLE_RATE = _SAMPLE_RATE


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    try:
        raw = (os.environ.get(name, "") or "").strip()
        return max(lo, min(hi, float(raw))) if raw else default
    except (TypeError, ValueError):
        return default


def voiced_seconds_required() -> float:
    """Speech an enrollment must hear before it builds a voiceprint."""
    return _env_float("JARVIS_VOICE_ENROLL_VOICED_S", 20.0, 4.0, 300.0)


def min_samples() -> int:
    """Fewest separate utterances a voiceprint is built from."""
    return int(_env_float("JARVIS_VOICE_ENROLL_MIN_SAMPLES", 4, 2, 100))


def consistency_floor() -> float:
    """Similarity to the voice collected so far below which a sample is refused.

    Measured 2026-10-15 on 3-5 s web-app clips: the same voice scores
    0.63-0.66 against itself, a different voice 0.02-0.05.
    """
    return _env_float("JARVIS_VOICE_ENROLL_CONSISTENCY_MIN", 0.30, 0.0, 0.95)


def _setting(key: str, env: str, default: float, lo: float, hi: float) -> float:
    """One operator-enrollment bound: the environment's *env* when set, else
    the policy's ``voice_enrollment.<key>`` (brain_selection_policy.yaml),
    else *default*; clamped to [lo, hi]. NEVER raises."""
    declared = default
    try:
        from backend.core import policy_file

        raw = (policy_file.section("voice_enrollment") or {}).get(key)
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            declared = max(lo, min(hi, float(raw)))
    except Exception:  # noqa: BLE001 -- an unreadable policy leaves the default
        logger.debug("[VoiceEnroll] policy not read", exc_info=True)
    return _env_float(env, declared, lo, hi)


def idle_seconds() -> float:
    """Silence after which an unfinished enrollment is abandoned. A SLIDING
    window: every turn heard restarts it (the session's ``last_heard``, and
    the operator's grant, which the command renews on each sample)."""
    return _setting("sliding_idle_s", "JARVIS_VOICE_ENROLL_IDLE_S", 180.0, 15.0, 3600.0)


def staging_ttl_s() -> float:
    """How long an unfinished operator enrollment's accepted samples are kept
    for the next run of the command to carry on from (``enrollment_staging``)."""
    return _setting("staging_ttl_s", "JARVIS_VOICE_ENROLL_STAGING_TTL_S", 3600.0, 60.0, 7 * 86400.0)


def outlier_sigma() -> float:
    """How far below the others (robust z: median and MAD of the leave-one-out
    scores) a sample may sit before the voiceprint is built without it."""
    return _setting("outlier_consistency_sigma", "JARVIS_VOICE_ENROLL_OUTLIER_SIGMA", 3.0, 1.0, 10.0)


def consistency_reference_min() -> int:
    """Samples the voice collected so far must hold before a new one is
    refused for being unlike it. With fewer, the reference IS one or two
    samples, and a short or atypical first sample refused every good one
    after it (2026-11-29: four full sentences refused against a 0.64 s
    first clip). Below this, samples are taken and judged against each
    other before the print is stored (:func:`consistent_samples`)."""
    return int(_setting("consistency_reference_min", "JARVIS_VOICE_ENROLL_CONSISTENCY_REFERENCE_MIN",
                        3, 1, 20))


def outlier_min_gap() -> float:
    """How far below the median leave-one-out score a sample must ALSO sit
    to be left out: samples that agree closely have a tiny spread, and a
    relative test alone would drop one of them for a hair's difference."""
    return _setting("outlier_min_gap", "JARVIS_VOICE_ENROLL_OUTLIER_MIN_GAP", 0.15, 0.0, 1.0)


def min_snr_db() -> float:
    """Signal-to-noise ratio (dB) below which a sample is refused as too noisy.
    Measured by :func:`frame_classes` -- speech frames against the noise
    floor, whatever share of the clip the speech fills."""
    return _env_float("JARVIS_VOICE_ENROLL_MIN_SNR_DB", 10.0, 0.0, 60.0)


def otsu_upper(values: Any) -> np.ndarray:
    """Which of *values* fall in the upper of the two classes that best
    separate them (Otsu's criterion: the split maximising between-class
    variance, exact over every split point, no histogram, no threshold).
    Fewer than two values, or all equal: one class (all False)."""
    x0 = np.asarray(values, dtype=np.float64).ravel()
    n = x0.size
    upper = np.zeros(n, dtype=bool)
    if n < 2:
        return upper
    order = np.argsort(x0, kind="stable")
    x = x0[order]
    if x[-1] - x[0] <= 0:
        return upper
    k = np.arange(1, n)                               # the low class is x[:k]
    csum = np.cumsum(x)[:-1]
    w0 = k / n
    m0 = csum / k
    m1 = (x.sum() - csum) / (n - k)
    between = w0 * (1 - w0) * (m0 - m1) ** 2
    split = int(k[int(np.argmax(between))])
    upper[order[split:]] = True
    return upper


def frame_classes(audio: np.ndarray, frame: int) -> Tuple[np.ndarray, np.ndarray]:
    """Per-frame mean energy of *audio* in frames of *frame* samples, and which
    frames are the louder class: :func:`otsu_upper` over the log energies, so
    no level threshold is assumed. A turn from the audio daemon is its speech
    plus a pre-roll and a trailing silence; how much of the clip that padding
    is depends on how long the sentence was, so a measure that averages over
    the whole clip reads a short sentence as noisy. The split does not: the
    quieter class is the noise floor, the louder one the speech, in any
    proportion. Fewer than two frames, or frames all equal: every frame is
    one class (the louder mask is all False)."""
    n = len(audio) // max(1, frame)
    if n < 1:
        return np.zeros(0), np.zeros(0, dtype=bool)
    energies = np.mean(np.asarray(audio[: n * frame], dtype=np.float64).reshape(n, frame) ** 2, axis=1)
    return energies, otsu_upper(np.log10(energies + np.finfo(np.float64).tiny))


def speech_frames(audio: np.ndarray, frame: int, snr_floor_db: Optional[float] = None) -> np.ndarray:
    """Which frames of *frame* samples are speech: the louder class of
    :func:`frame_classes`, when the two classes are separated by the SNR
    floor (default :func:`min_snr_db`). Otherwise the clip is one level
    throughout -- there is no quieter class to tell speech from -- and no
    frame is marked. The one speech/floor split: enrollment's quality check
    and ``voice_preparation`` read it here."""
    energies, loud = frame_classes(audio, frame)
    if loud.any() and not loud.all():
        noise = float(np.mean(energies[~loud]))
        speech = float(np.mean(energies[loud]))
        floor = 10 ** ((min_snr_db() if snr_floor_db is None else snr_floor_db) / 10)
        if noise > np.finfo(np.float64).tiny and (speech - noise) / noise < floor:
            loud = np.zeros_like(loud)
    return loud


def measured_snr_db(audio: np.ndarray, sample_rate: int) -> float:
    """The SNR (dB) of *audio*: the speech frames' power above the noise
    floor, against the floor (:func:`frame_classes`, 50 ms frames). The one
    measure of it -- enrollment's quality check and every adversarial
    evidence row read it here. One class only (a constant clip): 0 dB; a
    digitally silent floor under a signal: 60 dB."""
    energies, loud = frame_classes(np.asarray(audio, dtype=np.float32).ravel(), max(1, int(sample_rate) // 20))
    if not loud.any() or loud.all():
        return 0.0
    noise = float(np.mean(energies[~loud]))
    speech = float(np.mean(energies[loud]))
    if noise <= np.finfo(np.float64).tiny:
        return 60.0
    return float(10 * np.log10(max(speech - noise, np.finfo(np.float64).tiny) / noise))


def max_refusals() -> int:
    """Faults in a row (:data:`FAULT`) after which the session stops and says
    why. A turn that simply held too little clear speech (:data:`NON_FATAL`)
    is never one of them."""
    return int(_setting("max_faults_in_row", "JARVIS_VOICE_ENROLL_MAX_REFUSALS", 5, 1, 50))


# ---------------------------------------------------------------------------
# Sample quality (moved from enroll_voice.py, which now imports it from here)
# ---------------------------------------------------------------------------


@dataclass
class AudioQualityMetrics:
    """Comprehensive audio quality metrics"""

    snr_db: float
    clipping_ratio: float
    background_noise_level: float
    rms_level: float
    vad_ratio: float
    peak_amplitude: float
    dynamic_range_db: float
    silence_ratio: float
    is_acceptable: bool
    quality_score: float
    feedback: List[str]


class AudioQualityAnalyzer:
    """Advanced audio quality analysis for enrollment validation"""

    def __init__(self, sample_rate: int = 16000):
        self.sample_rate = sample_rate
        self.min_snr_db = min_snr_db()
        self.max_clipping_ratio = 0.02
        self.min_rms_level = 0.005
        self.max_rms_level = 0.95
        self.min_vad_ratio = 0.20
        self.min_quality_score = 0.50

    async def analyze_quality(
        self, audio_data: np.ndarray, verbose: bool = True
    ) -> AudioQualityMetrics:
        """
        Comprehensive audio quality analysis

        Args:
            audio_data: Audio samples as numpy array
            verbose: Print detailed feedback

        Returns:
            AudioQualityMetrics with detailed analysis
        """
        feedback = []
        audio_data = np.asarray(audio_data, dtype=np.float32).ravel()
        if not audio_data.size:
            return AudioQualityMetrics(
                snr_db=0.0, clipping_ratio=0.0, background_noise_level=0.0, rms_level=0.0,
                vad_ratio=0.0, peak_amplitude=0.0, dynamic_range_db=0.0, silence_ratio=1.0,
                is_acceptable=False, quality_score=0.0, feedback=["No audio."])

        # 1. Signal-to-Noise Ratio (SNR)
        snr_db = self._calculate_snr(audio_data)
        if snr_db < self.min_snr_db:
            feedback.append(f"Low SNR ({snr_db:.1f} dB). Move to quieter location.")
        elif verbose:
            feedback.append(f"Good SNR: {snr_db:.1f} dB")

        # 2. Clipping Detection
        clipping_ratio = self._detect_clipping(audio_data)
        if clipping_ratio > self.max_clipping_ratio:
            feedback.append(
                f"Audio clipping detected ({clipping_ratio:.1%}). Reduce microphone gain."
            )
        elif verbose:
            feedback.append(f"No clipping: {clipping_ratio:.1%}")

        # 3. Background Noise Level
        noise_level = self._estimate_noise_level(audio_data)
        if noise_level > 0.05:
            feedback.append(f"High background noise ({noise_level:.3f}). Find quieter location.")
        elif verbose:
            feedback.append(f"Low background noise: {noise_level:.3f}")

        # 4. RMS Level (volume)
        rms_level = float(np.sqrt(np.mean(audio_data**2)))
        if rms_level < self.min_rms_level:
            feedback.append(f"Too quiet ({rms_level:.3f}). Speak louder or move mic closer.")
        elif rms_level > self.max_rms_level:
            feedback.append(f"Too loud ({rms_level:.3f}). Speak softer or move mic away.")
        elif verbose:
            feedback.append(f"Good volume: {rms_level:.3f}")

        # 5. Voice Activity Detection (VAD)
        vad_ratio, silence_ratio = self._calculate_vad_ratio(audio_data)
        if vad_ratio < self.min_vad_ratio:
            feedback.append(f"Insufficient speech ({vad_ratio:.1%}). Speak more during recording.")
        elif verbose:
            feedback.append(f"Good speech activity: {vad_ratio:.1%}")

        # 6. Peak Amplitude
        peak_amplitude = float(np.max(np.abs(audio_data)))
        if peak_amplitude > 0.99:
            feedback.append("Peak amplitude too high. Risk of clipping.")

        # 7. Dynamic Range
        dynamic_range_db = self._calculate_dynamic_range(audio_data)
        if dynamic_range_db < 20:
            feedback.append(f"Low dynamic range ({dynamic_range_db:.1f} dB). Check microphone.")
        elif verbose:
            feedback.append(f"Dynamic range: {dynamic_range_db:.1f} dB")

        # Calculate overall quality score (0-1)
        quality_score = self._calculate_quality_score(
            snr_db,
            clipping_ratio,
            noise_level,
            rms_level,
            vad_ratio,
            dynamic_range_db,
        )

        # Determine if acceptable
        is_acceptable = (
            snr_db >= self.min_snr_db
            and clipping_ratio <= self.max_clipping_ratio
            and self.min_rms_level <= rms_level <= self.max_rms_level
            and vad_ratio >= self.min_vad_ratio
            and quality_score >= self.min_quality_score
        )

        if not is_acceptable:
            feedback.append(
                f"QUALITY CHECK FAILED (score: {quality_score:.1%}). Please retry this sample."
            )
        elif verbose:
            feedback.append(f"Quality check PASSED (score: {quality_score:.1%})")

        return AudioQualityMetrics(
            snr_db=snr_db,
            clipping_ratio=clipping_ratio,
            background_noise_level=noise_level,
            rms_level=rms_level,
            vad_ratio=vad_ratio,
            peak_amplitude=peak_amplitude,
            dynamic_range_db=dynamic_range_db,
            silence_ratio=silence_ratio,
            is_acceptable=is_acceptable,
            quality_score=quality_score,
            feedback=feedback,
        )

    def _calculate_snr(self, audio_data: np.ndarray) -> float:
        """Signal-to-noise ratio in dB: the speech frames' power above the
        noise floor, against the floor (:func:`frame_classes`).

        It was the mean of EVERY frame against the quietest 20%: the padding
        around a short sentence pulled the mean down, and the operator's
        enrollment refused 7 of 25 samples at 5.8-9.2 dB that were short, not
        noisy (2026-11-09). See :func:`measured_snr_db`."""
        return measured_snr_db(audio_data, self.sample_rate)

    def _detect_clipping(self, audio_data: np.ndarray) -> float:
        """Detect audio clipping (samples at max amplitude)"""
        threshold = 0.99
        clipped_samples = np.sum(np.abs(audio_data) > threshold)
        clipping_ratio = clipped_samples / len(audio_data)
        return float(clipping_ratio)

    def _estimate_noise_level(self, audio_data: np.ndarray) -> float:
        """Estimate background noise level: the level of the quietest moments.

        It took the first and last half second as noise, which holds for the
        recorder this was written for (a fixed 10 s take that starts before
        the speaker does) and not for a clip of a sentence, which is speech to
        its last frame: web-app samples measured "high background noise" from
        the words themselves (2026-10-15). The quietest frames are the noise
        floor in either case -- the same idea `_calculate_snr` already uses.
        """
        frame = max(1, int(self.sample_rate * 0.03))  # 30 ms
        frames = len(audio_data) // frame
        if frames < 2:
            return float(np.sqrt(np.mean(audio_data**2))) if len(audio_data) else 0.0
        rms = np.sqrt(np.mean(audio_data[: frames * frame].reshape(frames, frame) ** 2, axis=1))
        return float(np.percentile(rms, 10))

    def _calculate_vad_ratio(self, audio_data: np.ndarray) -> Tuple[float, float]:
        """Share of 30 ms frames that are speech: the louder class of
        :func:`frame_classes` (it was every frame above a fixed -40 dBFS, which
        counts a noisy floor as voice and a quiet speaker as silence). A clip
        whose two classes are not separated by the SNR floor has no speech
        frames: it is one level throughout."""
        loud = speech_frames(audio_data, int(self.sample_rate * 0.03), self.min_snr_db)
        if not len(loud):
            return 0.0, 1.0
        vad_ratio = float(np.mean(loud))
        return vad_ratio, 1.0 - vad_ratio

    def _calculate_dynamic_range(self, audio_data: np.ndarray) -> float:
        """Calculate dynamic range in dB"""
        peak = np.max(np.abs(audio_data))
        noise = self._estimate_noise_level(audio_data)

        if noise < 1e-10:
            return 96.0  # Theoretical max for 16-bit

        dynamic_range = 20 * np.log10(peak / noise)
        return float(dynamic_range)

    def _calculate_quality_score(
        self,
        snr_db: float,
        clipping_ratio: float,
        noise_level: float,
        rms_level: float,
        vad_ratio: float,
        dynamic_range_db: float,
    ) -> float:
        """Calculate overall quality score (0-1)"""
        # SNR score (0-1)
        snr_score = min(1.0, max(0.0, (snr_db - 5) / 35))  # 5-40 dB range

        # Clipping score (1 = no clipping)
        clipping_score = max(0.0, 1.0 - clipping_ratio / 0.05)

        # Noise score (1 = low noise)
        noise_score = max(0.0, 1.0 - noise_level / 0.1)

        # RMS score (1 = optimal)
        optimal_rms = 0.3
        rms_score = 1.0 - abs(rms_level - optimal_rms) / optimal_rms

        # VAD score
        vad_score = min(1.0, vad_ratio / 0.5)  # Optimal at 50%+

        # Dynamic range score
        dr_score = min(1.0, max(0.0, (dynamic_range_db - 20) / 60))

        # Weighted average
        weights = {
            "snr": 0.25,
            "clipping": 0.20,
            "noise": 0.20,
            "rms": 0.15,
            "vad": 0.15,
            "dynamic_range": 0.05,
        }

        quality_score = (
            weights["snr"] * snr_score
            + weights["clipping"] * clipping_score
            + weights["noise"] * noise_score
            + weights["rms"] * rms_score
            + weights["vad"] * vad_score
            + weights["dynamic_range"] * dr_score
        )

        return float(quality_score)


# ---------------------------------------------------------------------------
# The voiceprint: built once, from accepted samples (the CLI uses this too)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class VoiceprintSummary:
    """A voiceprint and how much the samples it was built from agree."""

    embedding: np.ndarray
    confidence: float
    consistency: float
    mean_similarity: float
    similarity_std: float
    mean_quality: float
    samples: int
    #: How close each sample sits to the print built from them: the owner's
    #: own spread around the anchor, which bounds what may later teach it
    #: (``adaptive_enrollment``).
    anchor_similarity_mean: float = 0.0
    anchor_similarity_std: float = 0.0
    #: Each sample against the mean of the OTHERS (leave-one-out): the
    #: owner's genuine-speaker scores the thresholds are calibrated on.
    genuine_scores: Tuple[float, ...] = ()

    def stats(self) -> Dict[str, Any]:
        """The enrollment statistics recorded with the anchor."""
        return {"samples": self.samples, "pairwise_mean": self.mean_similarity,
                "pairwise_std": self.similarity_std,
                "sample_to_anchor_mean": self.anchor_similarity_mean,
                "sample_to_anchor_std": self.anchor_similarity_std,
                "consistency": self.consistency, "mean_quality": self.mean_quality,
                "confidence": self.confidence,
                "genuine_scores": [round(float(x), 6) for x in self.genuine_scores]}


def _cosine(a: np.ndarray, b: np.ndarray) -> float:
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    if na < 1e-12 or nb < 1e-12:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


def summarize_voiceprint(
    embeddings: Sequence[np.ndarray], quality_scores: Sequence[float],
) -> VoiceprintSummary:
    """Average the samples into one voiceprint and score their agreement.

    The arithmetic ``enroll_voice.py`` has always used, in one place so both
    enrollment paths store the same kind of profile. ``similarity_std`` is
    kept beside the mean: the spread of the owner's own samples is what a
    verification threshold can be judged against.
    """
    if not embeddings:
        raise ValueError("a voiceprint needs at least one sample")
    stack = np.stack([np.asarray(e, dtype=np.float32).ravel() for e in embeddings])
    embedding = stack.mean(axis=0).astype(np.float32)
    variance = float(np.mean(stack.std(axis=0)))
    consistency = 1.0 / (1.0 + variance)
    sims = [_cosine(stack[i], stack[j])
            for i in range(len(stack)) for j in range(i + 1, len(stack))]
    mean_sim = float(np.mean(sims)) if sims else 0.0
    sim_std = float(np.std(sims)) if sims else 0.0
    mean_quality = float(np.mean(quality_scores)) if len(quality_scores) else 0.0
    confidence = consistency * 0.4 + mean_sim * 0.4 + mean_quality * 0.2
    to_anchor = [_cosine(row, embedding) for row in stack]
    loo = ([_cosine(stack[i], np.delete(stack, i, axis=0).mean(axis=0)) for i in range(len(stack))]
           if len(stack) > 1 else [])
    return VoiceprintSummary(
        embedding=embedding,
        confidence=max(0.5, min(1.0, confidence)),
        consistency=consistency,
        mean_similarity=mean_sim,
        similarity_std=sim_std,
        mean_quality=mean_quality,
        samples=len(stack),
        anchor_similarity_mean=float(np.mean(to_anchor)),
        anchor_similarity_std=float(np.std(to_anchor)),
        genuine_scores=tuple(float(x) for x in loo),
    )


# ---------------------------------------------------------------------------
# One enrollment conversation
# ---------------------------------------------------------------------------


@dataclass
class _Sample:
    embedding: np.ndarray
    quality: float
    voiced_s: float
    wav: bytes
    transcript: str
    #: The turn the sample is the audio of ("" when the channel has no ids).
    utterance_id: str = ""


#: A turn's verdict (``EnrollmentReply.verdict``):
#: the sample was kept;
ACCEPTED = "accepted"
#: the turn held too little clear speech of the owner to be a sample (too
#: short, JARVIS's own voice in it, nothing left once prepared). Nothing is
#: wrong with the microphone or the voice: it is never counted toward
#: stopping, and nothing collected is lost;
NON_FATAL = "non_fatal"
#: the capture or the voice is wrong (noisy, undecodable, another voice):
#: :func:`max_refusals` of these in a row stop the session.
FAULT = "fault"


@dataclass(frozen=True)
class Refusal:
    """Why a turn is not a sample: its class (:data:`NON_FATAL` /
    :data:`FAULT`), a stable code, and the words the user can act on."""

    kind: str
    code: str
    text: str


@dataclass
class EnrollmentReply:
    """What JARVIS says after a sample, and whether the session is over."""

    text: str
    done: bool = False
    enrolled: bool = False
    progress: float = 0.0
    #: :data:`ACCEPTED` / :data:`NON_FATAL` / :data:`FAULT` ("" for a reply to no turn).
    verdict: str = ""
    #: The refusal's code (``Refusal.code``), or "".
    code: str = ""


@dataclass
class EnrollmentSession:
    client: str
    speaker: str
    replaces_existing: bool
    started: float = field(default_factory=time.monotonic)
    last_heard: float = field(default_factory=time.monotonic)
    samples: List[_Sample] = field(default_factory=list)
    refusals_in_row: int = 0
    owner_confirmed: bool = False
    #: The capture channel the print is for ("" = the ``speaker_profiles``
    #: print itself) and how its audio was captured.
    channel: str = ""
    provenance: Dict[str, Any] = field(default_factory=dict)
    #: The operator's grant (``enroll_voiceprint``): set, the operator at the
    #: Mac authorised this session, and stopping is theirs (the command), not
    #: a judgement of the words.
    grant: str = ""
    #: The operator session's stage (``enrollment_staging``): where its
    #: accepted samples are kept until the print is stored ("" = not kept).
    stage_key: str = ""
    #: The speaker model the stage's embeddings were made by.
    model: Dict[str, Any] = field(default_factory=dict)

    @property
    def voiced_s(self) -> float:
        return sum(s.voiced_s for s in self.samples)

    @property
    def progress(self) -> float:
        need = voiced_seconds_required()
        by_speech = min(1.0, self.voiced_s / need) if need else 1.0
        by_count = min(1.0, len(self.samples) / max(1, min_samples()))
        return min(by_speech, by_count)

    def expired(self, now: Optional[float] = None) -> bool:
        return ((now or time.monotonic()) - self.last_heard) > idle_seconds()


def _wav_bytes(pcm16: bytes) -> bytes:
    """16 kHz mono 16-bit PCM in a WAV container (what the sample store reads)."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(_SAMPLE_RATE)
        w.writeframes(pcm16)
    return buf.getvalue()


class _HeldSessions(dict):
    """The desk's sessions in progress. Each one keeps the Mac awake as the
    power policy allows (``voice_enrollment`` in ``core.power_leases``) from
    the moment it is added until it is removed -- finished, cancelled or
    expired, by whichever path: the lease follows the dict, so no path can
    forget it."""

    def __init__(self) -> None:
        super().__init__()
        self._leases: Dict[str, Any] = {}

    def __setitem__(self, client: str, session: Any) -> None:
        self._let_go(client)
        super().__setitem__(client, session)
        try:
            from backend.core import power_leases
            self._leases[client] = power_leases.get().acquire("voice_enrollment")
        except Exception:  # noqa: BLE001 -- the enrollment never fails on the power policy
            logger.debug("[VoiceEnroll] no power lease", exc_info=True)

    def pop(self, client: Any, *default: Any) -> Any:
        self._let_go(client)
        return super().pop(client, *default)

    def __delitem__(self, client: str) -> None:
        self._let_go(client)
        super().__delitem__(client)

    def clear(self) -> None:
        for client in list(self):
            self._let_go(client)
        super().clear()

    def _let_go(self, client: Any) -> None:
        lease = self._leases.pop(client, None)
        if lease is None:
            return
        try:
            from backend.core import power_leases
            power_leases.get().release(lease)
        except Exception:  # noqa: BLE001
            logger.debug("[VoiceEnroll] power lease not let go", exc_info=True)


class VoiceEnrollmentDesk:
    """Holds the enrollment in progress (one per client) and judges each sample.

    The verification service is the only decoder and extractor used; it is
    taken from :mod:`backend.hud.voice_identity`, which owns warming it.
    """

    def __init__(self) -> None:
        self._sessions: Dict[str, EnrollmentSession] = _HeldSessions()
        self._quality = AudioQualityAnalyzer(_SAMPLE_RATE)

    # -- lifecycle ---------------------------------------------------------

    def active(self, client: Optional[str]) -> Optional[EnrollmentSession]:
        if not client:
            return None
        session = self._sessions.get(client)
        if session is not None and session.expired():
            logger.info("[VoiceEnroll] session for %s expired after %.0fs of silence "
                        "(%d sample(s) discarded)", client, idle_seconds(), len(session.samples))
            self._sessions.pop(client, None)
            return None
        return session

    async def begin(self, client: Optional[str]) -> EnrollmentReply:
        """Start learning the voice of whoever speaks next from ``client``."""
        if not client:
            return EnrollmentReply(
                "I can only learn your voice from the app you're talking to me "
                "through, and this request didn't come from one.", done=True)
        from backend.hud.voice_identity import get_voice_identity

        identity = get_voice_identity()
        identity.start_warming()
        existing = await identity.refresh_enrollment()
        speaker = existing or await _owner_profile_name()
        # No channel: the print goes to the stored profile, which records no
        # preparation and so is read as the whole clip (voice_preparation) --
        # its samples are prepared that way too. Per-microphone prints come
        # from begin_authorized, with the policy's preparation.
        self._sessions[client] = EnrollmentSession(
            client=client, speaker=speaker, replaces_existing=bool(existing))
        logger.info("[VoiceEnroll] began for %s (client %s, %s)", speaker, client,
                    "replacing the stored voiceprint" if existing else "first voiceprint")
        lead = ("I already have a voiceprint for you; I'll replace it once I've "
                "checked it's you. " if existing else "")
        return EnrollmentReply(
            f"{lead}Just talk to me naturally, a sentence or two at a time, about "
            f"anything at all. I need about {voiced_seconds_required():.0f} seconds "
            f"of your voice, and I'll tell you when I have it.")

    async def begin_authorized(self, client: str, *, grant: str, channel: str,
                               provenance: Dict[str, Any],
                               speaker: Optional[str] = None, fresh: bool = False) -> EnrollmentReply:
        """Start an enrollment the operator authorised at the Mac (no voice
        check: the voice failing is why they are re-enrolling). It carries
        on from the samples an earlier unfinished run of the same print kept
        (``enrollment_staging``), unless *fresh*."""
        from backend.hud.voice_identity import get_voice_identity

        identity = get_voice_identity()
        identity.start_warming()
        existing = await identity.refresh_enrollment()
        name = speaker or existing or await _owner_profile_name()
        from backend.voice_unlock import voice_preparation as vp
        # The print is enrolled with the policy's preparation, and records it:
        # every sample is prepared by it, and so is everything compared with the print.
        stamped = dict(provenance)
        stamped.setdefault("preprocessing", vp.current().stamp())
        session = EnrollmentSession(
            client=client, speaker=name, replaces_existing=bool(existing),
            owner_confirmed=True, channel=channel, provenance=stamped, grant=grant)
        resumed = await self._resume(session, fresh=fresh)
        self._sessions[client] = session
        logger.info("[VoiceEnroll] operator-authorised enrollment of %s on channel %s (grant %s)%s",
                    name, channel, grant[:8],
                    f", carrying on from {len(session.samples)} kept sample(s)" if resumed else "")
        lead = (f"Carrying on from {session.progress:.0%} ({len(session.samples)} samples kept from "
                f"the last run). " if resumed else "")
        return EnrollmentReply(
            f"{lead}Enrolling {name} on {channel}. Talk naturally, a sentence or two at a "
            f"time; I need about {voiced_seconds_required():.0f} seconds of your voice "
            f"over at least {min_samples()} utterances.", progress=session.progress)

    async def _resume(self, session: EnrollmentSession, *, fresh: bool) -> bool:
        """Name *session*'s stage and take the samples kept in it, unless
        *fresh* (the stage is discarded). True if any were taken."""
        from backend.voice_unlock import enrollment_staging as es

        prep = str((session.provenance.get("preprocessing") or {}).get("hash") or "")
        session.stage_key = es.stage_key(session.speaker, session.channel, prep)
        session.model = {k: v for k, v in _model_identity(await _verification_service(), 0).items()
                         if k != "dimension"}
        if fresh:
            await asyncio.to_thread(es.discard, session.stage_key)
            return False
        stage = await asyncio.to_thread(
            es.load, session.stage_key, ttl_s=staging_ttl_s(), model=session.model,
            speaker=session.speaker, channel=session.channel, preparation=prep)
        if stage is None or not stage.samples:
            return False
        session.samples = [_Sample(embedding=np.asarray(k.embedding, dtype=np.float32), quality=k.quality,
                                   voiced_s=k.voiced_s, wav=b"", transcript=k.transcript,
                                   utterance_id=k.utterance_id) for k in stage.samples]
        return True

    async def _keep(self, session: EnrollmentSession) -> None:
        """Keep the operator session's accepted samples (its stage). NEVER raises."""
        if not session.stage_key:
            return
        from backend.voice_unlock import enrollment_staging as es

        prep = str((session.provenance.get("preprocessing") or {}).get("hash") or "")
        await asyncio.to_thread(es.save, es.Stage(
            key=session.stage_key, speaker=session.speaker, channel=session.channel,
            preparation=prep, model=session.model, samples=es.staged(session.samples)))

    def cancel(self, client: Optional[str]) -> bool:
        return self._sessions.pop(client or "", None) is not None

    # -- one utterance -----------------------------------------------------

    async def offer(self, client: str, audio: Optional[bytes], transcript: str, *,
                    contaminated: bool = False, utterance_id: str = "",
                    continues: str = "", spans: Any = None) -> EnrollmentReply:
        """Judge one utterance as a sample. Called only while a session is active.

        *contaminated*: the capture says JARVIS's own voice is in it (the
        daemon's echo measure); such a sample is refused, never scored.

        *continues*: this turn resumed the turn *continues* after a pause. Its
        WORDS include that turn's, but its voice sample is the resumption's
        own audio (the daemon cuts it from where the speaker went on:
        ``Ears.swift``, live fix #7c), so the two samples are different
        speech and both are kept. Replacing the earlier one threw good
        speech away (2026-11-29: a 1.3 s resumption replaced a 3 s sample,
        and progress went from 86% to 79%)."""
        session = self.active(client)
        if session is None:
            return EnrollmentReply("", done=True)
        session.last_heard = time.monotonic()

        if contaminated:
            judge: Any = _refused(NON_FATAL, "own_voice", "My own voice was in that one, so I couldn't use it.")
        else:
            judge = self._judge(session, audio, transcript, spans=spans)
        wants_stop, judged = await asyncio.gather(
            _stop_not_asked() if session.grant else _asks_to_stop(transcript), judge)
        if wants_stop:
            self._sessions.pop(client, None)
            logger.info("[VoiceEnroll] stopped by the user after %d sample(s)", len(session.samples))
            return EnrollmentReply(
                "Okay, I've stopped, and I haven't kept anything I heard.", done=True)

        sample, refusal, measured = judged
        _log_turn(utterance_id, audio, spans, measured, refusal)
        if sample is None:
            if refusal.kind == NON_FATAL:
                # Too little of the owner's speech in this turn: nothing is
                # wrong, nothing is lost, and the run of faults is untouched.
                return EnrollmentReply(f"{refusal.text} Keep going.", progress=session.progress,
                                       verdict=NON_FATAL, code=refusal.code)
            session.refusals_in_row += 1
            if session.refusals_in_row >= max_refusals():
                self._sessions.pop(client, None)
                kept = (" I've kept what I had, so running the command again carries on from "
                        f"{session.progress:.0%}." if session.stage_key and session.samples else "")
                return EnrollmentReply(
                    f"I've stopped learning your voice: {refusal.text}{kept} You can ask me to "
                    f"try again whenever you like.", done=True, progress=session.progress,
                    verdict=FAULT, code=refusal.code)
            return EnrollmentReply(f"{refusal.text} Keep going.", progress=session.progress,
                                   verdict=FAULT, code=refusal.code)

        session.refusals_in_row = 0
        sample.utterance_id = utterance_id
        session.samples.append(sample)
        await self._keep(session)
        if session.progress < 1.0:
            return EnrollmentReply(
                f"Got it, that's {session.progress:.0%}. Keep talking.",
                progress=session.progress, verdict=ACCEPTED)
        return await self._finish(session)

    async def _judge(
        self, session: EnrollmentSession, audio: Optional[bytes], transcript: str,
        *, spans: Any = None,
    ) -> Tuple[Optional[_Sample], Optional[Refusal], Dict[str, float]]:
        """(the sample, None, its measures), or (None, why not, the measures
        taken before it was refused). The measures are numbers only
        (:func:`_log_turn`)."""
        measured: Dict[str, float] = {}
        if not audio:
            return None, Refusal(FAULT, "no_audio",
                                 "I didn't receive any audio with that, so I couldn't use it."), measured
        svc = await _verification_service()
        if svc is None:
            return None, Refusal(FAULT, "model_unavailable", "My voice model isn't loaded yet."), measured
        pcm = await svc._convert_audio_for_verification(audio)
        if not pcm:
            return None, Refusal(FAULT, "undecodable", "I couldn't decode the audio of that one."), measured
        samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
        measured["kept_s"] = len(samples) / _SAMPLE_RATE
        metrics = await self._quality.analyze_quality(samples, verbose=False)
        measured["snr_db"] = float(metrics.snr_db)
        if not metrics.is_acceptable:
            return None, Refusal(FAULT, "quality", _quality_reason(metrics)), measured
        voiced_s = float(metrics.vad_ratio) * len(samples) / _SAMPLE_RATE
        measured["voiced_s"] = voiced_s
        if voiced_s < shortest_sample_s():
            return None, Refusal(NON_FATAL, "too_little_speech",
                                 f"That one was too short ({voiced_s:.1f}s of speech; I need at "
                                 f"least {shortest_sample_s():.1f}s)."), measured
        # The quality is the clip's (its silence is the noise floor); the
        # embedding is of the clip prepared as the print records (voice_preparation).
        from backend.voice_unlock import voice_preparation as vp
        prep = vp.of_provenance(session.provenance)
        prepared = vp.prepare(prep, audio, spans)
        if prepared is None:
            return None, Refusal(NON_FATAL, "no_voice_prepared", "I couldn't find your voice in that one."), measured
        if prep != vp.WHOLE_CLIP:
            pcm = await svc._convert_audio_for_verification(prepared)
            if not pcm:
                return None, Refusal(FAULT, "undecodable", "I couldn't decode the audio of that one."), measured
        embedding = await svc._extract_speaker_embedding(pcm)
        if embedding is None:
            return None, Refusal(FAULT, "unreadable", "My voice model couldn't read that one."), measured
        embedding = np.asarray(embedding, dtype=np.float32).ravel()

        if session.replaces_existing and not session.owner_confirmed:
            from backend.hud.voice_identity import get_voice_identity

            verdict = await get_voice_identity().identify(audio, sample="enrollment")
            if not verdict.approves:
                return None, Refusal(FAULT, "not_the_owner", verdict.spoken_reason
                                     or "That didn't match the voice I already know, so I "
                                        "won't replace it."), measured
            session.owner_confirmed = True

        others = list(session.samples)
        if len(others) >= consistency_reference_min():
            centre = np.mean([s.embedding for s in others], axis=0)
            similarity = _cosine(embedding, centre)
            measured["consistency"] = similarity
            if similarity < consistency_floor():
                logger.info("[VoiceEnroll] refused an inconsistent sample (%.2f < %.2f)",
                            similarity, consistency_floor())
                return None, Refusal(FAULT, "inconsistent_voice",
                                     "That didn't sound like the same voice as before."), measured
        return _Sample(
            embedding=embedding,
            quality=float(metrics.quality_score),
            voiced_s=voiced_s,
            wav=_wav_bytes(pcm),
            transcript=transcript,
        ), None, measured

    async def _finish(self, session: EnrollmentSession) -> EnrollmentReply:
        kept, dropped = consistent_samples(session.samples, outlier_sigma(), outlier_min_gap())
        if dropped:
            logger.info("[VoiceEnroll] %d sample(s) left out of the voiceprint: unlike the rest "
                        "(scores %s, threshold %.2f)", len(dropped),
                        ", ".join(f"{d[1]:.2f}" for d in dropped), dropped[0][2])
            session.samples = kept
            await self._keep(session)
            if session.progress < 1.0:
                return EnrollmentReply(
                    f"One of those didn't sound like the rest, so I've left it out. A little "
                    f"more, please: that's {session.progress:.0%}.",
                    progress=session.progress, verdict=ACCEPTED)
        self._sessions.pop(session.client, None)
        summary = summarize_voiceprint(
            [s.embedding for s in session.samples], [s.quality for s in session.samples])
        try:
            await persist_voiceprint(session.speaker, summary, session.samples,
                                     channel=session.channel,
                                     authorization=("operator_grant" if session.grant
                                                    else "verified_owner" if session.replaces_existing
                                                    else "first_enrollment"),
                                     provenance={**session.provenance, "grant": session.grant}
                                     if session.grant else session.provenance)
        except Exception as exc:  # noqa: BLE001 -- said, never swallowed
            logger.error("[VoiceEnroll] could not store the voiceprint: %s", exc)
            kept = (" What I heard is kept, so running the command again carries on."
                    if session.stage_key else "")
            return EnrollmentReply(
                "I heard enough, but I couldn't save your voiceprint, so it isn't "
                f"set up yet.{kept}", done=True, verdict=FAULT, code="not_stored")
        if session.stage_key:
            from backend.voice_unlock import enrollment_staging as es
            await asyncio.to_thread(es.discard, session.stage_key)
        logger.info("[VoiceEnroll] enrolled %s: %d samples, %.1fs voiced, agreement "
                    "%.2f +/- %.2f, confidence %.2f", session.speaker, summary.samples,
                    session.voiced_s, summary.mean_similarity, summary.similarity_std,
                    summary.confidence)
        return EnrollmentReply(
            "That's enough, thank you. I know your voice now.",
            done=True, enrolled=True, progress=1.0, verdict=ACCEPTED)


def consistent_samples(samples: Sequence[Any], sigma: float,
                       min_gap: float = 0.0) -> Tuple[List[Any], List[Tuple[Any, float, float]]]:
    """The samples a voiceprint is built from, and those left out:
    (kept, [(sample, its score, the threshold)]). A sample's score is its
    similarity to the mean of all the others (leave-one-out); one is left
    out when it sits more than *sigma* robust deviations BELOW the median
    score (median absolute deviation, scaled to sigma) AND at least
    *min_gap* below it. Each sample was
    already checked against the voice collected before it; this catches
    the one that slipped in early, or a second voice that grew the centre
    toward itself. Fewer than three samples, or scores with no spread:
    nothing is left out."""
    n = len(samples)
    if n < 3:
        return list(samples), []
    stack = np.stack([np.asarray(s.embedding, dtype=np.float64).ravel() for s in samples])
    total = stack.sum(axis=0)
    scores = np.array([_cosine(stack[i], (total - stack[i]) / (n - 1)) for i in range(n)])
    median = float(np.median(scores))
    mad = float(np.median(np.abs(scores - median))) * 1.4826
    if mad <= 0:
        return list(samples), []
    threshold = min(median - sigma * mad, median - min_gap)
    kept = [s for s, v in zip(samples, scores) if v >= threshold]
    dropped = [(s, float(v), threshold) for s, v in zip(samples, scores) if v < threshold]
    return kept, dropped


def _quality_reason(metrics: "AudioQualityMetrics") -> str:
    """The analyser's own complaint, as the reason a sample was refused.

    Unquiet, its feedback holds only problems (and the verdict line, dropped
    here); a refusal on the overall score alone has no single complaint.
    """
    problems = [f for f in metrics.feedback if "QUALITY CHECK FAILED" not in f]
    return (f"I couldn't use that one: {problems[0]}" if problems
            else "I couldn't use that one; the recording wasn't clear enough.")


def shortest_sample_s() -> float:
    """Least speech one sample must hold: the verifier's own minimum
    (``mac_voice_loop.verifier_min_s``, the floor the gate scores from)."""
    from backend.audio.mac_voice_loop import verifier_min_s

    return verifier_min_s()


async def _refused(kind: str, code: str, text: str) -> Tuple[Optional[_Sample], Optional[Refusal], Dict[str, float]]:
    return None, Refusal(kind, code, text), {}


def _wav_seconds(audio: Optional[bytes]) -> Optional[float]:
    try:
        with wave.open(io.BytesIO(audio or b""), "rb") as w:
            return w.getnframes() / float(w.getframerate())
    except Exception:  # noqa: BLE001 -- not a WAV: unmeasured
        return None


def _log_turn(utterance_id: str, audio: Optional[bytes], spans: Any, measured: Dict[str, float],
              refusal: Optional[Refusal]) -> None:
    """One line per enrollment turn, numbers only: how long the capture
    window was, how much of it the capture's own speech detector called
    voiced (its spans, on the processed tap), how much the converter kept
    and the analyser called speech (on the raw tap's audio), and the
    verdict. A capture that hears seconds of speech in a window whose
    audio holds a fraction of a second says the two taps disagree about
    WHERE the speech is; both small says the turn held little speech."""
    try:
        window = _wav_seconds(audio)
        capture = (sum(max(0, int(e) - int(b)) for b, e in spans) / float(_SAMPLE_RATE)
                   if spans else None)
        fmt = lambda v: "-" if v is None else f"{v:.2f}"  # noqa: E731
        logger.info("[VoiceEnroll] turn %s: window %s s, capture voiced %s s, kept %s s, voiced %s s, "
                    "snr %s dB -> %s", (utterance_id or "?")[:8], fmt(window), fmt(capture),
                    fmt(measured.get("kept_s")), fmt(measured.get("voiced_s")), fmt(measured.get("snr_db")),
                    ACCEPTED if refusal is None else f"{refusal.kind}:{refusal.code}")
    except Exception:  # noqa: BLE001 -- a measure, never a reason to fail the turn
        logger.debug("[VoiceEnroll] turn not measured", exc_info=True)


async def _stop_not_asked() -> bool:
    return False


def _model_identity(svc: Any, dimension: int) -> Dict[str, Any]:
    """Which speaker model produced the embeddings (recorded with the print:
    a print is only comparable with embeddings of the same model)."""
    out: Dict[str, Any] = {"dimension": int(dimension)}
    try:
        from backend.voice_unlock.ml_engine_registry import get_ml_registry_sync

        reg = get_ml_registry_sync(auto_create=False)
        if reg is not None:
            fp = reg._get_local_parity_fingerprint().to_dict()
            out.update({k: fp[k] for k in ("model_source", "sample_rate", "load_strategy")
                        if fp.get(k)})
    except Exception:  # noqa: BLE001 -- identity is evidence, not a requirement
        pass
    status = getattr(svc, "get_ecapa_status", None)
    if callable(status):
        try:
            out["engine"] = {k: v for k, v in (status() or {}).items() if v is not None}
        except Exception:  # noqa: BLE001
            pass
    return out


async def _channel_acoustics(samples: Sequence[_Sample]) -> Dict[str, Any]:
    """The acoustic features of these samples, by the profile enhancer's own
    extraction and aggregation (the features the verifier fuses), or {}."""
    try:
        from backend.voice.speaker_verification_service import get_acoustic_enhancer

        enhancer = await get_acoustic_enhancer()
        extracted = await enhancer._extract_features_batch(
            [{"audio_data": s.wav} for s in samples])
        return enhancer._aggregate_features(extracted) if extracted else {}
    except Exception as exc:  # noqa: BLE001 -- the print stands without them
        logger.info("[VoiceEnroll] channel acoustic features unavailable (%s)", type(exc).__name__)
        return {}


async def _stored_print(db: Any, speaker: str) -> Optional[np.ndarray]:
    """The embedding ``speaker_profiles`` holds for *speaker* now, or None."""
    from backend.voice.embedding_ops import coerce_vector

    for p in (await db.get_all_speaker_profiles() or []):
        if isinstance(p, dict) and p.get("speaker_name") == speaker:
            raw = p.get("voiceprint_embedding", p.get("embedding"))
            if raw is None:
                return None
            v = coerce_vector(raw)
            return None if v is None or not np.asarray(v).size else np.asarray(v, dtype=np.float32)
    return None


async def persist_voiceprint(
    speaker: str, summary: VoiceprintSummary, samples: Sequence[_Sample] = (), *,
    channel: str = "", provenance: Optional[Dict[str, Any]] = None,
    authorization: str = "",
) -> int:
    """Store the voiceprint (and its samples) and make every reader see it.

    The write itself is the mutation pipeline's
    (``adaptive_enrollment.enroll_anchor``): the stored print is copied to
    the ledger first, a print for a capture *channel* becomes that channel's
    anchor, and without a channel (or with no stored print yet) it is also
    projected into ``speaker_profiles``. *authorization* says who allowed it
    (``AUTHORIZATIONS``); without one, nothing is stored.
    """
    from intelligence.learning_database import get_learning_database
    from backend.voice_unlock.adaptive_enrollment import enroll_anchor

    db = await get_learning_database()
    speaker_id = await db.get_or_create_speaker_profile(speaker)
    if speaker_id == -1:
        raise RuntimeError(f"no speaker profile could be created for {speaker!r}")
    stored = await _stored_print(db, speaker)
    svc = await _verification_service()
    record = dict(provenance or {})
    record.setdefault("created_at", time.time())
    record["model"] = _model_identity(svc, int(summary.embedding.size))
    phrases = [s.transcript for s in samples if (s.transcript or "").strip()]
    if phrases:
        # What the owner said: the phrases the impostor voices are rendered
        # saying (enroll_voiceprint impostors), so both sides say the same words.
        record["phrases"] = phrases
    heard = [s for s in samples if s.wav]     # a sample carried on from a stage kept no audio
    acoustics = await _channel_acoustics(heard) if channel and heard else {}
    if acoustics:
        record["acoustic_features"] = acoustics
    stats = {**summary.stats(), "voiced_s": float(sum(s.voiced_s for s in samples))}
    await enroll_anchor(speaker=speaker, channel=channel, embedding=summary.embedding,
                        authorization=authorization, db=db, speaker_id=speaker_id,
                        stored_print=stored, confidence=summary.confidence,
                        provenance=record, stats=stats)
    for s in heard:
        # The owner's own enrollment, given for the voiceprint: its audio is
        # kept, so the print can be rebuilt by a future model (kept_voice_sample).
        await db.record_voice_sample(
            speaker_name=speaker, audio_data=s.wav, transcription=s.transcript,
            audio_duration_ms=len(s.wav) / (2.0 * _SAMPLE_RATE) * 1000.0,
            quality_score=s.quality, keep_audio=True)

    if svc is not None:
        await svc.refresh_profiles()
    from backend.hud.voice_identity import get_voice_identity

    get_voice_identity().note_enrolled(speaker)
    return speaker_id


async def _verification_service() -> Any:
    """The loaded verification service, waiting for the warm-up already under way."""
    from backend.hud.voice_identity import get_voice_identity

    return await get_voice_identity().service()


async def _owner_profile_name() -> str:
    """The name the owner's voice profile is kept under.

    The verification service's owner profile when it has one (it names it
    from the declared owner, else the account), so enrollment fills the
    profile verification already looks up.
    """
    svc = await _verification_service()
    for name, profile in (getattr(svc, "speaker_profiles", None) or {}).items():
        if profile.get("is_primary_user"):
            return name
    from backend.core.owner import owner_full_name

    return owner_full_name().split()[0]


async def _asks_to_stop(transcript: str) -> bool:
    """Does this utterance ask to stop the enrollment? Judged by the Mind.

    Unknown (no words, Mind unreachable) is "no": the utterance stays a
    sample, and an abandoned session still ends on its own after a silence.
    """
    if not (transcript or "").strip():
        return False
    try:
        from backend.core.llm_json import parse_json_object
        from backend.core.prime_router import get_prime_router

        router = await get_prime_router()
        response = await asyncio.wait_for(
            router.generate(
                prompt=(
                    "JARVIS is learning the user's voice: the user was asked to talk "
                    "naturally about anything, and everything they say is a voice "
                    f"sample.\nThey just said: {transcript!r}\n\n"
                    "Are they asking JARVIS to stop or cancel learning their voice? "
                    'Respond ONLY with JSON: {"stop": true} or {"stop": false}'
                ),
                system_prompt="You judge one utterance. Return only JSON.",
                max_tokens=16,
                temperature=0.0,
            ),
            timeout=_env_float("JARVIS_VOICE_ENROLL_JUDGE_TIMEOUT_S", 8.0, 1.0, 60.0),
        )
        decision = parse_json_object(getattr(response, "content", None)) or {}
        return decision.get("stop") is True
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.info("[VoiceEnroll] stop judgement unavailable (%s); kept as a sample",
                    type(exc).__name__)
        return False


_DESK: Optional[VoiceEnrollmentDesk] = None


def get_enrollment_desk() -> VoiceEnrollmentDesk:
    global _DESK
    if _DESK is None:
        _DESK = VoiceEnrollmentDesk()
    return _DESK


__all__ = [
    "AudioQualityAnalyzer",
    "frame_classes",
    "otsu_upper",
    "measured_snr_db",
    "AudioQualityMetrics",
    "ACCEPTED",
    "FAULT",
    "NON_FATAL",
    "Refusal",
    "consistent_samples",
    "EnrollmentReply",
    "VoiceEnrollmentDesk",
    "VoiceprintSummary",
    "get_enrollment_desk",
    "persist_voiceprint",
    "summarize_voiceprint",
]
