"""cadence -- how long until the next sample.

``burst_interval_s`` for the first ``boot_burst_window_s`` and for
``spike_hold_s`` after any spike (page-ins, JARVIS's footprint growing, or
the kernel's memory pressure level above ``spike_pressure_above``); after
that the interval lengthens by ``relax_factor`` each sample until it reaches
``calm_interval_s``. Every bound comes from the policy."""
from __future__ import annotations

from typing import NamedTuple, Optional, Tuple

from .settings import Settings


class Signals(NamedTuple):
    pageins_per_s: Optional[float] = None
    footprint_mb_per_s: Optional[float] = None
    pressure_level: Optional[int] = None


def spike(s: Settings, signals: Signals) -> str:
    """The first spike *signals* show ("" for none)."""
    if signals.pageins_per_s is not None and signals.pageins_per_s >= s.spike_pageins_per_s:
        return "pageins"
    if signals.footprint_mb_per_s is not None and signals.footprint_mb_per_s >= s.spike_footprint_mb_per_s:
        return "footprint"
    if signals.pressure_level is not None and signals.pressure_level > s.spike_pressure_above:
        return "pressure"
    return ""


class Cadence:
    def __init__(self, s: Settings, started: float) -> None:
        self._s = s
        self._started = started
        self._interval = s.burst_interval_s
        self._spiked_at: Optional[float] = None
        self._spike = ""

    def next(self, now: float, signals: Signals) -> Tuple[float, str]:
        """(seconds until the next sample, why that long)."""
        s, found = self._s, spike(self._s, signals)
        if found:
            self._spiked_at, self._spike = now, found
        if now - self._started < s.boot_burst_window_s:
            self._interval, why = s.burst_interval_s, "boot"
        elif self._spiked_at is not None and now - self._spiked_at < s.spike_hold_s:
            self._interval, why = s.burst_interval_s, self._spike
        else:
            self._interval = min(s.calm_interval_s, self._interval * s.relax_factor)
            why = "calm" if self._interval >= s.calm_interval_s else "relaxing"
        return self._interval, why
