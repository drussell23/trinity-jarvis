"""system_telemetry -- one read-only view of the machine's CPU, for every caller.

``psutil.cpu_percent(interval=None)`` answers "CPU use since the last call" --
the last call by ANYONE in the process: psutil keeps one shared timestamp. The
kernel had 35 such calls (and 174 across backend/), each sizing a timeout or a
budget from a window the previous caller had just reset, often a millisecond
wide; the rest passed ``interval=0.1`` and slept a tenth of a second for it,
on the event loop among others.

This module is the one reader:

* the memory observer's latest sample for this kernel (``sovereign_sample.v1``:
  ``system.cpu_pct``, from the machine's own CPU tick counters), when one is
  fresh -- read from the capture file's tail, at most once per new sample;
* otherwise its own delta of ``psutil.cpu_times()`` since its own last
  reading -- nobody else's call resets it, and nothing sleeps.

"Fresh" is the observer's own cadence: older than two calm intervals
(``memory_sovereign.observer.calm_interval_s``) and the sample is not used.

Read-only: it starts nothing, writes nothing, and NEVER raises into a caller.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

#: How much of a capture's end is read to find its last sample (one row is ~2-6 KB).
_TAIL_BYTES = 65536


def _observer_place() -> Tuple[Optional[str], float]:
    """Where this machine's captures are, and how old a sample may be (s)."""
    try:
        from backend.core.sovereign_observer.launch import configured
        s = configured()
        return s.out_dir, 2.0 * s.calm_interval_s
    except Exception as exc:  # noqa: BLE001 -- no observer settings: the fallback answers
        logger.debug("[system_telemetry] observer settings unreadable: %s", exc)
        return None, 0.0


def _last_sample(path: str) -> Optional[Dict[str, Any]]:
    with open(path, "rb") as stream:
        stream.seek(max(0, os.fstat(stream.fileno()).st_size - _TAIL_BYTES))
        lines = stream.read().splitlines()
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue                    # the first, cut line; or one being written
        if isinstance(row, dict) and row.get("kind") == "sample":
            return row
    return None


def _first_row(path: str) -> Optional[Dict[str, Any]]:
    try:
        with open(path, "rb") as stream:
            row = json.loads(stream.readline())
        return row if isinstance(row, dict) else None
    except (OSError, ValueError):
        return None


class SystemTelemetryView:
    """The machine's CPU use, as the observer last saw it, else measured here."""

    def __init__(self, *, place: Callable[[], Tuple[Optional[str], float]] = _observer_place,
                 kernel_pid: Optional[int] = None, mono_ns: Callable[[], int] = time.monotonic_ns,
                 cpu_times: Optional[Callable[[], Any]] = None) -> None:
        self._place, self._pid, self._mono_ns = place, kernel_pid or os.getpid(), mono_ns
        self._cpu_times = cpu_times
        self._lock = threading.Lock()
        self._capture: Optional[str] = None
        self._seen: Tuple[int, Optional[Dict[str, Any]]] = (-1, None)
        self._last_times: Optional[Tuple[float, float]] = None
        self._last_pct: Optional[float] = None

    def cpu_percent(self, default: float = 0.0) -> float:
        """The machine's CPU use, 0-100 (all cores together); *default* when
        nothing is known yet."""
        with self._lock:
            found = _safely(self._observed)
            if found is None:
                found = _safely(self._measured)     # the observer failing never stops this one
        return default if found is None else found

    def _observed(self) -> Optional[float]:
        folder, max_age_s = self._place()
        if folder is None:
            return None
        path = self._capture or self._find_capture(folder)
        if path is None:
            return None
        size = os.stat(path).st_size
        if size != self._seen[0]:
            self._seen = (size, _last_sample(path))
        row = self._seen[1]
        if row is None or (self._mono_ns() - int(row.get("mono_ns", 0))) / 1e9 > max_age_s:
            return None
        found = (row.get("system") or {}).get("cpu_pct")
        return float(found) if isinstance(found, (int, float)) else None

    def _find_capture(self, folder: str) -> Optional[str]:
        from backend.core.sovereign_observer.capture import captures
        for path in reversed(captures(folder)):
            first = _first_row(path)
            if first and first.get("kind") == "session_start" and first.get("kernel_pid") == self._pid:
                self._capture = path
                return path
        return None

    def _measured(self) -> Optional[float]:
        """Own delta of the CPU time counters since this view's last reading."""
        times = (self._cpu_times or _psutil_cpu_times)()
        busy, total = _busy_total(times)
        before, self._last_times = self._last_times, (busy, total)
        if before is not None and total > before[1]:
            self._last_pct = round(100.0 * max(0.0, busy - before[0]) / (total - before[1]), 1)
        return self._last_pct


def _safely(read: Callable[[], Optional[float]]) -> Optional[float]:
    try:
        return read()
    except Exception as exc:  # noqa: BLE001 -- a view never fails its reader
        logger.debug("[system_telemetry] %s gave no CPU reading: %s", read.__name__, exc)
        return None


def _psutil_cpu_times() -> Any:
    import psutil
    return psutil.cpu_times()


def _busy_total(times: Any) -> Tuple[float, float]:
    values = times._asdict()
    total = float(sum(values.values()))
    idle = float(values.get("idle", 0.0)) + float(values.get("iowait", 0.0))
    return total - idle, total


_view: Optional[SystemTelemetryView] = None
_view_lock = threading.Lock()


def view() -> SystemTelemetryView:
    """The process's one view."""
    global _view
    with _view_lock:
        if _view is None:
            _view = SystemTelemetryView()
        return _view


def cpu_percent(default: float = 0.0) -> float:
    """The machine's CPU use, 0-100; *default* when nothing is known yet."""
    return view().cpu_percent(default)


_safely(view()._measured)   # the first window opens here: the first reader asks about the time since, not about nothing


__all__ = ["SystemTelemetryView", "cpu_percent", "view"]
