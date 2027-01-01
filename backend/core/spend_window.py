"""When a call the ledger refuses can be paid for: the arithmetic alone.

Every limit is a sum over a window that ends at a known time -- an hour after
each call was made, the budget's midnight, the first of its month -- so the
moment a refused call would be taken is computed, never polled for
(:func:`hour_opens_at`, :func:`latest`). A call dearer than a limit itself is
never taken: waiting cannot help it (``Opening.at`` None).

An amount that would fit only to the last billionth waits for the next opening,
so a time given here is never refused for a rounding of the sum.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Iterable, Optional, Sequence, Tuple

WINDOW_S = 3600.0
_ROUNDING_USD = 1e-9


@dataclass(frozen=True)
class Opening:
    """When a call can be paid for (None: never, as the limits stand), and the
    limit it waits for or is dearer than ("" when nothing holds it back)."""

    at: Optional[float]
    limit: str = ""


def fits(spent: float, usd: float, limit: float) -> bool:
    return spent + usd <= limit - _ROUNDING_USD if spent > 0 else usd <= limit


def hour_opens_at(rows: Sequence[Tuple[float, float]], usd: float, limit: float, now: float) -> Optional[float]:
    """When a call of *usd* fits any 60 minutes under *limit*, given the hour's
    ``(made at, amount)`` *rows*, oldest first. One pass from the newest."""
    if usd > limit:
        return None
    newer = 0.0
    for made_at, amount in reversed(rows):
        newer += amount
        if not fits(newer, usd, limit):
            return made_at + WINDOW_S
    return now


def window_opens_at(spent: float, usd: float, limit: float, now: float, ends_at: float) -> Optional[float]:
    """The same for a window that empties at once, at *ends_at*."""
    if usd > limit:
        return None
    return now if fits(spent, usd, limit) else ends_at


def latest(found: Iterable[Tuple[str, Optional[float]]], now: float) -> Opening:
    """The last limit to open of ``(name, when)``; one that never does wins."""
    name, at = max(found, key=lambda one: math.inf if one[1] is None else one[1], default=("", now))
    return Opening(at, name) if at is None or at > now else Opening(now)


__all__ = ["Opening", "WINDOW_S", "fits", "hour_opens_at", "latest", "window_opens_at"]
