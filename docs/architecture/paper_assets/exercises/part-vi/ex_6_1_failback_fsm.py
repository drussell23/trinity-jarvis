"""Exercise 6.1 — the failback state machine (§40.7).

Reimplement ``FailbackStateMachine`` (backend/core/ouroboros/governance/candidate_generator.py:2224)
as a small object with an injected clock. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-vi -k ex_6_1
Use only the standard library.

What is left out: logging, ``content_failure_count`` and the unreachable CONTENT_FAILURE branch
of ``recovery_eta``. States and failure modes are plain strings (the names of the real enums).
"""
from __future__ import annotations

from typing import Callable, Optional

# The four states (candidate_generator.py:2027-2033).
PRIMARY_READY = "PRIMARY_READY"
FALLBACK_ACTIVE = "FALLBACK_ACTIVE"
PRIMARY_DEGRADED = "PRIMARY_DEGRADED"
QUEUE_ONLY = "QUEUE_ONLY"

# Mode -> (base_s, max_s), copied from _RECOVERY_PARAMS (candidate_generator.py:2072-2099).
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

# Modes that never penalise the primary (_PRIMARY_INNOCENT_MODES, :2107-2111).
PRIMARY_INNOCENT_MODES = frozenset({"CONTENT_FAILURE", "TEMPORAL_SHED", "LOCAL_DEFECT"})

# Fallback failures that leave the machine in FALLBACK_ACTIVE (:2355-2357). Every other mode
# sends it to QUEUE_ONLY.
FALLBACK_STAY_MODES = frozenset({
    "TIMEOUT", "RATE_LIMITED", "SERVER_ERROR", "CONTEXT_OVERFLOW", "CONTENT_FAILURE",
})


class FailbackFSM:
    """Asymmetric failover/failback: one failure switches away, recovery needs probes plus dwell.

    ``clock`` returns monotonic seconds. ``rng`` is None for exact exponential backoff (what
    ``JARVIS_TOPOLOGY_FULL_JITTER_ENABLED=false`` gives) or an object with ``uniform(a, b)`` for
    full jitter (the shipped default). All methods are O(1).
    """

    def __init__(self, clock: Callable[[], float], required_probes: int = 3,
                 dwell_time_s: float = 45.0, rng: Optional[object] = None) -> None:
        """Start in PRIMARY_READY with no failures, no mode and no probe progress."""
        raise NotImplementedError

    # -- read-only views -------------------------------------------------------------
    @property
    def state(self) -> str:
        raise NotImplementedError

    @property
    def failure_mode(self) -> Optional[str]:
        """The LATEST mode recorded by record_primary_failure, or None."""
        raise NotImplementedError

    @property
    def consecutive_failures(self) -> int:
        raise NotImplementedError

    @property
    def consecutive_probes(self) -> int:
        raise NotImplementedError

    # -- writers ---------------------------------------------------------------------
    def record_primary_failure(self, mode: str = "TIMEOUT") -> None:
        """A primary call failed with ``mode``.

        No-op in QUEUE_ONLY, and no-op for an innocent mode (no state change, no count).
        Otherwise: state := FALLBACK_ACTIVE, failure_mode := mode (overwrite), failures += 1,
        last failure time := now, probe progress reset (count 0, no first-probe time), and the
        backoff delay for this failure is drawn once and kept (see recovery_eta).
        """
        raise NotImplementedError

    def record_fallback_failure(self, mode: str = "TIMEOUT") -> None:
        """The fallback failed for good. Only FALLBACK_ACTIVE listens: a mode in
        FALLBACK_STAY_MODES leaves it there; any other mode moves to QUEUE_ONLY and resets probe
        progress. The failure count is not touched."""
        raise NotImplementedError

    def record_probe_success(self) -> None:
        """A health probe of the primary succeeded.

        PRIMARY_READY: no-op. QUEUE_ONLY: move to FALLBACK_ACTIVE, reset probe progress, and fall
        through (this same probe counts). FALLBACK_ACTIVE: move to PRIMARY_DEGRADED with one probe
        counted and the dwell clock started now. PRIMARY_DEGRADED: count one more probe. After each
        counted probe, promote to PRIMARY_READY iff probes >= required_probes and
        now - first_probe_at >= dwell_time_s; promotion clears probe progress, the failure count,
        the failure mode and the kept delay.
        """
        raise NotImplementedError

    def record_probe_failure(self) -> None:
        """Only PRIMARY_DEGRADED reacts: back to FALLBACK_ACTIVE with probe progress reset."""
        raise NotImplementedError

    def record_primary_success(self) -> None:
        """A real primary call succeeded: failure count := 0, mode := None, kept delay := 0. The
        state does NOT change."""
        raise NotImplementedError

    # -- readers ---------------------------------------------------------------------
    def recovery_eta(self) -> float:
        """Monotonic time at which the primary is predicted to work again.

        0.0 when there are no failures or no mode. Otherwise last_failure_at + delay, where the
        delay was fixed when the latest failure was recorded: bound = min(max_s, base_s * 2 **
        (failures - 1)) for that failure's mode and count. A bound of 0 gives delay 0, jitter or
        not. Otherwise, with rng None the delay is the bound, and with rng it is ONE draw of
        rng.uniform(0, bound), made at the failure and reused by every read until the next.
        """
        raise NotImplementedError

    def should_attempt_primary(self) -> bool:
        """True in PRIMARY_READY, True when the failure count is 0, else now >= recovery_eta().
        The rule is the same in every non-ready state."""
        raise NotImplementedError

    def recommended_probe_interval(self) -> float:
        """30 s when ready or the count is 0. Otherwise, with d = recovery_eta() - now:
        d > 60 -> 60, d > 30 -> 20, d > 0 -> 10, else 5."""
        raise NotImplementedError
