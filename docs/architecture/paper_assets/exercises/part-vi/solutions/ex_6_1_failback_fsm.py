"""Reference solution for Exercise 6.1 — the failback state machine (§40.7)."""
from __future__ import annotations

from typing import Callable, Optional

PRIMARY_READY = "PRIMARY_READY"
FALLBACK_ACTIVE = "FALLBACK_ACTIVE"
PRIMARY_DEGRADED = "PRIMARY_DEGRADED"
QUEUE_ONLY = "QUEUE_ONLY"

RECOVERY_PARAMS = {
    "RATE_LIMITED": (15.0, 120.0),
    "TIMEOUT": (45.0, 300.0),
    "SERVER_ERROR": (60.0, 600.0),
    "CONNECTION_ERROR": (120.0, 900.0),
    "CONTENT_FAILURE": (0.0, 0.0),
    "CONTEXT_OVERFLOW": (0.0, 0.0),
    "TEMPORAL_SHED": (0.0, 0.0),
    "TRANSIENT_TRANSPORT": (5.0, 30.0),
    "LOCAL_DEFECT": (0.0, 0.0),
}

PRIMARY_INNOCENT_MODES = frozenset({"CONTENT_FAILURE", "TEMPORAL_SHED", "LOCAL_DEFECT"})

FALLBACK_STAY_MODES = frozenset({
    "TIMEOUT", "RATE_LIMITED", "SERVER_ERROR", "CONTEXT_OVERFLOW", "CONTENT_FAILURE",
})



class FailbackFSM:
    def __init__(self, clock: Callable[[], float], required_probes: int = 3,
                 dwell_time_s: float = 45.0, rng: Optional[object] = None) -> None:
        self._clock = clock
        self._rng = rng
        self._required_probes = required_probes
        self._dwell_time_s = dwell_time_s
        self._state = PRIMARY_READY
        self._probes = 0
        self._first_probe_at: Optional[float] = None
        self._mode: Optional[str] = None
        self._failures = 0
        self._last_failure_at = 0.0
        self._delay = 0.0            # drawn once per failure, so every read gives one answer

    @property
    def state(self) -> str:
        return self._state

    @property
    def failure_mode(self) -> Optional[str]:
        return self._mode

    @property
    def consecutive_failures(self) -> int:
        return self._failures

    @property
    def consecutive_probes(self) -> int:
        return self._probes

    def _reset_probes(self) -> None:
        self._probes = 0
        self._first_probe_at = None

    # -- writers ---------------------------------------------------------------------
    def record_primary_failure(self, mode: str = "TIMEOUT") -> None:
        if self._state == QUEUE_ONLY:
            return  # dead end: only a probe can leave it, and the count stays frozen
        if mode in PRIMARY_INNOCENT_MODES:
            return  # the backstop: the zero rows of RECOVERY_PARAMS alone would not stop the flip
        self._state = FALLBACK_ACTIVE
        self._mode = mode            # latest mode wins; the count below is shared across modes
        self._failures += 1
        self._last_failure_at = self._clock()
        self._reset_probes()         # a fresh failure cancels any half-finished recovery
        self._delay = self._draw_delay(mode)

    def record_fallback_failure(self, mode: str = "TIMEOUT") -> None:
        if self._state != FALLBACK_ACTIVE:
            return
        if mode in FALLBACK_STAY_MODES:
            return  # allow-list of transient modes; anything else is fail-closed
        self._state = QUEUE_ONLY
        self._reset_probes()

    def record_probe_success(self) -> None:
        if self._state == PRIMARY_READY:
            return
        if self._state == QUEUE_ONLY:
            self._state = FALLBACK_ACTIVE
            self._reset_probes()
            # no return: the same probe is the first one counted below
        now = self._clock()
        if self._state == FALLBACK_ACTIVE:
            self._state = PRIMARY_DEGRADED
            self._probes = 1
            self._first_probe_at = now   # dwell measures time spent SEEING it healthy
        elif self._state == PRIMARY_DEGRADED:
            self._probes += 1
        self._maybe_promote(now)

    def _maybe_promote(self, now: float) -> None:
        if self._state != PRIMARY_DEGRADED or self._probes < self._required_probes:
            return
        if self._first_probe_at is not None and now - self._first_probe_at < self._dwell_time_s:
            return
        self._state = PRIMARY_READY
        self._reset_probes()
        self._failures = 0
        self._mode = None
        self._delay = 0.0

    def record_probe_failure(self) -> None:
        if self._state == PRIMARY_DEGRADED:
            self._state = FALLBACK_ACTIVE
            self._reset_probes()

    def record_primary_success(self) -> None:
        self._failures = 0
        self._mode = None
        self._delay = 0.0

    def _draw_delay(self, mode: str) -> float:
        base, cap = RECOVERY_PARAMS.get(mode, RECOVERY_PARAMS["TIMEOUT"])
        bound = min(cap, base * (2 ** max(self._failures - 1, 0)))
        if bound <= 0.0 or self._rng is None:
            return max(bound, 0.0)   # a zero window is no backoff, jittered or not
        return self._rng.uniform(0.0, bound)

    # -- readers ---------------------------------------------------------------------
    def recovery_eta(self) -> float:
        if self._failures == 0 or self._mode is None:
            return 0.0
        return self._last_failure_at + self._delay

    def should_attempt_primary(self) -> bool:
        if self._state == PRIMARY_READY or self._failures == 0:
            return True
        return self._clock() >= self.recovery_eta()

    def recommended_probe_interval(self) -> float:
        if self._state == PRIMARY_READY or self._failures == 0:
            return 30.0
        distance = self.recovery_eta() - self._clock()
        if distance > 60.0:
            return 60.0
        if distance > 30.0:
            return 20.0
        if distance > 0.0:
            return 10.0
        return 5.0
