"""axfacts -- what is worked out from Accessibility readings. Pure arithmetic."""
from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

Box = Tuple[float, float, float, float]


def grid(frame: Box, columns: int, rows: int) -> List[Tuple[float, float]]:
    """*columns* x *rows* points spread evenly INSIDE *frame* (never on its edge)."""
    x, y, w, h = frame
    return [(x + w * (c + 1) / (columns + 1), y + h * (r + 1) / (rows + 1))
            for r in range(rows) for c in range(columns)]


def lags_ms(seen_ns: Sequence[int], heard_ns: Sequence[int], within_ns: int) -> Tuple[List[float], int]:
    """For each moment a change was SEEN by asking (*seen_ns*), how long after it the nearest
    notification was HEARD (negative: the notification came first), when one came within
    *within_ns* either way. Returns those lags, and how many changes no notification was near.
    Each notification answers one change at most."""
    left, lags, unheard = sorted(heard_ns), [], 0
    for seen in sorted(seen_ns):
        near = min(left, key=lambda at: abs(at - seen), default=None)
        if near is None or abs(near - seen) > within_ns:
            unheard += 1
            continue
        left.remove(near)
        lags.append(round((near - seen) / 1e6, 3))
    return lags, unheard


def is_secret(subrole: Optional[str], secret_subroles: Sequence[str]) -> bool:
    return bool(subrole) and subrole in secret_subroles


def busiest(at_ns: Sequence[int], within_ns: int) -> int:
    """The most of *at_ns* that fall inside any stretch of *within_ns* (its far end not included)."""
    ordered, first, most = sorted(at_ns), 0, 0
    for last, at in enumerate(ordered):
        while at - ordered[first] >= within_ns:
            first += 1
        most = max(most, last - first + 1)
    return most


__all__ = ["Box", "busiest", "grid", "is_secret", "lags_ms"]
