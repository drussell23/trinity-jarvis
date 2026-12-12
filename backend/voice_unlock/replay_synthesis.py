"""
replay_synthesis - synthetic replays of the owner's own live captures, in memory, to bootstrap learning.

WHAT IT IS FOR, AND WHAT IT IS NOT
----------------------------------
The liveness model (``liveness_evaluator``) needs replay evidence: the
owner's voice played into the microphone. Until physical replays are
captured there is no model, nothing is confirmed live, and Adaptive
Continuous Enrollment (ACE) learns nothing. This module makes SYNTHETIC
replays from each live capture while it is in memory (a genuine capture
session; no audio is kept), recorded as ``origin: synthetic`` rows.

They bootstrap ONE thing: the liveness verdict ACE learns on. They never
confirm liveness for a command, and never count toward the gate's
readiness: a model that has only seen simulations would call a real
full-band replay live. Physical replays, once captured, take over for ACE
too (``liveness_evaluator``: ``bootstrap`` is consulted only where the
physical model is not derivable).

HOW A REPLAY IS SIMULATED
-------------------------
A live capture is already the voice through the owner's room and
microphone. A replay of it adds what playing it back does:

    live clip -> loudspeaker band -> codec -> playback room -> + room noise

* the loudspeaker's band: a band-pass (the low end a small driver cannot
  reproduce, the top a DAC/codec cuts; never above Nyquist);
* the codec: none, G.711 mu-law companding (mu = 255, 8-bit, the
  telephony standard), or narrowband (resampled to G.711's 8 kHz and back);
* the playback room: a statistical room impulse response (exponentially
  decaying noise -- Schroeder's diffuse-field model) with an RT60 drawn
  from the profile's range: convolved with the room already in the clip,
  the double reverberation CPP measures;
* noise: the clip's own quiet frames (``frame_classes``) mixed back in at
  the clip's own measured SNR, so the replay sits in the noise the live
  clip did.

The profiles are a declared PRIOR (``DEFAULT_PROFILES``, replaceable with
``JARVIS_PAD_SYNTHETIC_PROFILES``: a JSON list of the same shape), like the
voice's F0 range in ``pad_features``: physical ranges of playback devices,
not decision thresholds. Several profiles with different bands and codecs
are what let the hold-out check (each profile held out in turn) show
whether a model leans on one device's response rather than on replay
itself. Every row records the profile it was made with.

Deterministic per clip: the random draws are seeded by the clip's content.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
from dataclasses import dataclass
from typing import Any, Dict, List, Sequence, Tuple

import numpy as np

logger = logging.getLogger("JARVIS.ReplaySynthesis")

SCHEMA = "replay_synthesis.1"
ORIGIN = "synthetic"
CODECS = ("none", "mulaw", "narrowband")
#: G.711: mu-law's mu and the telephony sample rate.
G711_MU = 255.0
G711_RATE = 8000

DEFAULT_PROFILES: Tuple[Dict[str, Any], ...] = (
    {"name": "phone", "band_hz": [300.0, 8000.0], "codec": "none", "rt60_s": [0.2, 0.6]},
    {"name": "phone-call", "band_hz": [300.0, 3400.0], "codec": "narrowband", "rt60_s": [0.2, 0.6]},
    {"name": "laptop", "band_hz": [150.0, 8000.0], "codec": "none", "rt60_s": [0.2, 0.6]},
    {"name": "voice-memo", "band_hz": [100.0, 8000.0], "codec": "mulaw", "rt60_s": [0.2, 0.6]},
)


@dataclass(frozen=True)
class Profile:
    name: str
    band_hz: Tuple[float, float]
    codec: str
    rt60_s: Tuple[float, float]

    def as_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "band_hz": list(self.band_hz), "codec": self.codec, "rt60_s": list(self.rt60_s)}


def _profile(d: Dict[str, Any]) -> Profile:
    lo, hi = (float(v) for v in d["band_hz"])
    r0, r1 = (float(v) for v in d["rt60_s"])
    codec = str(d.get("codec") or "none")
    if not (0 <= lo < hi) or not (0 < r0 <= r1) or codec not in CODECS or not str(d.get("name") or ""):
        raise ValueError(f"bad synthetic replay profile {d!r}")
    return Profile(str(d["name"]), (lo, hi), codec, (r0, r1))


def profiles() -> List[Profile]:
    """The declared prior (``JARVIS_PAD_SYNTHETIC_PROFILES`` when set and
    valid; a malformed value is logged and the default stands)."""
    raw = (os.environ.get("JARVIS_PAD_SYNTHETIC_PROFILES") or "").strip()
    if raw:
        try:
            out = [_profile(d) for d in json.loads(raw)]
            if out and len({p.name for p in out}) == len(out):
                return out
            raise ValueError("profiles must be a non-empty list with distinct names")
        except Exception as exc:  # noqa: BLE001
            logger.error("[ReplaySynthesis] JARVIS_PAD_SYNTHETIC_PROFILES ignored: %s", exc)
    return [_profile(d) for d in DEFAULT_PROFILES]


def _band(x: np.ndarray, rate: int, lo: float, hi: float) -> np.ndarray:
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(x.size, 1.0 / rate)
    X[(f < lo) | (f > min(hi, rate / 2.0))] = 0
    return np.fft.irfft(X, x.size)


def _codec(x: np.ndarray, rate: int, codec: str) -> np.ndarray:
    if codec == "mulaw":
        peak = float(np.max(np.abs(x))) or 1.0
        y = x / peak
        c = np.sign(y) * np.log1p(G711_MU * np.abs(y)) / math.log1p(G711_MU)
        q = np.round(c * 127.0) / 127.0                      # 8 bits
        return peak * np.sign(q) * np.expm1(np.abs(q) * math.log1p(G711_MU)) / G711_MU
    if codec == "narrowband" and rate > G711_RATE:
        from math import gcd

        from scipy.signal import resample_poly

        g = gcd(rate, G711_RATE)
        down = resample_poly(x, G711_RATE // g, rate // g)
        return resample_poly(down, rate // g, G711_RATE // g)[: x.size]
    return x


def room(rt60_s: float, rate: int, rng: np.random.Generator) -> np.ndarray:
    """A statistical room impulse response: a direct path, then diffuse
    noise decaying 60 dB over *rt60_s* (Schroeder)."""
    n = max(2, int(rt60_s * rate))
    t = np.arange(n) / float(rate)
    h = rng.standard_normal(n) * np.exp(-math.log(1000.0) * t / rt60_s)
    h[0] = 1.0
    return h / float(np.max(np.abs(h)))


def _seed(x: np.ndarray, name: str) -> int:
    return int.from_bytes(hashlib.sha256(np.asarray(x, dtype="<f4").tobytes() + name.encode()).digest()[:8], "big")


def replay_of(x: Any, rate: int, profile: Profile) -> np.ndarray:
    """One synthetic replay of the live clip *x* (mono float, [-1, 1])."""
    from backend.voice.voiceprint_enrollment import frame_classes, measured_snr_db
    from backend.voice_unlock.adversarial_capture import mix_at_snr

    clip = np.nan_to_num(np.asarray(x, dtype=np.float64).ravel())
    rng = np.random.default_rng(_seed(clip, profile.name))
    rt60 = float(rng.uniform(*profile.rt60_s))
    y = _codec(_band(clip, rate, *profile.band_hz), rate, profile.codec)
    y = np.convolve(y, room(rt60, rate, rng))[: clip.size]
    peak_in, peak_out = float(np.max(np.abs(clip))), float(np.max(np.abs(y)))
    if peak_out > 0:
        y = y * (peak_in / peak_out)
    # The room's own noise, at the live clip's own SNR.
    frame = max(1, rate // 20)
    _energies, loud = frame_classes(clip.astype(np.float32), frame)
    quiet = [clip[i * frame:(i + 1) * frame] for i in np.flatnonzero(~loud)]
    if quiet:
        bed = np.concatenate(quiet)
        snr = float(measured_snr_db(clip.astype(np.float32), rate))
        return mix_at_snr(y.astype(np.float32), bed.astype(np.float32), snr, rate)
    return np.clip(y, -1.0, 1.0).astype(np.float32)


def replays_of(x: Any, rate: int, chosen: Sequence[Profile] = ()) -> List[Tuple[Profile, np.ndarray]]:
    """A synthetic replay of *x* per profile."""
    return [(p, replay_of(x, rate, p)) for p in (list(chosen) or profiles())]


__all__ = ["CODECS", "DEFAULT_PROFILES", "ORIGIN", "Profile", "SCHEMA", "profiles", "replay_of", "replays_of", "room"]
