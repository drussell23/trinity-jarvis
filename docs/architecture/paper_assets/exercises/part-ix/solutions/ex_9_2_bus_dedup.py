"""Reference solution for Exercise 9.2."""
from __future__ import annotations

import hashlib
import json
from collections import OrderedDict, deque
from typing import Any, Deque, Dict, List, Sequence, Tuple

DEDUP_WINDOW_S = 60
DEDUP_RING_MAX = 10000
DEDUP_EVICT_PER_PUBLISH = 8
DELIVERY_TIMEOUT_S = 30.0


def topic_matches(pattern: str, topic: str) -> bool:
    m, n = len(pattern), len(topic)
    # nxt[j] is "pattern[i+1:] matches topic[j:]"; cur[j] is the same for pattern[i:].
    nxt = [False] * (n + 1)
    nxt[n] = True                                   # empty pattern matches only the empty rest
    for i in range(m - 1, -1, -1):
        c = pattern[i]
        cur = [False] * (n + 1)
        for j in range(n, -1, -1):
            if c == "#":                            # .*  : zero chars, or eat one and stay on '#'
                cur[j] = nxt[j] or (j < n and cur[j + 1])
            elif c == "*":                          # [^.]+ : eat one non-dot, then stop or keep going
                cur[j] = j < n and topic[j] != "." and (nxt[j + 1] or cur[j + 1])
            else:
                cur[j] = j < n and topic[j] == c and nxt[j + 1]
        nxt = cur
    return nxt[0]


def fingerprint(topic: str, source: str, payload: Dict[str, Any]) -> str:
    content = f"{topic}:{source}:{json.dumps(payload, sort_keys=True)}"
    return hashlib.sha256(content.encode()).hexdigest()[:16]


class FingerprintIndex:
    def __init__(self, window_s: float = DEDUP_WINDOW_S, ring_max: int = DEDUP_RING_MAX,
                 evict_per_publish: int = DEDUP_EVICT_PER_PUBLISH) -> None:
        self.window_s = window_s
        self.ring_max = ring_max
        self.evict_per_publish = evict_per_publish
        self._seen: "OrderedDict[str, float]" = OrderedDict()

    def admit(self, fp: str, now: float) -> bool:
        seen_at = self._seen.get(fp)
        if seen_at is not None and now - seen_at < self.window_s:
            return False                            # a duplicate does NOT refresh the stamp
        self._seen[fp] = now
        self._seen.move_to_end(fp)
        while len(self._seen) > self.ring_max:
            self._seen.popitem(last=False)
        for _ in range(self.evict_per_publish):
            if not self._seen:
                break
            oldest = next(iter(self._seen))
            if now - self._seen[oldest] < self.window_s:
                break                               # front is live: stop (true only for a monotone clock)
            self._seen.pop(oldest, None)
        return True

    def snapshot(self) -> List[Tuple[str, float]]:
        return list(self._seen.items())

    def __len__(self) -> int:
        return len(self._seen)


class RingIndex:
    def __init__(self, window_s: float = DEDUP_WINDOW_S, ring_max: int = DEDUP_RING_MAX) -> None:
        self.window_s = window_s
        self._ring: Deque[Tuple[str, float]] = deque(maxlen=ring_max)

    def admit(self, fp: str, now: float) -> bool:
        for f, ts in self._ring:
            if f == fp and now - ts < self.window_s:
                return False
        self._ring.append((fp, now))
        return True


def lane_schedule(arrivals: Sequence[float], durations: Sequence[Sequence[float]],
                  cap: float = DELIVERY_TIMEOUT_S) -> List[Tuple[float, List[float]]]:
    out: List[Tuple[float, List[float]]] = []
    free_at = float("-inf")
    for a, ds in zip(arrivals, durations):
        start = max(a, free_at)                     # the lane takes the next event only when idle
        finishes = [start + min(d, cap) for d in ds]
        free_at = max(finishes, default=start)      # gather: the slowest handler sets the pace
        out.append((start, finishes))
    return out
