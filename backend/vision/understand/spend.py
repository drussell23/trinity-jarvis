"""spend -- a damped PI controller holding sight's spend to its budget.

What was spent is the spend ledger's word, never a tally kept here: :meth:`SpendControl.observe`
takes the ledger's running total for the stage's job (settled, lapsed and still held -- a
hedge's losing leg and a look cancelled by a newer change are in it, as every paid call is held
there before it leaves). The measured rate is an exponentially weighted rate of that total's
growth (dollars a second, time constant ``rate_tau_s``); the error is its excess over
``budget_usd_per_hour``, as a share of the budget. A ledger that cannot be read is full pressure.

The controller's output, the *pressure* in [0, 1], is ``kp * error + ki * integral``, and it
moves only ``damping`` of the way there each time it is read (no oscillation). Anti-windup: the
integral does not grow while the brakes are already full (conditional integration), and under
budget it bleeds down to 0 and stops there -- a busy minute does not hold the brakes on long
after, and a quiet hour does not bank credit to spend in a burst. Pressure 0 looks as often as ``min_gap_s`` allows;
1 waits ``max_gap_s`` between looks, so the money runs out evenly, never on the first busy
minute. (Phase 2c's learned salience reads the same pressure as its bar.)
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from . import policy

PART = "spend"


@dataclass(frozen=True)
class Settings:
    budget_usd_per_hour: float
    rate_tau_s: float
    kp: float
    ki: float
    damping: float
    min_gap_s: float
    max_gap_s: float


def settings(given: Optional[Mapping[str, Any]] = None) -> Settings:
    found = policy.numbers(PART, Settings.__dataclass_fields__, given=given)
    if min(found.values()) < 0 or found["budget_usd_per_hour"] <= 0 or found["rate_tau_s"] <= 0:
        raise policy.refuse(PART, "every value at least 0; budget_usd_per_hour and rate_tau_s above 0")
    if not 0 < found["damping"] <= 1 or found["min_gap_s"] > found["max_gap_s"] or found["ki"] <= 0:
        raise policy.refuse(PART, "damping in (0, 1], ki > 0, min_gap_s <= max_gap_s")
    return Settings(**found)


class SpendControl:
    def __init__(self, bounds: Settings, at: float) -> None:
        self._s = bounds
        self._at = at
        self._rate = 0.0                    # dollars a second, decayed
        self._total: Optional[float] = None # the ledger's total at the last reading
        self._integral = 0.0
        self._blind = False
        self.pressure = 0.0

    def _decay(self, at: float) -> float:
        dt = max(0.0, at - self._at)
        self._at = max(self._at, at)
        self._rate *= math.exp(-dt / self._s.rate_tau_s)
        return dt

    def observe(self, total_usd: float, at: float) -> None:
        """The ledger's running total for the stage at *at*. Its growth since the last reading is
        what was spent; a fall (a hold settled below what it held) corrects the rate down."""
        self._decay(at)
        self._blind = False
        if self._total is not None:
            self._rate = max(0.0, self._rate + (float(total_usd) - self._total) / self._s.rate_tau_s)
        self._total = float(total_usd)

    def unreadable(self, at: float) -> None:
        """The ledger could not be read: what was spent is unknown, so the pressure is full."""
        self._decay(at)
        self._blind = True

    def rate_usd_per_hour(self, at: float) -> float:
        self._decay(at)
        return self._rate * 3600.0

    def read(self, at: float) -> float:
        """The pressure now, after one damped step of the controller."""
        s = self._s
        dt = self._decay(at)
        if self._blind:
            self.pressure = 1.0
            return self.pressure
        error = (self._rate * 3600.0 - s.budget_usd_per_hour) / s.budget_usd_per_hour
        raw = s.kp * error + s.ki * self._integral
        if not (raw >= 1.0 and error > 0):
            self._integral = max(0.0, self._integral + error * dt / s.rate_tau_s)
        target = min(max(s.kp * error + s.ki * self._integral, 0.0), 1.0)
        self.pressure += s.damping * (target - self.pressure)
        return self.pressure

    def gap_s(self, at: float) -> float:
        """The least time between two looks at the pressure now."""
        s = self._s
        return s.min_gap_s + self.read(at) * (s.max_gap_s - s.min_gap_s)


__all__ = ["SpendControl", "Settings", "settings"]
