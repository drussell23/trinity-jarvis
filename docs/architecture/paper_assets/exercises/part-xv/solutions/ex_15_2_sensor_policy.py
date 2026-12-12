"""Exercise 15.2 — the VisionSensor policy layer and cost cascade (§83.1, §88). Reference solution.

Run the tests with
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
    def __init__(self, *, clock: Callable[[], float], today: Callable[[], str],
                 fp_budget: float = DEFAULT_FP_BUDGET, window: int = DEFAULT_FP_WINDOW,
                 chain_max: int = DEFAULT_CHAIN_MAX, penalty_s: float = DEFAULT_PENALTY_S,
                 tier2_cost_usd: float = DEFAULT_TIER2_COST_USD,
                 daily_cap_usd: float = DEFAULT_DAILY_COST_CAP_USD,
                 consecutive_failures: int = 0) -> None:
        self._clock, self._today = clock, today
        self.fp_budget, self.window = float(fp_budget), int(window)
        self.chain_max, self.penalty_s = int(chain_max), float(penalty_s)
        self.tier2_cost_usd, self.daily_cap_usd = float(tier2_cost_usd), float(daily_cap_usd)
        self._outcomes: Deque[Outcome] = deque(maxlen=self.window)
        self.consecutive_failures = int(consecutive_failures)   # persisted across sessions
        self._chain: Set[str] = set()                            # NOT persisted
        self._paused, self._reason = False, ""
        self._until: Optional[float] = None
        self.spend_today_usd, self.vlm_calls = 0.0, 0
        self._date = today()
        self._boost_until: Optional[float] = None

    # ---- FP budget ----
    def fp_rate(self) -> Optional[float]:
        if len(self._outcomes) < self.window:
            return None                    # only a full window has a rate
        fp = sum(1 for o in self._outcomes if o.outcome in FP_OUTCOMES)
        tp = sum(1 for o in self._outcomes if o.outcome in TP_OUTCOMES)
        return None if fp + tp == 0 else fp / (fp + tp)

    def record_outcome(self, op_id: str, outcome: str) -> None:
        if outcome not in VALID_OUTCOMES:
            raise ValueError(f"unknown outcome {outcome!r}")
        if not op_id:
            raise ValueError("record_outcome requires a non-empty op_id")
        self._outcomes.append(Outcome(op_id, outcome, self._clock()))
        if outcome in FP_OUTCOMES:
            self.consecutive_failures += 1
        elif outcome in TP_OUTCOMES:
            self.consecutive_failures = 0
        # uncertain: neither bumps nor resets
        rate = self.fp_rate()
        if rate is not None and rate > self.fp_budget:
            self._pause(PAUSE_REASON_FP_BUDGET, None)
        elif self.consecutive_failures >= CONSECUTIVE_FAILURES_PAUSE_THRESHOLD:
            self._pause(PAUSE_REASON_CONSECUTIVE_FAILURES, self.penalty_s)

    # ---- chain cap ----
    def record_chain_start(self, op_id: str) -> None:
        if not op_id:
            raise ValueError("record_chain_start requires a non-empty op_id")
        if op_id in self._chain:
            return
        self._chain.add(op_id)
        if len(self._chain) >= self.chain_max:
            self._pause(PAUSE_REASON_CHAIN_CAP, None)

    @property
    def chain_budget_remaining(self) -> int:
        return max(0, self.chain_max - len(self._chain))

    # ---- pause ----
    def _pause(self, reason: str, duration_s: Optional[float]) -> None:
        # Unconditional overwrite, exactly like VisionSensor._pause (:1305-1311).
        self._paused, self._reason = True, reason
        self._until = self._clock() + float(duration_s) if duration_s is not None and duration_s > 0 else None

    def is_paused(self) -> bool:
        if not self._paused:
            return False
        if (self._reason in AUTO_EXPIRING_PAUSE_REASONS and self._until is not None
                and self._clock() >= self._until):
            self._paused, self._reason, self._until = False, "", None
            return False
        return True

    @property
    def pause_reason(self) -> str:
        return self._reason

    def resume(self) -> None:
        self._paused, self._reason, self._until = False, "", None
        self._chain.clear()

    # ---- cost cascade ----
    def _rollover(self) -> None:
        today = self._today()
        if self._date != today:
            self._date, self.spend_today_usd, self.vlm_calls = today, 0.0, 0
            if self._paused and self._reason == PAUSE_REASON_COST_CAP:
                self._paused, self._reason, self._until = False, "", None

    def cost_fraction(self) -> float:
        return 0.0 if self.daily_cap_usd <= 0 else self.spend_today_usd / self.daily_cap_usd

    def is_boost_active(self) -> bool:
        return self._boost_until is not None and self._clock() < self._boost_until

    def downshift_active(self) -> bool:
        return False if self.is_boost_active() else self.cost_fraction() >= COST_DOWNSHIFT_THRESHOLD

    def tier2_allowed(self) -> bool:
        self._rollover()                   # the only place the date is looked at
        return not self.downshift_active()

    def record_tier2_spend(self) -> None:
        self.spend_today_usd += self.tier2_cost_usd
        self.vlm_calls += 1
        # Raw flag, not is_paused(): an expired-but-unobserved penalty still counts as paused.
        if (self.cost_fraction() >= COST_PAUSE_THRESHOLD and not self._paused
                and not self.is_boost_active()):
            self._pause(PAUSE_REASON_COST_CAP, None)

    def enable_boost(self, duration_s: float) -> float:
        clamped = max(1.0, min(float(duration_s), BOOST_MAX_DURATION_S))
        self._boost_until = self._clock() + clamped
        if self._paused and self._reason == PAUSE_REASON_COST_CAP:
            self._paused, self._reason, self._until = False, "", None
        return clamped
