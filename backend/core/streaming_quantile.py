"""streaming_quantile - one tail quantile of a stream, kept online in five numbers.

WHY
---
Both sides use it: O+V's senses judge a slow reading against their own tail
(``ouroboros.governance.sense_baseline``), and the desktop engine's sight hedge
asks a look again elsewhere when it is slower than its own p95
(``vision.understand.hedge``). The engine ships to consumers and O+V does not
(docs/architecture/desktop_distribution.md D2), so the estimator lives in
neither: here, in core, imported by both.

WHAT
----
:class:`P2Quantile` -- Jain and Chlamtac's P-squared estimator (1985). Pure: no
I/O, no state beyond its five markers. Python 3.9+.
"""
from __future__ import annotations

from typing import List, Optional


class P2Quantile:
    """The *p* quantile of the readings :meth:`add` is given, estimated online
    in constant memory (Jain and Chlamtac, 1985). Exact over the first five
    readings; then five markers, their heights moved by a piecewise
    parabolic fit as readings arrive."""

    def __init__(self, p: float) -> None:
        if not 0.0 < p < 1.0:
            raise ValueError(f"a quantile is between 0 and 1, not {p!r}")
        self.p = float(p)
        self.count = 0
        self._q: List[float] = []                                   # the markers' heights
        self._n = [1, 2, 3, 4, 5]                                   # their positions
        self._want = [1.0, 1.0 + 2 * p, 1.0 + 4 * p, 3.0 + 2 * p, 5.0]   # where they should be
        self._step = [0.0, p / 2, p, (1 + p) / 2, 1.0]

    def add(self, value: float) -> None:
        self.count += 1
        if self.count <= 5:
            self._q.append(float(value))
            self._q.sort()
            return
        k = self._cell(float(value))
        for i in range(k + 1, 5):
            self._n[i] += 1
        for i in range(5):
            self._want[i] += self._step[i]
        for i in (1, 2, 3):
            self._adjust(i)

    def _cell(self, x: float) -> int:
        q = self._q
        if x < q[0]:
            q[0] = x
            return 0
        if x >= q[4]:
            q[4] = x
            return 3
        return max(i for i in range(4) if q[i] <= x)

    def _adjust(self, i: int) -> None:
        q, n = self._q, self._n
        d = self._want[i] - n[i]
        if not ((d >= 1 and n[i + 1] - n[i] > 1) or (d <= -1 and n[i - 1] - n[i] < -1)):
            return
        step = 1 if d > 0 else -1
        fit = q[i] + step / (n[i + 1] - n[i - 1]) * (
            (n[i] - n[i - 1] + step) * (q[i + 1] - q[i]) / (n[i + 1] - n[i])
            + (n[i + 1] - n[i] - step) * (q[i] - q[i - 1]) / (n[i] - n[i - 1]))
        if not q[i - 1] < fit < q[i + 1]:
            fit = q[i] + step * (q[i + step] - q[i]) / (n[i + step] - n[i])
        q[i], n[i] = fit, n[i] + step

    def value(self) -> Optional[float]:
        """The estimate; None before the first reading (nearest rank over the first five)."""
        if not self._q:
            return None
        if self.count < 5:
            return self._q[min(len(self._q) - 1, max(0, int(-(-self.p * len(self._q) // 1)) - 1))]
        return self._q[2]


__all__ = ["P2Quantile"]
