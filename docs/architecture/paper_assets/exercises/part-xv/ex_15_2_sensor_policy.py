"""Exercise 15.2 — the VisionSensor policy layer and cost cascade (§83.1, §88).

Reimplement the pause state machine of VisionSensor
(backend/core/ouroboros/governance/intake/sensors/vision_sensor.py:1207-1361) and the Tier 2 cost
cascade (:1424-1528) with an injected clock and an injected UTC date. Disk persistence is left out:
the persisted failure streak is a constructor argument, and spend starts at zero. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xv -k ex_15_2
Use only the standard library.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Callable, Deque, Optional, Set

OUTCOME_REJECTED = "rejected"
OUTCOME_APPLIED_GREEN = "applied_green"
OUTCOME_STALE = "stale"
OUTCOME_UNCERTAIN = "uncertain"
VALID_OUTCOMES = frozenset({OUTCOME_REJECTED, OUTCOME_APPLIED_GREEN, OUTCOME_STALE, OUTCOME_UNCERTAIN})
FP_OUTCOMES = frozenset({OUTCOME_REJECTED, OUTCOME_STALE})
TP_OUTCOMES = frozenset({OUTCOME_APPLIED_GREEN})

PAUSE_REASON_FP_BUDGET = "fp_budget_exhausted"
PAUSE_REASON_CHAIN_CAP = "chain_cap_exhausted"
PAUSE_REASON_CONSECUTIVE_FAILURES = "consecutive_failures"
PAUSE_REASON_COST_CAP = "cost_cap_exhausted"
AUTO_EXPIRING_PAUSE_REASONS = frozenset({PAUSE_REASON_CONSECUTIVE_FAILURES})

DEFAULT_FP_BUDGET = 0.3
DEFAULT_FP_WINDOW = 20
DEFAULT_CHAIN_MAX = 1
DEFAULT_PENALTY_S = 300.0
CONSECUTIVE_FAILURES_PAUSE_THRESHOLD = 3
DEFAULT_TIER2_COST_USD = 0.005
DEFAULT_DAILY_COST_CAP_USD = 1.00
COST_DOWNSHIFT_THRESHOLD = 0.80
COST_PAUSE_THRESHOLD = 0.95
BOOST_MAX_DURATION_S = 300.0


@dataclass(frozen=True)
class Outcome:
    op_id: str
    outcome: str
    ts: float


class SensorPolicy:
    """Pause state (paused flag, reason, optional deadline), a rolling outcome window, a chain set,
    a failure streak, and today's spend, VLM-call count, ledger date and boost deadline.

    ``clock()`` returns wall-clock seconds; ``today()`` returns the UTC date as ``YYYY-MM-DD``.
    The ledger date starts at ``today()``.
    """

    def __init__(self, *, clock: Callable[[], float], today: Callable[[], str],
                 fp_budget: float = DEFAULT_FP_BUDGET, window: int = DEFAULT_FP_WINDOW,
                 chain_max: int = DEFAULT_CHAIN_MAX, penalty_s: float = DEFAULT_PENALTY_S,
                 tier2_cost_usd: float = DEFAULT_TIER2_COST_USD,
                 daily_cap_usd: float = DEFAULT_DAILY_COST_CAP_USD,
                 consecutive_failures: int = 0) -> None:
        """Expose ``consecutive_failures``, ``spend_today_usd`` and ``vlm_calls`` as attributes."""
        raise NotImplementedError

    # ---- FP budget ----
    def fp_rate(self) -> Optional[float]:
        """FP / (FP + TP) over the window, or None while the window holds fewer than ``window``
        entries or holds no FP or TP at all (uncertain outcomes occupy slots but are not counted)."""
        raise NotImplementedError

    def record_outcome(self, op_id: str, outcome: str) -> None:
        """Append to the window (the oldest entry drops when full) and update the streak: FP +1,
        TP resets to 0, uncertain leaves it. Then: if the rate is not None and strictly above the
        budget, pause with ``fp_budget_exhausted`` and no deadline; ELSE if the streak is at least 3,
        pause with ``consecutive_failures`` for ``penalty_s``. ValueError on an unknown outcome or an
        empty op id (checked before anything changes)."""
        raise NotImplementedError

    # ---- chain cap ----
    def record_chain_start(self, op_id: str) -> None:
        """Add the op to the chain set (idempotent per op id). When the set size reaches
        ``chain_max``, pause with ``chain_cap_exhausted`` and no deadline. ValueError on an empty id."""
        raise NotImplementedError

    @property
    def chain_budget_remaining(self) -> int:
        """``max(0, chain_max - len(chain set))``."""
        raise NotImplementedError

    # ---- pause ----
    def _pause(self, reason: str, duration_s: Optional[float]) -> None:
        """Set paused, OVERWRITE the reason (whatever it was), and set the deadline to
        ``clock() + duration_s`` when ``duration_s`` is a positive number, else None."""
        raise NotImplementedError

    def is_paused(self) -> bool:
        """True while paused. A ``consecutive_failures`` pause whose deadline has been reached
        (``clock() >= deadline``) clears itself on this call and returns False. Other pauses never
        expire by time."""
        raise NotImplementedError

    @property
    def pause_reason(self) -> str:
        """The current reason, "" when not paused."""
        raise NotImplementedError

    def resume(self) -> None:
        """``/vision resume``: clear the pause and the chain set (not the streak, not the window)."""
        raise NotImplementedError

    # ---- cost cascade ----
    def cost_fraction(self) -> float:
        """``spend / cap``, or 0.0 when the cap is not positive."""
        raise NotImplementedError

    def is_boost_active(self) -> bool:
        """True while ``clock() < boost deadline``."""
        raise NotImplementedError

    def downshift_active(self) -> bool:
        """False during a boost; otherwise ``cost_fraction() >= 0.80``."""
        raise NotImplementedError

    def tier2_allowed(self) -> bool:
        """The cost part of ``_maybe_run_tier2`` (:1543-1559): first the UTC rollover (if the ledger
        date differs from ``today()``: adopt today, zero spend and calls, and clear a pause whose reason
        is ``cost_cap_exhausted``), then return ``not downshift_active()``. This is the ONLY method
        that looks at the date."""
        raise NotImplementedError

    def record_tier2_spend(self) -> None:
        """Charge one VLM call. Then pause with ``cost_cap_exhausted`` (no deadline) if
        ``cost_fraction() >= 0.95`` and the raw paused flag is False (do not call ``is_paused``)
        and no boost is active."""
        raise NotImplementedError

    def enable_boost(self, duration_s: float) -> float:
        """Clamp to [1, 300] s, set the boost deadline to ``clock() + clamped``, clear a
        ``cost_cap_exhausted`` pause, and return the clamped duration."""
        raise NotImplementedError
