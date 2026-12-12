"""Exercise 5.2 — one HealthCortex poll round: adapter, verdict, trend ring and debounced heartbeat (§29.3).

Reimplement, without asyncio, the decision part of ``HealthCortex._poll_once``: map each
subsystem's raw answer to a status and score, keep the per-subsystem unknown streaks, compute the
verdict and the score, append to a bounded trend, and decide whether a transition heartbeat is sent.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-v -k ex_5_2
Use only the standard library.
"""
from __future__ import annotations

from typing import Any, Dict, List, NamedTuple, Optional, Sequence, Tuple

# health_cortex.py:53-57 and types.py:173
UNKNOWN_STREAK_THRESHOLD = 3       # consecutive unknown rounds -> DEGRADED
TRANSITION_DEBOUNCE_S = 60.0       # minimum gap between two heartbeats
TREND_MAX_ENTRIES = 720            # HealthTrend ring size

# _adapt_health's state table (health_cortex.py:306-322); matched case-insensitively.
STATE_TABLE: Dict[str, Tuple[str, float]] = {
    "active": ("healthy", 1.0),
    "degraded": ("degraded", 0.5), "degrading": ("degraded", 0.5),
    "idle": ("healthy", 0.9), "paused": ("healthy", 0.9),
    "failed": ("unknown", 0.0), "error": ("unknown", 0.0), "offline": ("unknown", 0.0),
}


def adapt(raw: Any) -> Tuple[str, float]:
    """``_adapt_health`` without the record: return (status, score).

    * An exception instance, or anything that is not a dict -> ("unknown", 0.0).
    * A dict: if ``raw.get("state")`` is a str whose lower-case form is in STATE_TABLE, use the
      table. Otherwise (missing state, a non-str state, or an unrecognised string) fall back to
      ``raw.get("running")``: exactly True -> ("healthy", 1.0); exactly False -> ("unknown", 0.0);
      anything else (absent, None, 1, "yes", ...) -> ("degraded", 0.5).
    """
    raise NotImplementedError


def verdict(healths: Sequence[Tuple[str, str, float]], streaks: Dict[str, int]) -> str:
    """``_compute_verdict``; ``healths`` holds (name, status, score) for this round only.

    First match wins: no healths -> "HEALTHY"; two or more scores exactly 0.0 -> "CRITICAL";
    any value in ``streaks`` >= UNKNOWN_STREAK_THRESHOLD -> "DEGRADED"; any status "degraded" or
    "unknown" -> "DEGRADED"; otherwise "HEALTHY".
    """
    raise NotImplementedError


class RoundResult(NamedTuple):
    verdict: str
    score: float
    heartbeat: Optional[str]   # the heartbeat phase string sent this round, or None


class Cortex:
    """The mutable state of one HealthCortex: streaks, ring, previous verdict, debounce clock."""

    def __init__(self, names: Sequence[str], emit: bool = True, max_entries: int = TREND_MAX_ENTRIES) -> None:
        """``names`` are the registered subsystems, fixed for the cortex's life (every streak starts
        at 0). ``emit=False`` models ``comm=None``: no heartbeat is ever sent. The debounce clock
        starts at ``-TRANSITION_DEBOUNCE_S - 1`` so the first real transition is never debounced."""
        raise NotImplementedError

    def poll(self, raws: Dict[str, Any], now: float) -> RoundResult:
        """One round at monotonic time ``now`` (non-decreasing across calls).

        For each registered name in registration order, adapt ``raws.get(name)`` (a name missing
        from ``raws`` counts as a call that returned None); add 1 to its streak if the status is
        "unknown", else reset it to 0. Compute the verdict, and the score as the plain mean of
        this round's scores (1.0 when no subsystem is registered). Append (verdict, score) to the
        trend, dropping the oldest entry beyond ``max_entries`` in O(1).

        Heartbeat (``_maybe_emit_transition``): none if emission is off, if this is the first
        round, or if the verdict equals the previous round's; none if ``now`` minus the time of the
        last *sent* heartbeat is below TRANSITION_DEBOUNCE_S (the transition is dropped, not
        delayed); otherwise send ``f"verdict_transition:{previous}->{current}"`` and record ``now``
        as the last-sent time. In every case the previous verdict becomes this round's verdict.
        """
        raise NotImplementedError

    def trend(self) -> List[Tuple[str, float]]:
        """The ring, oldest first."""
        raise NotImplementedError

    def streak(self, name: str) -> int:
        raise NotImplementedError
