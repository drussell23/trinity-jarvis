"""settle -- when a change on the screen is ready to be asked about, in two regimes.

A step change (a dialog opening after a quiet spell) is asked about at once: no lag is added. A
run of changes (scrolling, typing, a video) is coalesced, and asked about once it stops, or once
the oldest change held has waited ``max_coalesce_s`` (freshness is bounded however long the
motion lasts).

Which regime holds is a CUSUM over the gaps between changes: each gap shorter than ``quiet_gap_s``
adds its shortfall less ``drift_s``, a longer one drains it; past ``threshold_s`` the screen is in
motion. How long to wait for the motion to stop adapts to its own rhythm: ``coalesce_factor``
times an EWMA of the gaps (weight ``gap_weight``), within ``[coalesce_floor_s, max_coalesce_s]``.
Times are the caller's (monotonic seconds): the detector reads no clock.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from . import policy

NOW = "now"
HOLD = "hold"
PART = "settle"


@dataclass(frozen=True)
class Settings:
    quiet_gap_s: float
    drift_s: float
    threshold_s: float
    gap_weight: float
    coalesce_factor: float
    coalesce_floor_s: float
    max_coalesce_s: float


def settings(given: Optional[Mapping[str, Any]] = None) -> Settings:
    found = policy.numbers(PART, Settings.__dataclass_fields__, given=given)
    if min(found.values()) < 0 or not 0 < found["gap_weight"] <= 1:
        raise policy.refuse(PART, "every value at least 0, gap_weight in (0, 1]")
    if found["coalesce_floor_s"] > found["max_coalesce_s"] or found["threshold_s"] <= 0:
        raise policy.refuse(PART, "coalesce_floor_s <= max_coalesce_s, threshold_s > 0")
    return Settings(**found)


class Settle:
    """One watched surface's changes: :meth:`observe` each, :meth:`due_at` for one held back."""

    def __init__(self, bounds: Settings) -> None:
        self._s = bounds
        self.reset()

    def reset(self) -> None:
        self._last: Optional[float] = None
        self._cusum = 0.0
        self._gap: Optional[float] = None
        self._held_since: Optional[float] = None

    @property
    def moving(self) -> bool:
        return self._cusum > self._s.threshold_s

    def observe(self, at: float) -> str:
        """A change at *at*: :data:`NOW` (ask now) or :data:`HOLD` (ask at :meth:`due_at`)."""
        gap = math.inf if self._last is None else max(0.0, at - self._last)
        self._last = at
        if math.isinf(gap):
            self._cusum = 0.0
        else:
            self._cusum = max(0.0, self._cusum + (self._s.quiet_gap_s - gap) - self._s.drift_s)
            w = self._s.gap_weight
            self._gap = gap if self._gap is None else w * gap + (1 - w) * self._gap
        if not self.moving:
            self._held_since = None
            return NOW
        if self._held_since is None:
            self._held_since = at
        return HOLD

    def due_at(self) -> Optional[float]:
        """When the change held back is to be asked about; None when nothing is held."""
        if self._held_since is None or self._last is None:
            return None
        s = self._s
        wait = min(max(s.coalesce_factor * (self._gap or 0.0), s.coalesce_floor_s), s.max_coalesce_s)
        return min(self._last + wait, self._held_since + s.max_coalesce_s)

    def asked(self) -> None:
        """The change held back was asked about."""
        self._held_since = None


__all__ = ["HOLD", "NOW", "Settings", "Settle", "settings"]
