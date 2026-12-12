"""Exercise 7.1 — the intake priority score and a stable dispatch queue (§50).

Fill in ``priority`` and ``DispatchQueue``. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-vii -k ex_7_1
Use only the standard library.
"""
from __future__ import annotations

from typing import Any, Optional

# The source tiers and urgency boosts of unified_intake_router.py (§50.1). Lower is more urgent.
PRIORITY_MAP = {
    "voice_human": 0, "roadmap": 0, "test_failure": 1, "backlog": 2, "swe_bench_pro": 2,
    "ai_miner": 3, "architecture": 3, "exploration": 4, "capability_gap": 5,
    "runtime_health": 6,
}
URGENCY_BOOST = {"critical": 3, "high": 1, "normal": 0, "low": -1}
UNMAPPED_BASE = 99


def priority(source: str, urgency: str, n_files: int, confidence: float, dependency_credit: int = 0) -> int:
    """The core of ``_compute_priority``: base - urgency + file cost - confidence bonus - capped credit.

    File cost is 0 for at most one file (an empty list counts as one), 1 for two to four, 2 for five or
    more. The confidence bonus is 1 when confidence >= 0.9. Dependency credit is capped at 3.
    An unknown source has base 99, an unknown urgency boost 0.
    """
    raise NotImplementedError


class DispatchQueue:
    """A min-priority queue that pops equal priorities in arrival order (FIFO), O(log n) per operation."""

    def push(self, item: Any, prio: int) -> None:
        raise NotImplementedError

    def pop(self) -> Any:
        """Remove and return the item with the lowest priority; raise IndexError when empty."""
        raise NotImplementedError

    def __len__(self) -> int:
        raise NotImplementedError

    def peek(self) -> Optional[Any]:
        """The item ``pop`` would return, or None when empty."""
        raise NotImplementedError
