"""Exercise 9.2 — the bus: topic patterns, a 64-bit fingerprint window, one lane at a time (§55).

Model of ``TrinityEventBus`` (``backend/core/trinity_event_bus.py``). Fill in every function and method
that raises ``NotImplementedError``. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-ix -k ex_9_2
Use only the standard library, and do not use the ``re`` module in ``topic_matches``.

Left out: the event store, the replay ring, the cross-repo transport, request/response, expiry,
source and priority filters, and the 1-50 ms queue poll.
"""
from __future__ import annotations

from typing import Any, Dict, List, Sequence, Tuple

DEDUP_WINDOW_S = 60             # EventBusConfig.DEDUP_WINDOW_SECONDS (trinity_event_bus.py:161)
DEDUP_RING_MAX = 10000          # EventBusConfig.DEDUP_RING_MAX (:164)
DEDUP_EVICT_PER_PUBLISH = 8     # EventBusConfig.DEDUP_EVICT_PER_PUBLISH (:168)
DELIVERY_TIMEOUT_S = 30.0       # EventBusConfig.DELIVERY_TIMEOUT (:152)


def topic_matches(pattern: str, topic: str) -> bool:
    """``Subscription.matches`` (trinity_event_bus.py:378-385) without regular expressions.

    The real method turns the pattern into ``^...$`` with "." literal, "*" as ``[^.]+`` (one or more
    characters, none of them a dot) and "#" as ``.*`` (zero or more characters of any kind).
    Every other character is literal. Patterns and topics here use only letters, digits, "_", "-",
    "." and, in patterns, "*" and "#". So "fs.changed.*" matches "fs.changed.modified" but not
    "fs.changed" or "fs.changed.a.b"; "fs.#" matches "fs." but not "fs".
    Required: dynamic programming, O(len(pattern) * len(topic)) time.
    """
    raise NotImplementedError


def fingerprint(topic: str, source: str, payload: Dict[str, Any]) -> str:
    """``TrinityEvent.fingerprint`` (:300-303): the first 16 hex characters of SHA-256 over
    ``f"{topic}:{source}:{json.dumps(payload, sort_keys=True)}"``."""
    raise NotImplementedError


class FingerprintIndex:
    """The O(1) dedup index of ``publish`` (:1062-1077) and ``_evict_stale_fingerprints`` (:994-1022)."""

    def __init__(self, window_s: float = DEDUP_WINDOW_S, ring_max: int = DEDUP_RING_MAX,
                 evict_per_publish: int = DEDUP_EVICT_PER_PUBLISH) -> None:
        raise NotImplementedError

    def admit(self, fp: str, now: float) -> bool:
        """Return False (deduplicated) if ``fp`` is held with a time t and ``now - t < window_s``;
        a duplicate changes nothing. Otherwise store ``fp -> now`` at the back of the order, then
        (1) pop from the front while more than ``ring_max`` are held, and (2) up to
        ``evict_per_publish`` times: stop if empty, stop if the front entry is younger than the
        window (``now - t < window_s``), else pop it. Return True. O(1) per call.
        ``now`` is whatever the caller's clock says; it may go backwards.
        """
        raise NotImplementedError

    def snapshot(self) -> List[Tuple[str, float]]:
        """The held ``(fp, t)`` pairs, front first."""
        raise NotImplementedError

    def __len__(self) -> int:
        raise NotImplementedError


class RingIndex:
    """The index before commit 798ec470c3: a ``deque(maxlen=ring_max)`` of ``(fp, t)`` pairs."""

    def __init__(self, window_s: float = DEDUP_WINDOW_S, ring_max: int = DEDUP_RING_MAX) -> None:
        raise NotImplementedError

    def admit(self, fp: str, now: float) -> bool:
        """False if ANY held pair has this fp and ``now - t < window_s``. Otherwise append
        ``(fp, now)`` (the deque drops its oldest pair when full) and return True. O(ring_max)."""
        raise NotImplementedError


def lane_schedule(arrivals: Sequence[float], durations: Sequence[Sequence[float]],
                  cap: float = DELIVERY_TIMEOUT_S) -> List[Tuple[float, List[float]]]:
    """One priority lane: ``_process_queue`` (:1366-1403) awaiting ``_deliver_event`` (:1405-1441).

    Event i is put on the lane's queue at ``arrivals[i]`` (non-decreasing); ``durations[i]`` lists
    how long each matching handler would run. The lane takes event i at
    ``start_i = max(arrivals[i], end_{i-1})``, runs its handlers concurrently, cuts each at ``cap``
    (``_execute_handler``, :1443-1475), and is free again at ``end_i``, the latest handler finish
    (``start_i`` if there are no handlers). Return ``[(start_i, [finish of each handler]), ...]``.
    O(total number of handlers).
    """
    raise NotImplementedError
