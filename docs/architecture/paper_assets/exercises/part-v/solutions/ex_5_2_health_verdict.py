"""Reference solution for Exercise 5.2."""
from __future__ import annotations

from collections import deque
from typing import Any, Deque, Dict, List, NamedTuple, Optional, Sequence, Tuple

UNKNOWN_STREAK_THRESHOLD = 3
TRANSITION_DEBOUNCE_S = 60.0
TREND_MAX_ENTRIES = 720

STATE_TABLE: Dict[str, Tuple[str, float]] = {
    "active": ("healthy", 1.0),
    "degraded": ("degraded", 0.5), "degrading": ("degraded", 0.5),
    "idle": ("healthy", 0.9), "paused": ("healthy", 0.9),
    "failed": ("unknown", 0.0), "error": ("unknown", 0.0), "offline": ("unknown", 0.0),
}


def adapt(raw: Any) -> Tuple[str, float]:
    if isinstance(raw, Exception) or not isinstance(raw, dict):
        return ("unknown", 0.0)
    state = raw.get("state", "")
    if isinstance(state, str) and state.lower() in STATE_TABLE:
        return STATE_TABLE[state.lower()]
    running = raw.get("running", None)
    # Identity tests, as in the real adapter: 1 and "yes" are neither True nor False.
    if running is True:
        return ("healthy", 1.0)
    if running is False:
        return ("unknown", 0.0)
    return ("degraded", 0.5)


def verdict(healths: Sequence[Tuple[str, str, float]], streaks: Dict[str, int]) -> str:
    if not healths:
        return "HEALTHY"
    if sum(1 for _, _, score in healths if score == 0.0) >= 2:   # exact literals, so == is safe
        return "CRITICAL"
    if any(s >= UNKNOWN_STREAK_THRESHOLD for s in streaks.values()):
        return "DEGRADED"
    if any(status in ("degraded", "unknown") for _, status, _ in healths):
        return "DEGRADED"
    return "HEALTHY"


class RoundResult(NamedTuple):
    verdict: str
    score: float
    heartbeat: Optional[str]


class Cortex:
    def __init__(self, names: Sequence[str], emit: bool = True, max_entries: int = TREND_MAX_ENTRIES) -> None:
        self._names = list(names)
        self._emit = emit
        self._streak: Dict[str, int] = {n: 0 for n in self._names}
        self._trend: Deque[Tuple[str, float]] = deque(maxlen=max_entries)   # O(1) eviction
        self._previous: Optional[str] = None
        self._last_sent = -TRANSITION_DEBOUNCE_S - 1.0

    def poll(self, raws: Dict[str, Any], now: float) -> RoundResult:
        healths = []
        for name in self._names:
            status, score = adapt(raws.get(name))
            self._streak[name] = self._streak[name] + 1 if status == "unknown" else 0
            healths.append((name, status, score))
        v = verdict(healths, self._streak)
        score = sum(s for _, _, s in healths) / len(healths) if healths else 1.0
        self._trend.append((v, score))
        beat = None
        if self._emit and self._previous is not None and v != self._previous:
            if now - self._last_sent >= TRANSITION_DEBOUNCE_S:
                beat = f"verdict_transition:{self._previous}->{v}"
                self._last_sent = now
            # else: dropped, with no catch-up later
        self._previous = v   # updated whether or not anything was sent
        return RoundResult(v, score, beat)

    def trend(self) -> List[Tuple[str, float]]:
        return list(self._trend)

    def streak(self, name: str) -> int:
        return self._streak[name]
