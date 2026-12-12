"""Reference solution for Exercise 4.2 (the budget plan and the round skeleton, §19.5)."""
from dataclasses import dataclass
from typing import Callable, Optional, Sequence, Tuple, Union

# Defaults with no JARVIS_* variable set (tool_executor.py:5580-5599, :5253, :5325,
# :5508; tool_masking.py:56; exploration_floor.py:42-81).
DEFAULT_MIN_PER_ROUND_S = 2.0          # JARVIS_TOOL_LOOP_MIN_PER_ROUND_S (the build adds 1.0)
DEFAULT_FINAL_WRITE_RESERVE_S = 10.0   # JARVIS_TOOL_LOOP_FINAL_WRITE_RESERVE_S
DEFAULT_MIN_TTFT_FLOOR_S = 45.0        # JARVIS_TOOL_LOOP_MIN_TTFT_FLOOR_S
CONVERGENCE_EXPLORE_CALLS = 14         # context axis of the final-write trigger
ENFORCEMENT_ROUNDS = 2                 # Slice 233 read-only denials after the nudge
MASK_REJECT_CAP = 2                    # premature final answers rejected in-loop
EXPLORATION_FLOOR = 2                  # read-only calls needed before a final answer
HEAVY_LINES = 800                      # JARVIS_TOOL_LOOP_CONVERGENCE_HEAVY_LINES (:5369)
RESERVE_MAX_FRACTION = 0.5             # JARVIS_TOOL_LOOP_FINAL_WRITE_RESERVE_MAX_FRACTION (:5433)
READONLY_EXPLORATION_TOOLS = frozenset({
    "read_file", "search_code", "get_callers", "glob_files", "list_dir",
    "list_symbols", "git_log", "git_diff", "git_blame",
})

# The exits of run(). RETURN_* return (raw, records); the others raise RuntimeError.
RETURN_FINAL = "return:final"                  # a non-tool reply was accepted
RETURN_EJECT = "return:loop_breaker_eject"     # second loop-breaker trip
RETURN_FINALIZE = "return:finalize_after_nudge"
MAX_ROUNDS = "raise:tool_loop_max_rounds_exceeded"
DEADLINE = "raise:tool_loop_deadline_exceeded"
STARVED = "raise:tool_loop_round_budget_starved"
TTFT_FLOOR = "raise:tool_loop_starved_below_min_ttft_floor"


def scale_final_write_reserve(base_reserve: float, total_budget_s: float,
                              target_line_count: Optional[int]) -> float:
    """Slice 237 (``tool_executor.py:5451``): a heavy op holds back more time for its
    final write. If ``total_budget_s <= 0`` or ``base_reserve < 0``, return the base.
    If ``target_line_count`` is not an int or is at most HEAVY_LINES, return the base.
    Otherwise return ``max(base, min(base * lines / HEAVY_LINES,
    RESERVE_MAX_FRACTION * total))``.
    """
    try:
        base, tot = float(base_reserve), float(total_budget_s)
        if tot <= 0.0 or base < 0.0:
            return base
        if not isinstance(target_line_count, int) or target_line_count <= HEAVY_LINES:
            return base                        # light or unknown op: unchanged
        scaled = base * (target_line_count / float(HEAVY_LINES))
        return max(base, min(scaled, tot * RESERVE_MAX_FRACTION))
    except (TypeError, ValueError):
        return 0.0


@dataclass(frozen=True)
class BudgetPlan:
    total_budget_s: float
    final_write_reserve_s: float
    min_per_round_s: float
    max_per_round_s: float
    hard_max_rounds: int
    min_ttft_floor_s: float = 0.0

    @classmethod
    def build(cls, total_budget_s: float, hard_max_rounds: int, max_per_round_s: float,
              final_write_reserve_s: Optional[float] = None,
              min_per_round_s: Optional[float] = None,
              min_ttft_floor_s: Optional[float] = None) -> "BudgetPlan":
        safe_total = max(float(total_budget_s), 1.0)
        if final_write_reserve_s is None:
            final_write_reserve_s = min(DEFAULT_FINAL_WRITE_RESERVE_S, safe_total * 0.25)
        if min_per_round_s is None:
            min_per_round_s = max(1.0, min(DEFAULT_MIN_PER_ROUND_S + 1.0, safe_total / 20.0))
        if min_ttft_floor_s is None:
            min_ttft_floor_s = DEFAULT_MIN_TTFT_FLOOR_S
        safe_reserve = max(0.0, min(float(final_write_reserve_s), safe_total - 1.0))
        safe_min = max(0.5, float(min_per_round_s))
        return cls(
            total_budget_s=safe_total,
            final_write_reserve_s=safe_reserve,
            min_per_round_s=safe_min,
            max_per_round_s=max(safe_min, float(max_per_round_s)),
            hard_max_rounds=max(1, int(hard_max_rounds)),
            min_ttft_floor_s=max(0.0, float(min_ttft_floor_s)),
        )

    @property
    def usable_budget_s(self) -> float:
        return max(0.0, self.total_budget_s - self.final_write_reserve_s)

    @property
    def effective_max_rounds(self) -> int:
        if self.min_per_round_s <= 0:
            return self.hard_max_rounds
        by_time = int(self.usable_budget_s / self.min_per_round_s)
        return max(1, min(self.hard_max_rounds, by_time))

    def per_round_timeout(self, remaining_s: float, remaining_rounds: int) -> float:
        usable = max(0.0, float(remaining_s) - self.final_write_reserve_s)
        fair_share = usable / max(1, int(remaining_rounds))
        return max(self.min_per_round_s, min(self.max_per_round_s, fair_share))

    def should_stop_for_final_write(self, remaining_s: float) -> bool:
        return float(remaining_s) <= self.final_write_reserve_s

    def is_next_round_viable(self, remaining_s: float, remaining_rounds: int) -> bool:
        if remaining_s < self.min_per_round_s:
            return False
        if self.min_ttft_floor_s > 0.0:
            # The effective floor is the smaller of the TTFT floor and the ceiling.
            if remaining_s < min(self.min_ttft_floor_s, self.max_per_round_s):
                return False
        return True


@dataclass(frozen=True)
class Reply:
    kind: str
    names: Tuple[str, ...] = ()
    repeat: bool = False
    model_s: float = 0.0
    tool_s: float = 0.0


@dataclass(frozen=True)
class RunOutcome:
    exit: str
    model_calls: int
    records: int
    tool_rounds: int
    nudged: bool
    trigger: Optional[str]


def run_skeleton(plan: BudgetPlan,
                 script: Union[Sequence[Reply], Callable[[int], Reply]]) -> RunOutcome:
    reply_for = script if callable(script) else (lambda i: script[i])
    deadline = plan.total_budget_s
    E = plan.effective_max_rounds       # computed once: the plan is frozen
    now = 0.0
    rnd = -1
    calls = records = tool_rounds = 0
    explore = 0                         # cumulative read-only calls executed
    rejections = enforcements = 0
    breaker_nudged = nudged = False
    trigger: Optional[str] = None

    def out(exit_: str) -> RunOutcome:
        return RunOutcome(exit_, calls, records, tool_rounds, nudged, trigger)

    while True:
        rnd += 1
        # 1. The cap raises unless a nudge was issued; after a nudge every later
        #    round passes as a "grace" round (nothing clears the flag).
        if rnd >= E and not nudged:
            return out(MAX_ROUNDS)
        # 2. Pre-round gates, from round 1.
        if rnd > 0:
            left = deadline - now
            if left <= 0:
                return out(DEADLINE)
            if left < plan.min_per_round_s:
                return out(STARVED)
            if not plan.is_next_round_viable(left, max(1, E - rnd)):
                return out(TTFT_FLOOR)
        # 3. The model call.
        reply = reply_for(calls)
        calls += 1
        now += reply.model_s
        # 4. A final answer, perhaps premature.
        if reply.kind == "final":
            if (explore < EXPLORATION_FLOOR and rejections < MASK_REJECT_CAP
                    and deadline - now > plan.final_write_reserve_s):
                rejections += 1
                continue
            return out(RETURN_FINAL)
        # 5. The loop breaker: one nudge, then eject.
        if reply.repeat:
            if not breaker_nudged:
                breaker_nudged = True
                continue
            return out(RETURN_EJECT)
        # 6. After the nudge nothing runs: refuse pure navigation (bounded), else finalize.
        if nudged:
            if (set(reply.names) <= READONLY_EXPLORATION_TOOLS
                    and enforcements < ENFORCEMENT_ROUNDS
                    and deadline - now > plan.final_write_reserve_s):
                enforcements += 1
                continue
            return out(RETURN_FINALIZE)
        # 7. The deadline, after the model call.
        remaining = deadline - now
        if remaining <= 0:
            return out(DEADLINE)
        # 8. The three-axis final-write trigger; the calls of this round are dropped.
        kind = ("time_reserve" if plan.should_stop_for_final_write(remaining)
                else "round_cap" if E - rnd <= 1
                else "context_horizon" if explore >= CONVERGENCE_EXPLORE_CALLS
                else None)
        if kind is not None:
            nudged, trigger = True, kind
            continue
        # 9. Execute the round.
        now += reply.tool_s
        tool_rounds += 1
        records += len(reply.names)
        explore += sum(1 for n in reply.names if n in READONLY_EXPLORATION_TOOLS)
