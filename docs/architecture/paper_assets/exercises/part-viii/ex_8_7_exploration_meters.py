"""Exercise 8.7 — four meters that all mean "exploration" (Refinements 12 and 19; §52.5, §52.12, §52.13).

Fill in the functions and ``ToolLoopMeter``. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-viii -k ex_8_7
Use only the standard library.

The real code, at jarvis ``9d0399add4`` (``G/`` = ``backend/core/ouroboros/governance/``):
  * Refinement 19's round counter: ``G/tool_executor.py:5964-5970`` (cap, three-tool set) and
    ``:7423-7450`` (counting and the notice);
  * the Slice 85 cumulative axis: ``:5253-5256`` (nine read-only tools), ``:5325-5351``
    (threshold and trigger), ``:6545-6551`` (seeded by the op-context-cache reads, which are also
    appended to the tool records, ``:6498-6524``), ``:6949-6991`` (checked before a round's tools
    run; the round is dropped);
  * Slice 237's scaling: ``scale_convergence_threshold`` ``:5400-5430``;
  * in-loop tool masking of a premature answer: ``:6799-6832`` with ``_epistemic_exploration_floor``
    (``:5271-5291``, which calls ``exploration_floor.iron_gate_exploration_floor()`` with no
    complexity) and ``tool_masking.py:47-65``;
  * the Iron Gate: ``G/phase_runners/generate_runner.py:1356-1421`` (six tools, floor, cumulative
    credit across attempts, preloaded-file credit);
  * VALIDATE's soft check: ``G/phase_runners/validate_runner.py:682-699``.

Left out of ``ToolLoopMeter``: the model call itself, the time and round-cap axes of the final-write
trigger and the premature-answer time-reserve condition (Exercise 4.2 has them), the loop breaker,
the Slice 233 enforcement after the nudge, and what the gate does with a failure (GENERATE_RETRY).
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
MAX_EXPLORATION_ROUNDS = 5          # JARVIS_MAX_EXPLORATION_ROUNDS
CONVERGENCE_CALLS = 14              # JARVIS_TOOL_LOOP_CONVERGENCE_EXPLORE_CALLS
HEAVY_LINES = 800                   # JARVIS_TOOL_LOOP_CONVERGENCE_HEAVY_LINES
MIN_CALLS = 4                       # JARVIS_TOOL_LOOP_CONVERGENCE_MIN_CALLS
MASK_REJECT_CAP = 2                 # JARVIS_TOOL_MASK_REJECT_CAP


def exploration_notice(cap: int) -> str:
    """The Refinement 19 text appended to the next prompt (``tool_executor.py:7441-7445``)."""
    return ("\n\n[SYSTEM] You have reached the exploration budget "
            f"({cap} exploration-only rounds). "
            "You have enough context. Produce your final code change now.\n")


def convergence_threshold(raw: Optional[str]) -> int:
    """``_convergence_explore_call_threshold``: unset or blank -> 14; an int >= 0 is used as is (0 turns
    the axis off); a negative int or a non-int -> 14."""
    raise NotImplementedError


def scale_convergence_threshold(base: int, target_line_count: Optional[int],
                                heavy_lines: int = HEAVY_LINES, min_calls: int = MIN_CALLS) -> int:
    """Slice 237. ``base <= 0`` is returned as is. A non-int or ``target_line_count <= heavy_lines``
    returns ``base``. Otherwise ``max(floor, min(base, int(base / (lines / heavy_lines))))`` with
    ``floor = min_calls if min_calls > 0 else 1``. (``heavy_lines <= 0`` returns ``base``.)"""
    raise NotImplementedError


def iron_gate_floor(complexity: str, env_min: Optional[str] = None, fixture: bool = False) -> int:
    """The Iron Gate's floor: ``int(env_min)`` if set, else 1 for ``"simple"`` and 2 otherwise; a
    wiring-validation fixture forces 0."""
    raise NotImplementedError


def iron_gate(attempts: Sequence[Tuple[Sequence[str], int]], complexity: str,
              env_min: Optional[str] = None, gate_env: str = "true", fixture: bool = False) -> List[bool]:
    """Pass or fail for each GENERATE attempt. ``attempts[i]`` is ``(tool record names, preloaded file
    count)``. The gate is enabled iff ``gate_env.lower() == "true"``, the complexity is not
    ``"trivial"`` and the floor is > 0; a disabled gate passes every attempt. Otherwise the credit is
    cumulative across attempts: each attempt adds its IRON_GATE_TOOLS records plus its preloaded
    count, and the attempt passes iff the running credit >= the floor."""
    raise NotImplementedError


def validate_check(records: Sequence[str], env_min: str = "2") -> Tuple[bool, int]:
    """VALIDATE's soft check: ``(exploration_first_ok, count)``. With no records at all the check is
    skipped and reports ``(True, 0)``. Otherwise count VALIDATE_TOOLS records; ok iff count >= int(env_min)."""
    raise NotImplementedError


class ToolLoopMeter:
    """The exploration bookkeeping of one ``ToolLoopCoordinator.run``.

    ``seed`` is the list of tool names the loop opens with from the op-context cache: they become
    records and, if read-only, seed the cumulative count. ``floor`` is the in-loop masking floor
    (``_epistemic_exploration_floor()``: env or 2, no complexity scaling).
    """

    def __init__(self, threshold: int = CONVERGENCE_CALLS, cap: int = MAX_EXPLORATION_ROUNDS,
                 seed: Sequence[str] = (), floor: int = 2, masking: bool = True,
                 reject_cap: int = MASK_REJECT_CAP) -> None:
        self.records: List[str] = []
        self.notices = 0               # Refinement 19 notices appended so far
        raise NotImplementedError

    def reply(self, tools: Sequence[str]) -> str:
        """One model reply; return what the loop does with it.

        * ``tools`` empty (a final answer): ``"premature_rejected"`` if masking is on, the cumulative
          count is below ``floor`` and fewer than ``reject_cap`` rejections were made (count one);
          otherwise ``"final"``.
        * Tools after the final-round nudge was issued: ``"after_final_round"`` (Exercise 4.2).
        * Tools, and the axis is on (threshold > 0) and the cumulative count >= threshold:
          ``"final_round"``; the nudge is issued once and this round's tools are NOT executed.
        * Otherwise the tools run: append them to ``records``; add the read-only ones to the
          cumulative count; if every tool is in R19_TOOLS, count an exploration-only round, and
          from the ``cap``-th such round on (not necessarily consecutive) append a notice and return
          ``"executed+notice"``; else ``"executed"``.
        """
        raise NotImplementedError

    @property
    def cumulative(self) -> int:
        raise NotImplementedError

    @property
    def explore_only_rounds(self) -> int:
        raise NotImplementedError
