"""Tests for Exercise 4.2. Run: pytest docs/architecture/paper_assets/exercises/part-iv -k ex_4_2"""
from __future__ import annotations

import asyncio
import random
import time
import uuid
from dataclasses import fields

import pytest

from _exlib import load

m = load("ex_4_2_round_budget")
R = m.Reply


def read(**kw):
    return R("tools", ("read_file",), **kw)


def test_build_defaults():
    p = m.BudgetPlan.build(60.0, 15, 30.0)
    assert (p.final_write_reserve_s, p.min_per_round_s, p.max_per_round_s) == (10.0, 3.0, 30.0)
    assert p.min_ttft_floor_s == 45.0 and p.effective_max_rounds == 15
    p = m.BudgetPlan.build(20.0, 15, 30.0)
    assert (p.final_write_reserve_s, p.min_per_round_s, p.effective_max_rounds) == (5.0, 1.0, 15)
    p = m.BudgetPlan.build(8.0, 15, 30.0)
    assert (p.final_write_reserve_s, p.min_per_round_s, p.effective_max_rounds) == (2.0, 1.0, 6)
    p = m.BudgetPlan.build(0.5, 0, 0.1)                       # every clamp at once
    assert (p.total_budget_s, p.final_write_reserve_s, p.min_per_round_s) == (1.0, 0.0, 1.0)
    assert (p.max_per_round_s, p.hard_max_rounds, p.effective_max_rounds) == (1.0, 1, 1)
    p = m.BudgetPlan.build(100.0, 15, 30.0, min_per_round_s=0.1, min_ttft_floor_s=-3)
    assert p.min_per_round_s == 0.5 and p.min_ttft_floor_s == 0.0


def test_cap_is_fifteen_on_route_budgets():
    for T in (30, 55, 60, 120, 220, 240):                    # §19.5 step 2
        assert m.BudgetPlan.build(T, 15, 30.0).effective_max_rounds == 15
    assert m.BudgetPlan.build(19.0, 15, 30.0).effective_max_rounds == 14


def test_per_round_timeout_and_viability():
    p = m.BudgetPlan.build(60.0, 15, 30.0)
    assert p.per_round_timeout(60.0, 15) == pytest.approx(50 / 15)
    assert p.per_round_timeout(12.0, 10) == 3.0               # clamped up to min-per-round
    assert p.per_round_timeout(400.0, 1) == 30.0              # clamped down to the ceiling
    assert p.per_round_timeout(5.0, 0) == 3.0
    assert p.should_stop_for_final_write(10.0) and not p.should_stop_for_final_write(10.01)
    assert p.is_next_round_viable(30.0, 5) and not p.is_next_round_viable(29.99, 5)
    wide = m.BudgetPlan.build(600.0, 15, 60.0)                # a profiler hint of 60 s
    assert wide.is_next_round_viable(45.0, 1) and not wide.is_next_round_viable(44.9, 1)


def test_always_read_probe_from_figure_70():
    out = m.run_skeleton(m.BudgetPlan.build(600.0, 15, 30.0), lambda i: read())
    assert (out.exit, out.model_calls, out.records, out.tool_rounds) == (m.RETURN_FINALIZE, 18, 14, 14)
    assert out.nudged and out.trigger == "round_cap"
    out = m.run_skeleton(m.BudgetPlan.build(600.0, 4, 30.0), lambda i: read())
    assert (out.exit, out.model_calls, out.records) == (m.RETURN_FINALIZE, 7, 3)


def test_context_axis_fires_before_the_round_axis():
    # seven reads per round: 14 cumulative after round 1, so round 2 is dropped
    out = m.run_skeleton(m.BudgetPlan.build(600.0, 15, 30.0),
                         lambda i: R("tools", ("read_file",) * 7) if i < 3 else R("final"))
    assert (out.trigger, out.records, out.tool_rounds, out.model_calls, out.exit) == \
        ("context_horizon", 14, 2, 4, m.RETURN_FINAL)


def test_starved_nudge_probe():
    # §19.5 Key code 3: floor 3 s, 8 s budget; the time-axis nudge never gets its grace round
    plan = m.BudgetPlan.build(8.0, 15, 30.0, min_ttft_floor_s=3.0)
    script = [read(model_s=1.0, tool_s=1.5), read(model_s=4.0), R("final")]
    out = m.run_skeleton(plan, script)
    assert (out.exit, out.records, out.model_calls, out.trigger) == (m.TTFT_FLOOR, 1, 2, "time_reserve")


def test_default_floor_starves_rounds_after_round_zero():
    out = m.run_skeleton(m.BudgetPlan.build(60.0, 15, 30.0), [read(model_s=31.0), read()])
    assert (out.exit, out.model_calls, out.records) == (m.TTFT_FLOOR, 1, 1)
    out = m.run_skeleton(m.BudgetPlan.build(60.0, 15, 30.0), [read(model_s=59.5), read()])
    assert (out.exit, out.model_calls) == (m.STARVED, 1)
    out = m.run_skeleton(m.BudgetPlan.build(60.0, 15, 30.0), [read(model_s=61.0)])
    assert (out.exit, out.records) == (m.DEADLINE, 0)


def test_reserve_scaling_for_heavy_ops():
    assert m.scale_final_write_reserve(10.0, 120.0, None) == 10.0
    assert m.scale_final_write_reserve(10.0, 120.0, 800) == 10.0
    assert m.scale_final_write_reserve(10.0, 120.0, 3000) == 37.5
    assert m.scale_final_write_reserve(10.0, 120.0, 100_000) == 60.0      # capped at half
    assert m.scale_final_write_reserve(10.0, 0.0, 3000) == 10.0
    assert m.scale_final_write_reserve(-1.0, 120.0, 3000) == -1.0


def test_a_heavy_op_reserve_lets_the_time_axis_grace_round_run():
    # reserve 37.5 s is above the 30 s viability floor (Exercise 4.7 (d))
    r = m.scale_final_write_reserve(10.0, 120.0, 3000)
    plan = m.BudgetPlan.build(120.0, 15, 30.0, final_write_reserve_s=r)
    script = [read(model_s=1.0, tool_s=1.0), read(model_s=84.0), R("final")]
    out = m.run_skeleton(plan, script)
    assert (out.exit, out.model_calls, out.records, out.trigger) == (m.RETURN_FINAL, 3, 1, "time_reserve")


def test_premature_answers_and_the_round_cap():
    out = m.run_skeleton(m.BudgetPlan.build(600.0, 15, 30.0), lambda i: R("final"))
    assert (out.exit, out.model_calls, out.records) == (m.RETURN_FINAL, 3, 0)
    # a rejected answer on the last round leaves no nudge, so the cap raises
    plan = m.BudgetPlan.build(600.0, 3, 30.0)
    script = [R("tools", ("run_tests",)), R("tools", ("edit_file",)), R("final"), R("final")]
    out = m.run_skeleton(plan, script)
    assert (out.exit, out.model_calls, out.records, out.nudged) == (m.MAX_ROUNDS, 3, 2, False)


def test_loop_breaker_and_progress_tools_after_the_nudge():
    plan = m.BudgetPlan.build(600.0, 15, 30.0)
    out = m.run_skeleton(plan, [read(), read(), read(repeat=True), read(repeat=True)])
    assert (out.exit, out.model_calls, out.records) == (m.RETURN_EJECT, 4, 2)
    plan = m.BudgetPlan.build(600.0, 2, 30.0)                 # nudge on round 1
    out = m.run_skeleton(plan, [read(), read(), R("tools", ("read_file", "edit_file"))])
    assert (out.exit, out.model_calls, out.records) == (m.RETURN_FINALIZE, 3, 1)


def _adversary(E):
    """The longest run: E pre-nudge calls, then six more (Exercise 4.7)."""
    def reply(i):
        if i <= E - 2:
            return R("tools", ("run_tests",))
        if i == E - 1:
            return R("tools", ("run_tests",))                 # the round axis drops this one
        if i == E:
            return R("tools", ("run_tests",), repeat=True)
        if i in (E + 1, E + 2):
            return R("tools", ("read_file",) if i == E + 1 else ("list_dir",))
        return R("final")
    return reply


def test_the_longest_run():
    for E in (2, 4, 15):
        out = m.run_skeleton(m.BudgetPlan.build(600.0, E, 30.0), _adversary(E))
        assert (out.exit, out.model_calls, out.tool_rounds) == (m.RETURN_FINAL, E + 6, E - 1)


def test_random_scripts_respect_the_bounds():
    rng = random.Random(42)
    names = ["read_file", "list_dir", "run_tests", "edit_file", "git_log"]
    for _ in range(400):
        hard = rng.randint(1, 15)
        plan = m.BudgetPlan.build(rng.choice([8.0, 40.0, 600.0]), hard, 30.0)
        replies = [R("final") if rng.random() < 0.25 else
                   R("tools", tuple(rng.choice(names) for _ in range(rng.randint(1, 3))),
                     repeat=rng.random() < 0.15, model_s=rng.choice([0.0, 0.5, 4.0]),
                     tool_s=rng.choice([0.0, 1.0])) for _ in range(40)]
        out = m.run_skeleton(plan, replies)
        E = plan.effective_max_rounds
        assert out.model_calls <= E + 6
        assert out.tool_rounds <= max(0, E - 1)
        assert out.records <= 3 * out.tool_rounds
        if out.exit == m.RETURN_FINAL:
            assert replies[out.model_calls - 1].kind == "final"
        if out.exit == m.MAX_ROUNDS:
            assert not out.nudged


# ---------------------------------------------------------------- oracle

def _contract_navigation_tools():
    """The read-only navigation set: the route gate contract's navigation_tools."""
    return pytest.importorskip("backend.core.ouroboros.governance.route_gate_contract").contract().navigation_tools


@pytest.mark.oracle
def test_plan_matches_the_real_budget_plan():
    te = pytest.importorskip("backend.core.ouroboros.governance.tool_executor")
    assert (te._DEFAULT_MIN_PER_ROUND_S, te._DEFAULT_FINAL_WRITE_RESERVE_S,
            te._DEFAULT_MIN_TTFT_FLOOR_S) == (m.DEFAULT_MIN_PER_ROUND_S,
                                              m.DEFAULT_FINAL_WRITE_RESERVE_S,
                                              m.DEFAULT_MIN_TTFT_FLOOR_S)
    assert _contract_navigation_tools() == m.READONLY_EXPLORATION_TOOLS
    assert te._convergence_explore_call_threshold() == m.CONVERGENCE_EXPLORE_CALLS
    assert te._enforcement_rounds_cap() == m.ENFORCEMENT_ROUNDS
    assert te._convergence_heavy_lines() == m.HEAVY_LINES
    assert te._final_write_reserve_max_fraction() == m.RESERVE_MAX_FRACTION
    for base, tot, lines in [(10.0, 120.0, None), (10.0, 120.0, 800), (10.0, 120.0, 3000),
                             (10.0, 120.0, 10 ** 6), (2.0, 8.0, 5000), (10.0, 0.0, 3000),
                             (-1.0, 50.0, 3000), (10.0, 240.0, "3000")]:
        assert m.scale_final_write_reserve(base, tot, lines) == \
            te.scale_final_write_reserve(base_reserve=base, total_budget_s=tot, target_line_count=lines)
    rng = random.Random(5)
    for _ in range(500):
        args = (rng.choice([0.2, 3.0, 8.0, 19.5, 60.0, 240.0]), rng.randint(0, 20),
                rng.choice([0.1, 30.0, 90.0]))
        kw = {}
        if rng.random() < 0.5:
            kw["min_ttft_floor_s"] = rng.choice([0.0, 3.0, 45.0])
        if rng.random() < 0.3:
            kw["final_write_reserve_s"] = rng.choice([0.0, 5.0, 500.0])
        ours, real = m.BudgetPlan.build(*args, **kw), te.BudgetPlan.build(*args, **kw)
        for f in fields(real):
            assert getattr(ours, f.name) == pytest.approx(getattr(real, f.name)), f.name
        assert ours.effective_max_rounds == real.effective_max_rounds
        for rem, rl in [(rng.uniform(-5, 300), rng.randint(0, 15)) for _ in range(5)]:
            assert ours.per_round_timeout(rem, rl) == pytest.approx(real.per_round_timeout(rem, rl))
            assert ours.is_next_round_viable(rem, rl) == real.is_next_round_viable(rem, rl)
            assert ours.should_stop_for_final_write(rem) == real.should_stop_for_final_write(rem)


def _run_real(te, tmp_path, max_rounds, calls_for):
    """Drive the real ToolLoopCoordinator.run with a stub model, policy and backend."""

    class Policy:
        def repo_root_for(self, repo):
            return tmp_path

        def evaluate(self, call, ctx):
            return te.PolicyResult(decision=te.PolicyDecision.ALLOW, reason_code="")

    class Backend:
        async def execute_async(self, call, policy_ctx, deadline):
            return te.ToolResult(tool_call=call, output="ok", status=te.ToolExecStatus.SUCCESS)

        def release_op(self, op_id):
            return None

    coord = te.ToolLoopCoordinator(backend=Backend(), policy=Policy(),
                                   max_rounds=max_rounds, tool_timeout_s=30.0)
    n = {"calls": 0}

    async def generate(prompt):
        n["calls"] += 1
        return str(n["calls"] - 1)

    def parse(raw):
        spec = calls_for(int(raw))
        return None if spec is None else [te.ToolCall(name=a, arguments=b) for a, b in spec]

    async def go():
        try:
            _raw, recs = await coord.run(prompt="BASE", generate_fn=generate, parse_fn=parse,
                                         repo="jarvis", op_id="ex42-" + uuid.uuid4().hex,
                                         deadline=time.monotonic() + 600.0)
            return "return", len(recs)
        except RuntimeError as exc:
            return str(exc).split(":")[0], len(getattr(exc, "tool_records", ()) or ())

    kind, records = asyncio.run(go())
    return kind, records, n["calls"]


@pytest.mark.oracle
def test_skeleton_agrees_with_the_real_loop(tmp_path, monkeypatch):
    te = pytest.importorskip("backend.core.ouroboros.governance.tool_executor")
    for var in ("JARVIS_TOOL_LOOP_ENFORCEMENT_ROUNDS", "JARVIS_TOOL_MASK_REJECT_CAP",
                "JARVIS_MIN_EXPLORATION_CALLS", "JARVIS_TOOL_LOOP_CONVERGENCE_EXPLORE_CALLS",
                "JARVIS_VENOM_LOOP_BREAKER_ENABLED"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("JARVIS_TOOL_NARRATION_ENABLED", "false")

    def fresh_read(i):      # distinct arguments, so the real breaker never trips
        return [("read_file", {"path": uuid.uuid4().hex + ".py"})]

    for E in (4, 15):
        kind, records, calls = _run_real(te, tmp_path, E, fresh_read)
        sim = m.run_skeleton(m.BudgetPlan.build(600.0, E, 30.0), lambda i: read())
        assert (kind, records, calls) == ("return", sim.records, sim.model_calls)

    E = 4
    same = [("run_tests", {"paths": ["tests/test_same.py"]})]

    def adversary(i):        # the real breaker trips on round E: rounds E-2, E-1, E are identical
        if i <= E - 3:
            return [("run_tests", {"paths": [uuid.uuid4().hex]})]
        if i in (E - 2, E - 1, E):
            return same
        if i == E + 1:
            return [("read_file", {"path": uuid.uuid4().hex})]
        if i == E + 2:
            return [("list_dir", {"path": uuid.uuid4().hex})]
        return None

    kind, records, calls = _run_real(te, tmp_path, E, adversary)
    sim = m.run_skeleton(m.BudgetPlan.build(600.0, E, 30.0), _adversary(E))
    assert (kind, records, calls) == ("return", sim.records, sim.model_calls) == ("return", 3, 10)
