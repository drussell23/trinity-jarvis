"""Exercise 8.7 — reference solution. Four meters that all mean "exploration" (§52.5, §52.12, §52.13).

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-viii -k ex_8_7
"""
from __future__ import annotations

from typing import List, Optional, Sequence, Tuple

R19_TOOLS = frozenset({"read_file", "search_code", "get_callers"})
READONLY_TOOLS = frozenset({
    "read_file", "search_code", "get_callers", "glob_files", "list_dir",
    "list_symbols", "git_log", "git_diff", "git_blame",
})
IRON_GATE_TOOLS = frozenset({
    "read_file", "search_code", "get_callers", "list_symbols", "glob_files", "list_dir",
})
# VALIDATE once counted its own three tools; it now counts the Iron Gate's evidence tools
# (route_gate_contract.required_evidence_tools), so the two cannot drift.
VALIDATE_TOOLS = IRON_GATE_TOOLS
MAX_EXPLORATION_ROUNDS = 5
CONVERGENCE_CALLS = 14
HEAVY_LINES = 800
MIN_CALLS = 4
MASK_REJECT_CAP = 2


def exploration_notice(cap: int) -> str:
    return ("\n\n[SYSTEM] You have reached the exploration budget "
            f"({cap} exploration-only rounds). "
            "You have enough context. Produce your final code change now.\n")


def convergence_threshold(raw: Optional[str]) -> int:
    raw = (raw or "").strip()
    if not raw:
        return CONVERGENCE_CALLS
    try:
        v = int(raw)
    except ValueError:
        return CONVERGENCE_CALLS
    return v if v >= 0 else CONVERGENCE_CALLS


def scale_convergence_threshold(base: int, target_line_count: Optional[int],
                                heavy_lines: int = HEAVY_LINES, min_calls: int = MIN_CALLS) -> int:
    if base <= 0:
        return base                     # the operator turned the axis off: respect it
    if heavy_lines <= 0:
        return base
    if not isinstance(target_line_count, int) or target_line_count <= heavy_lines:
        return base                     # light or unknown: unchanged
    scaled = int(base / (target_line_count / float(heavy_lines)))
    floor = min_calls if min_calls > 0 else 1
    return max(floor, min(base, scaled))


def iron_gate_floor(complexity: str, env_min: Optional[str] = None, fixture: bool = False) -> int:
    if fixture:
        return 0
    if env_min is not None:
        return int(env_min)
    return 1 if complexity == "simple" else 2


def iron_gate(attempts: Sequence[Tuple[Sequence[str], int]], complexity: str,
              env_min: Optional[str] = None, gate_env: str = "true", fixture: bool = False) -> List[bool]:
    floor = iron_gate_floor(complexity, env_min, fixture)
    enabled = gate_env.lower() == "true" and complexity != "trivial" and floor > 0
    if not enabled:
        return [True] * len(attempts)
    credit, out = 0, []
    for records, preloaded in attempts:
        # Cumulative: an attempt that already met the floor lets a no-tool retry pass.
        credit += sum(1 for r in records if r in IRON_GATE_TOOLS) + preloaded
        out.append(credit >= floor)
    return out


def validate_check(records: Sequence[str], env_min: str = "2") -> Tuple[bool, int]:
    if not records:
        return True, 0                  # nothing to inspect: the check is vacuously "ok"
    n = sum(1 for r in records if r in VALIDATE_TOOLS)
    return n >= int(env_min), n


class ToolLoopMeter:
    def __init__(self, threshold: int = CONVERGENCE_CALLS, cap: int = MAX_EXPLORATION_ROUNDS,
                 seed: Sequence[str] = (), floor: int = 2, masking: bool = True,
                 reject_cap: int = MASK_REJECT_CAP) -> None:
        self.records: List[str] = list(seed)          # cache reads are records too
        self.notices = 0
        self._threshold = threshold
        self._cap = cap
        self._floor = floor
        self._masking = masking
        self._reject_cap = reject_cap
        self._rejections = 0
        self._final_issued = False
        self._cumulative = sum(1 for t in seed if t in READONLY_TOOLS)
        self._explore_only = 0

    def reply(self, tools: Sequence[str]) -> str:
        if not tools:
            if self._masking and self._cumulative < self._floor and self._rejections < self._reject_cap:
                self._rejections += 1
                return "premature_rejected"
            return "final"
        if self._final_issued:
            return "after_final_round"
        # The cumulative axis is read BEFORE this round's tools run, from earlier rounds' counts.
        if self._threshold > 0 and self._cumulative >= self._threshold:
            self._final_issued = True
            return "final_round"
        self.records.extend(tools)
        self._cumulative += sum(1 for t in tools if t in READONLY_TOOLS)
        names = set(tools)
        if names <= R19_TOOLS:                       # a subset test: one other tool spoils the round
            self._explore_only += 1                   # never reset: a total, not a run length
            if self._explore_only >= self._cap:
                self.notices += 1
                return "executed+notice"
        return "executed"

    @property
    def cumulative(self) -> int:
        return self._cumulative

    @property
    def explore_only_rounds(self) -> int:
        return self._explore_only
