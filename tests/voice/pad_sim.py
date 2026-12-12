"""Simulated liveness evidence for the liveness tests: no microphone, no audio
kept. A live clip is a harmonic voice through ONE room; a replay is the voice
through the recording room, a loudspeaker's band, and the playback room --
the physics ``pad_features`` measures. Each clip is set at a target SNR
against white noise, so the evidence spans an SNR range."""
from __future__ import annotations

import io
import wave
from functools import lru_cache
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np

RATE = 16000

#: Loudspeaker bands (Hz) of the simulated replay sources.
SOURCES = {"phone": (400.0, 3400.0), "tablet": (300.0, 4000.0), "speaker": (200.0, 5000.0)}


def voice(seconds: float, f0: float, seed: int, level: float = 0.2) -> np.ndarray:
    rng = np.random.default_rng(seed)
    t = np.arange(int(seconds * RATE)) / RATE
    f = f0 * (1 + 0.03 * np.sin(2 * np.pi * 3 * t))
    ph = 2 * np.pi * np.cumsum(f) / RATE
    x = sum((1.0 / k) * np.sin(k * ph) for k in range(1, 40) if k * f0 < 7600)
    env = 0.5 * (1 + np.sin(2 * np.pi * 2.5 * t + rng.uniform(0, 6))) ** 2
    return (level * x * env / np.max(np.abs(x))).astype(np.float32)


def rir(rt60: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(rt60 * RATE)
    t = np.arange(n) / RATE
    h = rng.standard_normal(n) * np.exp(-6.9 * t / rt60)
    h[0] = 1.0
    return h / np.max(np.abs(h))


def conv(x: np.ndarray, h: np.ndarray) -> np.ndarray:
    y = np.convolve(x, h)[: x.size]
    return (y / np.max(np.abs(y)) * np.max(np.abs(x))).astype(np.float32)


def band(x: np.ndarray, lo: float, hi: float) -> np.ndarray:
    X = np.fft.rfft(x)
    f = np.fft.rfftfreq(x.size, 1 / RATE)
    X[(f < lo) | (f > hi)] = 0
    return np.fft.irfft(X, x.size).astype(np.float32)


def at_snr(x: np.ndarray, snr_db: float, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    pad = np.zeros(int(0.6 * RATE), np.float32)
    y = np.concatenate([pad, x, pad])
    n = rng.standard_normal(y.size).astype(np.float32)
    n *= np.sqrt(np.mean(x ** 2) / 10 ** (snr_db / 10) / np.mean(n ** 2))
    return (y + n).astype(np.float32)


def clip(live: bool, seed: int, snr_db: float, source: str = "phone") -> np.ndarray:
    rng = np.random.default_rng(seed)
    x = voice(float(rng.uniform(1.6, 2.6)), float(rng.uniform(105, 150)), seed)
    if live:
        y = conv(x, rir(0.3, 1000 + seed))
    elif source == "live-like":
        # A loudspeaker with a full band, played in an anechoic box: what
        # the measures cannot tell from a live voice.
        y = conv(x, rir(0.3, 1000 + seed))
    else:
        lo, hi = SOURCES[source]
        y = conv(band(conv(x, rir(0.4, 2000 + seed)), lo, hi), rir(0.35, 3000 + seed))
    return at_snr(y, snr_db, seed)


def row(live: bool, seed: int, snr_db: float, source: str = "phone", *, device: str = "mic",
        basis: str = "raw_tap") -> Dict[str, Any]:
    from backend.voice_unlock import pad_features as pf

    f = pf.measure(clip(live, seed, snr_db, source), RATE, basis=basis)
    r: Dict[str, Any] = {"kind": "genuine_live" if live else "replay", "origin": "live", "device_key": device,
                         "device": device, "snr_db": f["snr_db"], "features": f}
    if not live:
        r["source"] = source
    return r


@lru_cache(maxsize=None)
def _rows(n_live: int, per_source: int, sources: Tuple[str, ...], lo: float, hi: float) -> Tuple[Dict[str, Any], ...]:
    rng = np.random.default_rng(7)
    out: List[Dict[str, Any]] = [row(True, i, float(rng.uniform(lo, hi))) for i in range(n_live)]
    for j, src in enumerate(sources):
        out += [row(False, 100 * (j + 1) + i, float(rng.uniform(lo, hi)), src) for i in range(per_source)]
    return tuple(out)


def rows(n_live: int = 24, per_source: int = 8, sources: Sequence[str] = ("phone", "tablet", "speaker"),
         snr: Tuple[float, float] = (15.0, 35.0)) -> List[Dict[str, Any]]:
    """Live and replay rows (cached: measuring is the slow part)."""
    return [dict(r) for r in _rows(n_live, per_source, tuple(sources), snr[0], snr[1])]


class EvidenceSet:
    """The ``AdversarialSet`` surface the evaluators read."""

    def __init__(self, rows_: Sequence[Dict[str, Any]]):
        self.rows = list(rows_)

    def of_kind(self, kind: str) -> Tuple[List[Optional[np.ndarray]], List[Dict[str, Any]]]:
        rs = [r for r in self.rows if r["kind"] == kind]
        return [None] * len(rs), rs


def wav_of(x: np.ndarray, rate: int = RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes((np.clip(x, -1, 1) * 32767).astype("<i2").tobytes())
    return buf.getvalue()


def f32_of(x: np.ndarray) -> bytes:
    return np.asarray(x, dtype="<f4").tobytes()


TARGETS = {"read": 0.01, "act": 0.002}


@lru_cache(maxsize=None)
def _gate_evidence(device_key: str) -> Tuple[str, bytes, bytes]:
    from backend.voice_unlock import liveness_evaluator as le

    rs = [{**r, "device_key": device_key} for r in rows(sources=("phone",))]
    record = le.report(le.evaluate([EvidenceSet(rs)], TARGETS), TARGETS)
    m = record["models"][le.model_key(device_key, "raw_tap")]
    lo, hi = m["discriminant"]["snr_range_db"]
    mid = (lo + hi) / 2
    import json

    from backend.voice_unlock import pad_features as pf

    def first(live: bool, want: str) -> bytes:
        for seed in range(5000, 5040):
            x = clip(live, seed, mid, "phone")
            v, _, _ = le.judge(record, device_key=device_key, measures=pf.measure(x, RATE, basis="raw_tap"),
                               level="act")
            if v == want:
                return f32_of(x)
        raise AssertionError(f"no simulated clip judged {want}")

    return json.dumps(record), first(True, le.LIVE), first(False, le.NOT_LIVE)


def gate_evidence(device_key: str) -> Tuple[Dict[str, Any], bytes, bytes]:
    """A liveness record fitted to simulated evidence through *device_key*,
    a raw-tap live clip it judges live, and a phone replay it judges not."""
    import json

    rec, live, replay = _gate_evidence(device_key)
    return json.loads(rec), live, replay
