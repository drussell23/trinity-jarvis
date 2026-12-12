"""Exercise 4.2 — the budget plan and the round skeleton of the tool loop (§19.5).

``ToolLoopCoordinator.run`` (``tool_executor.py:6337``) plans its time once, from
the generation deadline (``BudgetPlan``, ``:5622``), and then goes round after
round until the model answers, a bound is hit, or the loop gives up on a model
that will not stop. Implement the plan, then a faithful simulation of the
loop's control skeleton: every gate, nudge, rejection and exit, with tools and
model calls reduced to durations.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-iv -k ex_4_2
Use only the standard library.
"""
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
    raise NotImplementedError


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
        """``BudgetPlan.build`` (``tool_executor.py:5678``). With T = max(total, 1):

        * reserve default ``min(10, 0.25 T)``; min-per-round default
          ``max(1, min(2 + 1, T / 20))``; TTFT floor default 45;
        * then clamp: reserve into ``[0, T - 1]``, min-per-round to at least 0.5,
          max-per-round to at least min-per-round, floor to at least 0, and the
          hard round cap to at least 1.
        """
        raise NotImplementedError

    @property
    def usable_budget_s(self) -> float:
        """``max(0, total - reserve)``."""
        raise NotImplementedError

    @property
    def effective_max_rounds(self) -> int:
        """``max(1, min(hard_max_rounds, int(usable / min_per_round)))``; the hard cap
        itself when min-per-round is not positive."""
        raise NotImplementedError

    def per_round_timeout(self, remaining_s: float, remaining_rounds: int) -> float:
        """``clamp(max(0, remaining - reserve) / max(1, remaining_rounds), min, max)``."""
        raise NotImplementedError

    def should_stop_for_final_write(self, remaining_s: float) -> bool:
        """True iff ``remaining <= reserve`` (the time axis)."""
        raise NotImplementedError

    def is_next_round_viable(self, remaining_s: float, remaining_rounds: int) -> bool:
        """With the adaptive turn gate on (the default): False iff
        ``remaining < min_per_round``, or the floor is positive and
        ``remaining < min(min_ttft_floor, max_per_round)``. ``remaining_rounds`` is
        accepted for the signature but not used on this path."""
        raise NotImplementedError


@dataclass(frozen=True)
class Reply:
    """One model reply. ``kind`` is ``"final"`` (parse_fn returns None) or ``"tools"``.

    ``names`` are the tool names of a ``"tools"`` reply (non-empty). ``repeat`` is the
    loop breaker's verdict on this round (Exercise 4.4 builds the breaker). ``model_s``
    is the time the model call takes; ``tool_s`` the time the round's tools take if
    the loop runs them."""
    kind: str
    names: Tuple[str, ...] = ()
    repeat: bool = False
    model_s: float = 0.0
    tool_s: float = 0.0


@dataclass(frozen=True)
class RunOutcome:
    exit: str              # one of the RETURN_* / raise constants above
    model_calls: int       # how many times generate_fn was awaited
    records: int           # ToolExecutionRecords written (one per executed call)
    tool_rounds: int       # rounds whose calls were executed
    nudged: bool           # was the FINAL ROUND nudge appended?
    trigger: Optional[str] # "time_reserve", "round_cap" or "context_horizon"; None if no nudge


def run_skeleton(plan: BudgetPlan,
                 script: Union[Sequence[Reply], Callable[[int], Reply]]) -> RunOutcome:
    """Simulate ``ToolLoopCoordinator.run`` on ``plan`` (``tool_executor.py:6582-7000``).

    The clock starts at 0 and the deadline is ``plan.total_budget_s``. ``script[i]`` (or
    ``script(i)``) is the reply to the i-th model call. With E the plan's effective
    round cap, and ``remaining = deadline - now``, each pass of the loop does, in order:

    1. ``round += 1`` (starting from -1). If ``round >= E`` and no nudge yet: MAX_ROUNDS.
    2. From round 1: remaining <= 0 -> DEADLINE; remaining < min-per-round -> STARVED;
       not ``is_next_round_viable(remaining, max(1, E - round))`` -> TTFT_FLOOR.
    3. Call the model (advance the clock by ``model_s``).
    4. A final reply: if fewer than EXPLORATION_FLOOR read-only calls have run, fewer
       than MASK_REJECT_CAP premature answers were rejected, and remaining > reserve,
       reject it and go round again; otherwise RETURN_FINAL.
    5. ``repeat``: the first time, append the repetition notice and go round again; the
       second time, RETURN_EJECT.
    6. After the nudge: a round whose names are all read-only, while fewer than
       ENFORCEMENT_ROUNDS were refused and remaining > reserve, is refused (go round
       again); any other round -> RETURN_FINALIZE. Nothing runs.
    7. remaining <= 0 -> DEADLINE.
    8. Final-write trigger, checked as time, then rounds (``E - round <= 1``), then
       context (read-only calls so far >= CONVERGENCE_EXPLORE_CALLS): append the
       nudge, record the first trigger that holds, and go round again WITHOUT
       running this round's calls.
    9. Run the calls (advance the clock by ``tool_s``): one record per name, and the
       read-only ones add to the cumulative count.
    Every check reads the clock afresh. O(number of model calls).
    """
    raise NotImplementedError
