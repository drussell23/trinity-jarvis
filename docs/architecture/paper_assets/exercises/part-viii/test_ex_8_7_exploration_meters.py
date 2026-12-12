"""Tests for Exercise 8.7. Run: pytest docs/architecture/paper_assets/exercises/part-viii -k ex_8_7"""
from __future__ import annotations

import inspect
import random
import re

import pytest

from _exlib import load

m = load("ex_8_7_exploration_meters")


def test_round_counter_is_a_subset_test_and_a_total():
    t = m.ToolLoopMeter(threshold=0)                       # cumulative axis off
    got = [t.reply(r) for r in (["read_file"], ["read_file", "search_code"], ["glob_files", "read_file"],
                                ["get_callers"], ["edit_file"], ["read_file"], ["search_code"],
                                ["read_file"])]
    assert got == ["executed"] * 6 + ["executed+notice"] * 2   # 5th and 6th exploration-only rounds
    assert t.explore_only_rounds == 6 and t.notices == 2
    assert m.exploration_notice(5).endswith("Produce your final code change now.\n")


def test_cumulative_axis_drops_the_round_after_it_is_reached():
    t = m.ToolLoopMeter()
    seven = ["read_file"] * 7
    assert [t.reply(seven), t.reply(seven)] == ["executed", "executed"]
    assert t.cumulative == 14
    assert t.reply(seven) == "final_round"                 # 14 >= 14: nudge, tools not run
    assert len(t.records) == 14
    assert t.reply(["read_file"]) == "after_final_round"
    assert t.reply([]) == "final"


def test_mixed_tools_evade_the_round_counter_but_not_the_cumulative_axis():
    t = m.ToolLoopMeter()
    replies = [t.reply(["search_code", "git_log"]) for _ in range(7)]
    assert replies == ["executed"] * 7 and t.explore_only_rounds == 0 and t.cumulative == 14
    assert t.reply(["list_dir", "git_blame"]) == "final_round"


def test_seed_counts_and_becomes_records():
    t = m.ToolLoopMeter(threshold=4, seed=["read_file", "read_file", "git_log", "edit_file"])
    assert t.cumulative == 3 and t.records[:4] == ["read_file", "read_file", "git_log", "edit_file"]
    assert t.reply(["read_file"]) == "executed"
    assert t.reply(["read_file"]) == "final_round"


def test_premature_answers_are_masked_twice_then_accepted():
    t = m.ToolLoopMeter()
    assert [t.reply([]), t.reply([]), t.reply([])] == ["premature_rejected", "premature_rejected", "final"]
    t2 = m.ToolLoopMeter(masking=False)
    assert t2.reply([]) == "final"
    t3 = m.ToolLoopMeter()
    t3.reply(["read_file", "git_diff"])
    assert t3.reply([]) == "final"                          # 2 >= floor 2


def test_the_meters_disagree_git_history_passes_the_loop_and_fails_the_gate():
    t = m.ToolLoopMeter()
    assert t.reply(["git_log", "git_diff"]) == "executed"
    assert t.reply([]) == "final"                           # in-loop masking is satisfied
    assert m.iron_gate([(t.records, 0)], "moderate") == [False]   # the Iron Gate counts none of them
    assert m.validate_check(t.records) == (False, 0)
    assert m.validate_check([]) == (True, 0)                # no records at all: vacuously ok
    assert m.validate_check(["list_symbols", "glob_files"]) == (True, 2)   # VALIDATE counts what the gate credits
    assert m.iron_gate([(["list_symbols", "glob_files"], 0)], "moderate") == [True]


@pytest.mark.parametrize("args, want", [
    ((14, None), 14), ((14, 800), 14), ((14, 801), 13), ((14, 1600), 7), ((14, 2000), 5),
    ((14, 10_000), 4), ((0, 5000), 0), ((-3, 5000), -3), ((14, 2000.0), 14), ((3, 5000), 4),   # floor above base: scaling RAISES it
    ((14, 5000, 800, 0), 2), ((14, 5000, 0), 14), ((14, 1_000_000, 800, 0), 1),
])
def test_scale(args, want):
    assert m.scale_convergence_threshold(*args) == want


@pytest.mark.parametrize("raw, want", [(None, 14), ("", 14), (" 9 ", 9), ("0", 0), ("-1", 14), ("x", 14)])
def test_threshold_parse(raw, want):
    assert m.convergence_threshold(raw) == want


def test_iron_gate_floor_and_cumulative_credit():
    assert m.iron_gate_floor("simple") == 1 and m.iron_gate_floor("complex") == 2
    assert m.iron_gate_floor("simple", env_min="3") == 3 and m.iron_gate_floor("complex", fixture=True) == 0
    assert m.iron_gate([(["read_file"], 0), ([], 1)], "moderate") == [False, True]
    assert m.iron_gate([(["read_file"], 0)], "simple") == [True]
    assert m.iron_gate([([], 0)], "trivial") == [True]
    assert m.iron_gate([([], 0)], "complex", env_min="0") == [True]
    assert m.iron_gate([([], 0)], "complex", gate_env="false") == [True]
    assert m.iron_gate([([], 0)], "complex", gate_env="TRUE") == [False]
    assert m.iron_gate([([], 0), ([], 0)], "complex", fixture=True) == [True, True]


def test_random_replies_against_invariants():
    rng = random.Random(19)
    pool = sorted(m.READONLY_TOOLS | {"edit_file", "bash", "run_tests"})
    for _ in range(300):
        th = rng.choice([0, 4, 9, 14])
        cap = rng.choice([1, 3, 5])
        t = m.ToolLoopMeter(threshold=th, cap=cap)
        cum, eo, issued, notices = 0, 0, False, 0
        for _ in range(rng.randint(1, 12)):
            tools = [rng.choice(pool) for _ in range(rng.randint(1, 4))]
            got = t.reply(tools)
            if issued:
                assert got == "after_final_round"
                continue
            if th > 0 and cum >= th:
                assert got == "final_round"
                issued = True
                continue
            cum += sum(x in m.READONLY_TOOLS for x in tools)
            if set(tools) <= m.R19_TOOLS:
                eo += 1
            want = "executed+notice" if set(tools) <= m.R19_TOOLS and eo >= cap else "executed"
            notices += want == "executed+notice"
            assert got == want
        assert (t.cumulative, t.explore_only_rounds, t.notices) == (cum, eo, notices)
        assert t.notices == max(0, t.explore_only_rounds - cap + 1)


# ---------------------------------------------------------------------------- oracle

def _frozenset_after(src: str, anchor: str) -> frozenset:
    i = src.index(anchor)
    j = src.index("frozenset({", i)
    body = src[j + len("frozenset({"): src.index("})", j)]
    return frozenset(re.findall(r'"([a-z_]+)"', body))


@pytest.mark.oracle
def test_constants_and_functions_agree_with_the_real_code(monkeypatch):
    te = pytest.importorskip("backend.core.ouroboros.governance.tool_executor")
    ef = pytest.importorskip("backend.core.ouroboros.governance.exploration_floor")
    tm = pytest.importorskip("backend.core.ouroboros.governance.tool_masking")
    gr = pytest.importorskip("backend.core.ouroboros.governance.phase_runners.generate_runner")
    vr = pytest.importorskip("backend.core.ouroboros.governance.phase_runners.validate_runner")
    rg = pytest.importorskip("backend.core.ouroboros.governance.route_gate_contract")
    assert m.READONLY_TOOLS == rg.contract().navigation_tools
    assert all(m.IRON_GATE_TOOLS == g.required_evidence_tools for g in rg.contract().routes.values())
    assert m.R19_TOOLS == _frozenset_after(inspect.getsource(te.ToolLoopCoordinator.__init__),
                                           "self._EXPLORATION_TOOLS")
    assert all("required_evidence_tools" in inspect.getsource(x) for x in (gr, vr))
    for v in ("JARVIS_MIN_EXPLORATION_CALLS", "JARVIS_TOOL_LOOP_MIN_EXPLORATION",
              "JARVIS_TOOL_LOOP_CONVERGENCE_EXPLORE_CALLS", "JARVIS_TOOL_MASK_REJECT_CAP",
              "JARVIS_TOOL_LOOP_CONVERGENCE_HEAVY_LINES", "JARVIS_TOOL_LOOP_CONVERGENCE_MIN_CALLS"):
        monkeypatch.delenv(v, raising=False)
    assert ef.iron_gate_exploration_floor() == 2 == te._epistemic_exploration_floor()
    assert ef.iron_gate_exploration_floor("simple") == m.iron_gate_floor("simple")
    assert tm.tool_mask_reject_cap() == m.MASK_REJECT_CAP
    for raw in (None, "", " 9 ", "0", "-1", "x"):
        if raw is None:
            monkeypatch.delenv("JARVIS_TOOL_LOOP_CONVERGENCE_EXPLORE_CALLS", raising=False)
        else:
            monkeypatch.setenv("JARVIS_TOOL_LOOP_CONVERGENCE_EXPLORE_CALLS", raw)
        assert te._convergence_explore_call_threshold() == m.convergence_threshold(raw)
    monkeypatch.delenv("JARVIS_TOOL_LOOP_CONVERGENCE_EXPLORE_CALLS", raising=False)
    for base in (-1, 0, 3, 14, 30):
        for lines in (None, 0, 800, 801, 1200, 2000, 5000, 100_000):
            assert te.scale_convergence_threshold(base_threshold=base, target_line_count=lines) == \
                m.scale_convergence_threshold(base, lines)
        for c in range(0, 20):
            assert te._should_force_convergence(cumulative_explore_calls=c, threshold=base) == \
                (base > 0 and c >= base)
