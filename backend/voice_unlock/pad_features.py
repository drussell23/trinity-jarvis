"""
pad_features - what a clip's signal says about how it reached the microphone.

Presentation-attack detection (ISO/IEC 30107-3: is this a live voice, or a
recording played into the microphone?) is decided by a likelihood ratio
fitted to labelled evidence (the AdversarialEvaluator). This module only
MEASURES; it decides nothing, so it holds no decision threshold. Each
measure is chosen for what a replay physically does to a voice:

* Cepstral Peak Prominence (CPP): how far the voice's harmonic peak in the
  cepstrum stands above the cepstral trend. A replay is the voice convolved
  with TWO rooms' impulse responses (the one it was recorded in and the one
  it is played into) and a loudspeaker's response; each smears the
  harmonics and lowers CPP. Noise lowers it too, which is why the SNR is
  measured beside it and the evaluator conditions on it.
* The effective band: the contiguous frequency range around the speech
  spectrum's peak where speech stands above the clip's own noise floor. A
  phone loudspeaker cannot reproduce the low end, and a codec cuts the top.
* The long-term spectrum's shape: centroid, spread, and slope (dB per
  octave over the effective band).
* Flat-topped clipping: the share of samples in runs held at the clip's
  peak magnitude (an amplifier or converter at its limit holds the value; a
  voice's natural peak is one sample).
* Crest factor of the speech, and the measured SNR (``measured_snr_db``).

The speech frames and the noise floor are the two classes of
``frame_classes`` (Otsu over log frame energy): nothing here assumes a level.
The one prior is physiological: the range a human voice's fundamental
frequency can take (``JARVIS_PAD_F0_MIN_HZ`` / ``JARVIS_PAD_F0_MAX_HZ``),
which sets where in the cepstrum the harmonic peak may be looked for and how
long a frame must be to hold two periods of the lowest.

:func:`utterances` splits a long recording into utterances at the gaps
between them -- the quiet runs that are their own class, by the same split
over the run lengths, apart from the pauses inside sentences.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import math
import os
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

SCHEMA = "pad_features.1"
_TINY = np.finfo(np.float64).tiny

#: The measures of how the clip reached the microphone -- what the liveness
#: model reads (``liveness_evaluator``). The SNR is not one: it is what the
#: model conditions on, so that "noisy" never reads as "played back".
CHANNEL_MEASURES = ("cpp_mean_db", "cpp_sd_db", "band_low_hz", "band_high_hz", "centroid_hz",
                    "spread_hz", "slope_db_per_octave", "crest_db", "flat_top_share")

#: The measure sets a liveness model may read, most universal first.
#: ``universal``: what replaying does whatever plays it back -- the second
#: room's reverberation degrading the cepstral peak (CPP and its spread),
#: the dynamics a playback chain compresses (crest), a converter at its
#: limit (flat tops). ``channel``: all of the above plus the band and the
#: spectrum's shape, which also carry the playback device's own frequency
#: response -- a device signature as much as a replay one. Which set a model
#: uses is decided by the evidence (``liveness_evaluator.derive``: the
#: leave-one-source-out check), never assumed.
MEASURE_SETS = {
    "universal": ("cpp_mean_db", "cpp_sd_db", "crest_db", "flat_top_share"),
    "channel": CHANNEL_MEASURES,
}


def _env_float(name: str, default: float, lo: float, hi: float) -> float:
    try:
        raw = (os.environ.get(name, "") or "").strip()
        return max(lo, min(hi, float(raw))) if raw else default
    except (TypeError, ValueError):
        return default


def f0_range_hz() -> Tuple[float, float]:
    """The fundamental-frequency range of a human voice (a physiological
    prior: where the cepstral harmonic peak may be). Configurable; the lower
    bound is always below the upper."""
    lo = _env_float("JARVIS_PAD_F0_MIN_HZ", 50.0, 20.0, 1000.0)
    hi = _env_float("JARVIS_PAD_F0_MAX_HZ", 500.0, 40.0, 2000.0)
    return (lo, hi) if lo < hi else (min(lo, hi), max(lo, hi) + 1.0)


def _speech_frames(audio: np.ndarray, rate: int) -> Tuple[np.ndarray, np.ndarray, int]:
    """Frames long enough for two periods of the lowest f0, hopped by half,
    and which are speech (the louder class)."""
    from backend.voice.voiceprint_enrollment import otsu_upper

    lo, _hi = f0_range_hz()
    frame = max(8, int(math.ceil(2.0 * rate / lo)))
    hop = max(1, frame // 2)
    n = 1 + (len(audio) - frame) // hop if len(audio) >= frame else 0
    if n <= 0:
        return np.zeros((0, frame)), np.zeros(0, dtype=bool), frame
    idx = np.arange(frame)[None, :] + hop * np.arange(n)[:, None]
    frames = audio[idx]
    energy = np.mean(frames ** 2, axis=1)
    return frames, otsu_upper(np.log10(energy + _TINY)), frame


def _log_spectra(frames: np.ndarray) -> np.ndarray:
    """Hann-windowed power spectra of *frames*, in dB."""
    win = np.hanning(frames.shape[1])
    return 10.0 * np.log10(np.abs(np.fft.rfft(frames * win, axis=1)) ** 2 + _TINY)


def _cpp(frames: np.ndarray, rate: int) -> np.ndarray:
    """Cepstral Peak Prominence (dB) of each frame, by Hillenbrand's
    definition: the power cepstrum (the spectrum of the dB spectrum), itself
    in dB; its peak in the quefrency range of a voice's period (the f0
    prior); its height above the regression line fitted to the cepstrum over
    every quefrency from the shortest period on -- the trend the harmonic
    peak stands out of."""
    if not len(frames):
        return np.zeros(0)
    lo, hi = f0_range_hz()
    ceps = np.abs(np.fft.irfft(_log_spectra(frames), axis=1))
    half = ceps.shape[1] // 2
    ceps_db = 20.0 * np.log10(ceps[:, :half] + _TINY)
    q = np.arange(half) / float(rate)                          # quefrency, seconds
    fit = q >= 1.0 / hi
    peak = fit & (q <= 1.0 / lo)
    if peak.sum() < 2 or fit.sum() < 2:
        return np.zeros(0)
    out = np.empty(len(frames))
    qf, qp = q[fit], q[peak]
    for i in range(len(frames)):
        slope, icept = np.polyfit(qf, ceps_db[i, fit], 1)
        cp = ceps_db[i, peak]
        k = int(np.argmax(cp))
        out[i] = cp[k] - (slope * qp[k] + icept)
    return out


def _envelope(log_spec: np.ndarray, rate: int, n_fft: int) -> np.ndarray:
    """A dB spectrum with the harmonic fine structure removed: cepstral
    smoothing that keeps only quefrencies shorter than a voice's shortest
    period (the f0 prior), so the gaps between harmonics do not read as
    gaps in the band."""
    _lo, hi = f0_range_hz()
    c = np.fft.irfft(log_spec, n_fft)
    cut = max(1, int(rate / hi))
    c[cut: n_fft - cut + 1] = 0.0
    return np.fft.rfft(c, n_fft).real


def _band(speech_ltas: np.ndarray, noise_ltas: np.ndarray, freqs: np.ndarray) -> Tuple[Optional[float], Optional[float]]:
    """The contiguous range around the speech spectrum's peak where speech
    stands above the noise floor's spectrum."""
    above = speech_ltas > noise_ltas
    if not above.any():
        return None, None
    peak = int(np.argmax(np.where(above, speech_ltas, -np.inf)))
    a = peak
    while a > 0 and above[a - 1]:
        a -= 1
    b = peak
    while b + 1 < len(above) and above[b + 1]:
        b += 1
    return float(freqs[a]), float(freqs[b])


def _flat_top_share(audio: np.ndarray, noise_peak: float) -> float:
    """Share of samples in runs (two or more in a row) held at the clip's
    peak magnitude. Room noise added after the clipping rides on the plateau,
    so "at the peak" is within the clip's own noise excursion: the plateau
    lies within *noise_peak* (the noise class's peak amplitude) of the clip
    level, which the peak exceeds by at most *noise_peak* -- so within
    twice that of the peak. A clean natural peak is a sample or two."""
    if audio.size < 2:
        return 0.0
    mag = np.abs(audio)
    peak = float(mag.max())
    if peak <= 0:
        return 0.0
    tol = max(2.0 * float(noise_peak), float(np.spacing(np.float32(peak))))
    at = mag >= peak - tol
    run_start = at & ~np.concatenate(([False], at[:-1]))
    run_id = np.cumsum(run_start) * at
    if not at.any():
        return 0.0
    lengths = np.bincount(run_id[at])[1:]
    return float(lengths[lengths >= 2].sum()) / float(audio.size)


def measure(audio: Any, rate: int, *, basis: str = "raw_tap") -> Dict[str, Any]:
    """The measures of one clip (mono float in [-1, 1] at *rate*). Every
    value is a finite float or None (not measurable on this clip). NEVER
    raises on a degenerate clip; a clip with no speech class says so."""
    from backend.voice.voiceprint_enrollment import measured_snr_db

    x = np.nan_to_num(np.asarray(audio, dtype=np.float64).ravel())
    out: Dict[str, Any] = {"schema": SCHEMA, "basis": basis, "rate": int(rate),
                           "duration_s": float(x.size) / rate if rate else 0.0}
    frames, speech, _frame = _speech_frames(x, rate)
    out["speech_frames"] = int(speech.sum())
    out["snr_db"] = float(measured_snr_db(x.astype(np.float32), rate)) if x.size else 0.0
    noise_peak = float(np.max(np.abs(frames[~speech]))) if len(frames) and (~speech).any() and speech.any() else 0.0
    out["flat_top_share"] = _flat_top_share(x.astype(np.float32), noise_peak)
    keys = ("cpp_mean_db", "cpp_sd_db", "band_low_hz", "band_high_hz", "centroid_hz",
            "spread_hz", "slope_db_per_octave", "crest_db")
    out.update({k: None for k in keys})
    if not speech.any() or speech.all():
        return out
    cpp = _cpp(frames[speech], rate)
    if cpp.size:
        out["cpp_mean_db"], out["cpp_sd_db"] = float(np.mean(cpp)), float(np.std(cpp))
    n_fft = frames.shape[1]
    log_spec = _log_spectra(frames)
    freqs = np.fft.rfftfreq(n_fft, 1.0 / rate)
    s_env = _envelope(log_spec[speech].mean(axis=0), rate, n_fft)
    n_env = _envelope(log_spec[~speech].mean(axis=0), rate, n_fft)
    lo, hi = _band(s_env, n_env, freqs)
    out["band_low_hz"], out["band_high_hz"] = lo, hi
    out["band_resolution_hz"] = float(f0_range_hz()[1])     # the envelope's smoothing: edges resolve to this
    s_ltas = (10 ** (log_spec[speech] / 10.0)).mean(axis=0)
    w = s_ltas / (s_ltas.sum() + _TINY)
    centroid = float((w * freqs).sum())
    out["centroid_hz"] = centroid
    out["spread_hz"] = float(math.sqrt(max(0.0, float((w * (freqs - centroid) ** 2).sum()))))
    if lo is not None and hi is not None:
        sel = (freqs >= max(lo, freqs[1])) & (freqs <= hi)
        if sel.sum() >= 2:
            out["slope_db_per_octave"] = float(np.polyfit(np.log2(freqs[sel]),
                                                          10 * np.log10(s_ltas[sel] + _TINY), 1)[0])
    voiced = frames[speech].ravel()
    rms = float(np.sqrt(np.mean(voiced ** 2)))
    if rms > 0:
        out["crest_db"] = float(20 * np.log10(float(np.max(np.abs(voiced))) / rms))
    return {k: (None if isinstance(v, float) and not math.isfinite(v) else v) for k, v in out.items()}


def wav_floats(wav: bytes) -> Tuple[np.ndarray, int]:
    """Mono float samples and rate of a 16-bit PCM WAV (the gate's audio)."""
    import io
    import wave

    with wave.open(io.BytesIO(wav), "rb") as w:
        rate, width, ch = w.getframerate(), w.getsampwidth(), w.getnchannels()
        data = w.readframes(w.getnframes())
    if width != 2:
        raise ValueError(f"{width * 8}-bit WAV")
    x = np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0
    return (x.reshape(-1, ch).mean(axis=1) if ch > 1 else x), rate


def turn_floats(raw: Optional[Tuple[bytes, int]], wav: Optional[bytes],
                pcm16: Optional[Tuple[bytes, int]] = None) -> Tuple[np.ndarray, int, str]:
    """(samples, rate, basis) of one spoken turn, on the one basis it has:
    the raw tap (float32 LE samples before level normalisation) when the
    daemon sent them, else the gate's WAV, else headerless 16-bit PCM at a
    stated rate (what the legacy unlock verifiers hand on) -- each its own
    basis, so a clip is only ever judged by a model of the same signal.
    Raises ValueError with no audio."""
    if raw and raw[0]:
        from backend.audio.mac_voice_loop import floats_of

        return np.asarray(floats_of(raw[0]), dtype=np.float32), int(raw[1]), "raw_tap"
    if wav:
        x, rate = wav_floats(wav)
        return x, rate, "gate_wav"
    if pcm16 and pcm16[0]:
        data = pcm16[0][: len(pcm16[0]) // 2 * 2]
        return np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768.0, int(pcm16[1]), "pcm16"
    raise ValueError("no audio")


def measure_turn(raw: Optional[Tuple[bytes, int]], wav: Optional[bytes],
                 pcm16: Optional[Tuple[bytes, int]] = None) -> Dict[str, Any]:
    """The measures of one spoken turn (:func:`turn_floats`). Capture and the
    gate both measure here, so a clip is judged on the basis its evidence
    was measured on (the basis is in the result)."""
    x, rate, basis = turn_floats(raw, wav, pcm16)
    return measure(x, rate, basis=basis)


def utterances(audio: Any, rate: int, *, min_s: Optional[float] = None) -> List[Tuple[int, int]]:
    """(start, end) sample spans of the utterances in a long recording: speech
    runs, joined across the pauses inside them and split at the gaps between
    them. Which quiet runs are gaps is :func:`otsu_upper` over the quiet-run
    lengths -- the long class -- so no pause length is assumed; a recording
    whose pauses are all one class is one utterance. Spans shorter than
    *min_s* (default: the verifier's floor) are dropped."""
    from backend.audio.mac_voice_loop import verifier_min_s
    from backend.voice.voiceprint_enrollment import otsu_upper

    x = np.nan_to_num(np.asarray(audio, dtype=np.float64).ravel())
    frames, speech, frame = _speech_frames(x, rate)
    if not speech.any():
        return []
    hop = max(1, frame // 2)
    # Runs of quiet frames strictly between speech frames.
    idx = np.flatnonzero(speech)
    gaps = np.diff(idx) - 1                       # quiet frames between consecutive speech frames
    inner = gaps[gaps > 0]
    is_gap = np.zeros(gaps.size, dtype=bool)
    if inner.size >= 2:
        long_ = otsu_upper(np.log(inner.astype(np.float64)))
        is_gap[np.flatnonzero(gaps > 0)[long_]] = True
    floor = verifier_min_s() if min_s is None else float(min_s)
    spans: List[Tuple[int, int]] = []
    start = idx[0]
    for i, g in enumerate(is_gap):
        if g:
            spans.append((int(start * hop), int(idx[i] * hop + frame)))
            start = idx[i + 1]
    spans.append((int(start * hop), int(idx[-1] * hop + frame)))
    return [(a, min(b, x.size)) for a, b in spans if (min(b, x.size) - a) / float(rate) >= floor]


__all__ = ["CHANNEL_MEASURES", "MEASURE_SETS", "SCHEMA", "f0_range_hz", "measure", "measure_turn", "turn_floats", "utterances",
           "wav_floats"]
