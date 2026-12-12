"""Reference solution for Exercise 4.4 (the semantic loop breaker, §19.5)."""
from __future__ import annotations

import re
from collections import deque
from difflib import SequenceMatcher
from typing import Any, Mapping, Sequence, Tuple

WINDOW = 3
SIMILARITY = 0.9

Call = Tuple[str, Mapping[str, Any]]

_WS = re.compile(r"\s+")


def call_signature(calls: Sequence[Call]) -> str:
    parts = []
    for name, args in calls or ():
        args = args or {}
        arg_str = ",".join(f"{k}={args[k]}" for k in sorted(args, key=str))
        parts.append(f"{name or ''}({arg_str})")
    parts.sort()                     # the order of calls within a round does not matter
    return _WS.sub(" ", "|".join(parts).strip().lower())


class LoopBreaker:
    def __init__(self, window: int = WINDOW, threshold: float = SIMILARITY) -> None:
        self._window = max(2, int(window))
        self._threshold = threshold
        # deque(maxlen=...) is the ring buffer: appending drops the oldest entry.
        self._rounds: deque = deque(maxlen=self._window)

    def observe(self, calls: Sequence[Call]) -> bool:
        if not calls:
            return False
        sig = call_signature(calls)
        if not sig:
            return False
        self._rounds.append((frozenset(name or "" for name, _ in calls), sig))
        if len(self._rounds) < self._window:
            return False
        recent = list(self._rounds)
        # Only CONSECUTIVE pairs are compared, so similarity need not be transitive
        # across the window: a slow drift a -> b -> c trips even if a and c differ.
        for (na, sa), (nb, sb) in zip(recent, recent[1:]):
            if na != nb or SequenceMatcher(None, sa, sb).ratio() < self._threshold:
                return False
        return True

    def reset(self) -> None:
        self._rounds.clear()
