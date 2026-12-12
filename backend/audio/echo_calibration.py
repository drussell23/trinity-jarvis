"""
echo_calibration - the echo-contamination cut-off, derived from this Mac's room.

``jarvis-audiod probe-echo`` (operator-run: Daniel plays, the operator stays
silent) appends one record per run to the calibration ledger
``<JARVIS_AUDIOD_RUNTIME_DIR>/echo_calibration.jsonl`` -- append-only, schema
``echo_calibration.1`` -- holding the contamination the daemon's estimator
reads on the RAW tap in two conditions, window by window:

* ``null``     -- Daniel rendered but silent: no echo exists, so this is the
                  estimator's own floor on this microphone (finite-sample
                  bias, room noise);
* ``speaking`` -- Daniel through the speakers: pure echo.

The cut-off above which a segment's voiceprint is UNCERTAIN is the null
distribution's upper envelope: its ``JARVIS_AUDIOD_CONTAMINATION_QUANTILE``
quantile (default 0.99) plus ``JARVIS_AUDIOD_CONTAMINATION_MARGIN_SIGMA``
(default 2) standard deviations of the null -- anything measurably above "no
echo at all" is contamination. A record whose envelope does not sit below the
speaking distribution's median cannot tell echo from no echo and is not used.

The same record's ``processed_residual`` -- the PROCESSED tap's
echo-explained fraction while Daniel spoke alone, i.e. what the canceller
leaves of him -- seeds the daemon's double-talk detector
(``JARVISAudio/DoubleTalk.swift``): its mean and mean absolute deviation (the
statistics the daemon's Jacobson/Karels estimator keeps), the windows it
summarises and the window length they were measured over
(:class:`EchoResidual`, :func:`daemon_settings`). It is a different quantity
from the cut-off: the cut-off is the RAW tap with Daniel SILENT; the residual
is the processed tap with him SPEAKING. It comes from the same record as the
cut-off, so both describe one measurement of one microphone.

Calibration is per input device (the daemon's ``status.graph.input_device``):
a record measured on the MacBook microphone says nothing about AirPods. Until
a usable record exists for the current device the configured default
(``JARVIS_AUDIOD_CONTAMINATION_DEFAULT``, 0.1) is used, and :func:`cutoff`
says so (``basis = "default"``), so the status the operator reads is honest
about it.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger("JARVIS.EchoCalibration")

SCHEMA = "echo_calibration.1"
LEDGER_NAME = "echo_calibration.jsonl"


def _float_env(name: str, default: float, lo: float, hi: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        v = float(raw)
        if lo <= v <= hi:
            return v
    except ValueError:
        pass
    logger.warning("[EchoCalibration] invalid %s=%r; using %s", name, raw, default)
    return default


def default_cutoff() -> float:
    return _float_env("JARVIS_AUDIOD_CONTAMINATION_DEFAULT", 0.1, 0.0, 1.0)


def envelope_quantile() -> float:
    return _float_env("JARVIS_AUDIOD_CONTAMINATION_QUANTILE", 0.99, 0.5, 1.0)


def margin_sigma() -> float:
    return _float_env("JARVIS_AUDIOD_CONTAMINATION_MARGIN_SIGMA", 2.0, 0.0, 10.0)


def min_windows() -> int:
    """Fewest echo-only windows a residual distribution is believed from --
    the daemon's own ``JARVIS_AUDIOD_AEC_MIN_WINDOWS`` (same name, default 4)."""
    raw = (os.environ.get("JARVIS_AUDIOD_AEC_MIN_WINDOWS") or "").strip()
    try:
        v = int(raw) if raw else 4
        if v >= 2:
            return v
    except ValueError:
        pass
    logger.warning("[EchoCalibration] invalid JARVIS_AUDIOD_AEC_MIN_WINDOWS=%r; using 4", raw)
    return 4


def ledger_path() -> Path:
    from backend.audio.mac_audio_link import runtime_dir
    return runtime_dir() / LEDGER_NAME


def _quantile(xs: Sequence[float], q: float) -> float:
    s = sorted(xs)
    if not s:
        return 0.0
    pos = q * (len(s) - 1)
    lo, hi = int(math.floor(pos)), int(math.ceil(pos))
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


@dataclass(frozen=True)
class EchoResidual:
    """The echo-only processed residual of one calibration record."""
    mean: float
    #: Mean absolute deviation about the mean (the Jacobson/Karels deviation).
    deviation: float
    windows: int
    #: Length of each measured window, ms (the daemon applies the seed only to
    #: windows of this length: the estimator's bias depends on it).
    window_ms: float
    device: str

    def as_status(self) -> Dict[str, Any]:
        return {"mean": self.mean, "deviation": self.deviation, "windows": self.windows,
                "window_ms": self.window_ms, "device": self.device}


@dataclass(frozen=True)
class Cutoff:
    value: float
    #: ``calibrated`` (from the ledger) or ``default`` (no usable record).
    basis: str
    device: str = ""
    measured_at: str = ""
    null_n: int = 0
    speaking_median: Optional[float] = None
    reason: str = ""
    #: The same record's echo-only processed residual (None: not measured).
    echo_residual: Optional[EchoResidual] = None

    def as_status(self) -> Dict[str, Any]:
        return {"contamination_cutoff": self.value, "basis": self.basis, "device": self.device,
                "measured_at": self.measured_at, "null_windows": self.null_n,
                "speaking_median": self.speaking_median, "reason": self.reason,
                "echo_residual": self.echo_residual.as_status() if self.echo_residual else None}


def derive_residual(record: Dict[str, Any]) -> Optional[EchoResidual]:
    """The echo-only processed residual one record measured, or None (older
    record, too few windows, no window length)."""
    xs = [float(x) for x in record.get("processed_residual") or [] if isinstance(x, (int, float))]
    win, rate = record.get("window_samples"), record.get("sample_rate")
    if len(xs) < min_windows() or not isinstance(win, (int, float)) or not isinstance(rate, (int, float)) or rate <= 0:
        return None
    mean = sum(xs) / len(xs)
    return EchoResidual(mean=mean, deviation=sum(abs(x - mean) for x in xs) / len(xs), windows=len(xs),
                        window_ms=float(win) / float(rate) * 1000.0, device=str(record.get("input_device") or ""))


#: The daemon settings :func:`daemon_settings` writes; "" clears a previous seed.
SEED_SETTINGS = ("JARVIS_AUDIOD_AEC_SEED_MEAN", "JARVIS_AUDIOD_AEC_SEED_DEVIATION", "JARVIS_AUDIOD_AEC_SEED_WINDOWS",
                 "JARVIS_AUDIOD_AEC_SEED_WINDOW_MS", "JARVIS_AUDIOD_AEC_SEED_DEVICE")


def daemon_settings(c: Any) -> Dict[str, str]:
    """What the daemon takes from a cut-off: the no-echo level
    (``JARVIS_AUDIOD_AEC_READY_RESIDUAL``) and the echo-only residual seed for
    the device it was measured on (empty values when there is none, so a
    stale seed is cleared). Accepts any object with ``value`` (and optionally
    ``echo_residual``)."""
    out = {"JARVIS_AUDIOD_AEC_READY_RESIDUAL": f"{float(c.value):.6f}"}
    r = getattr(c, "echo_residual", None)
    vals = ((f"{r.mean:.6f}", f"{r.deviation:.6f}", str(r.windows), f"{r.window_ms:.3f}", r.device)
            if r is not None else ("",) * len(SEED_SETTINGS))
    out.update(zip(SEED_SETTINGS, vals))
    return out


def derive(record: Dict[str, Any]) -> Optional[Cutoff]:
    """The cut-off one ledger record supports, or None when it cannot separate."""
    null = [float(x) for x in record.get("null") or [] if isinstance(x, (int, float))]
    speaking = [float(x) for x in record.get("speaking") or [] if isinstance(x, (int, float))]
    if len(null) < 3 or len(speaking) < 3:
        return None
    mean = sum(null) / len(null)
    sd = math.sqrt(sum((x - mean) ** 2 for x in null) / max(1, len(null) - 1))
    envelope = min(1.0, _quantile(null, envelope_quantile()) + margin_sigma() * sd)
    med = _quantile(speaking, 0.5)
    if envelope >= med:
        return None
    return Cutoff(value=envelope, basis="calibrated", device=str(record.get("input_device") or ""),
                  measured_at=str(record.get("at") or ""), null_n=len(null), speaking_median=med,
                  reason=f"null q{envelope_quantile():.2f} + {margin_sigma():.1f} sd; speaking median {med:.2f}",
                  echo_residual=derive_residual(record))


def read_ledger(path: Optional[Path] = None) -> List[Dict[str, Any]]:
    p = path or ledger_path()
    out: List[Dict[str, Any]] = []
    try:
        with open(p, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("schema") == SCHEMA:
                    out.append(rec)
    except OSError:
        pass
    return out


def cutoff(device: str = "", *, path: Optional[Path] = None) -> Cutoff:
    """The cut-off for *device* (the daemon's current input). NEVER raises."""
    try:
        records = [r for r in read_ledger(path) if not device or r.get("input_device") == device]
        for rec in reversed(records):            # the latest measurement wins
            c = derive(rec)
            if c is not None:
                return c
        why = "no calibration for this input device" if not records else "calibration did not separate echo from silence"
    except Exception as exc:  # noqa: BLE001
        why = f"ledger unreadable: {exc}"
    return Cutoff(value=default_cutoff(), basis="default", device=device,
                  reason=f"{why}; run `jarvis-audiod probe-echo` (configured default in use)")


__all__ = ["Cutoff", "EchoResidual", "LEDGER_NAME", "SCHEMA", "SEED_SETTINGS", "cutoff", "daemon_settings",
           "default_cutoff", "derive", "derive_residual", "ledger_path", "min_windows", "read_ledger"]
