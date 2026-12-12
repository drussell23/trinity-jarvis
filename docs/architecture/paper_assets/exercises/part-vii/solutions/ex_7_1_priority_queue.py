"""Reference solution for Exercise 7.1."""
from __future__ import annotations

import heapq
import itertools
from typing import Any, List, Optional, Tuple

PRIORITY_MAP = {
    "voice_human": 0, "roadmap": 0, "test_failure": 1, "backlog": 2, "swe_bench_pro": 2,
    "ai_miner": 3, "architecture": 3, "exploration": 4, "capability_gap": 5,
    "runtime_health": 6,
}
URGENCY_BOOST = {"critical": 3, "high": 1, "normal": 0, "low": -1}
UNMAPPED_BASE = 99


def priority(source: str, urgency: str, n_files: int, confidence: float, dependency_credit: int = 0) -> int:
    base = PRIORITY_MAP.get(source, UNMAPPED_BASE)
    boost = URGENCY_BOOST.get(urgency, 0)
    files = max(n_files, 1)
    cost = 0 if files <= 1 else (1 if files <= 4 else 2)
    bonus = 1 if confidence >= 0.9 else 0
    return base - boost + cost - bonus - min(dependency_credit, 3)


class DispatchQueue:
    def __init__(self) -> None:
        self._heap: List[Tuple[int, int, Any]] = []
        self._seq = itertools.count()  # tie-breaker: arrival order, and items are never compared

    def push(self, item: Any, prio: int) -> None:
        heapq.heappush(self._heap, (prio, next(self._seq), item))

    def pop(self) -> Any:
        if not self._heap:
            raise IndexError("pop from an empty DispatchQueue")
        return heapq.heappop(self._heap)[2]

    def __len__(self) -> int:
        return len(self._heap)

    def peek(self) -> Optional[Any]:
        return self._heap[0][2] if self._heap else None
