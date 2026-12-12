"""A phase the operator's rung cannot use is refused before it starts, and a
reply's text is read from its text blocks.

Capture 3 (2026-12-06): an operator goal under ``watch`` ran CLASSIFY,
CONTEXT_EXPANSION ($0.0031), PLAN ($0.0653) and GENERATE ($0.1785) and was
vetoed only at GENERATE -> VALIDATE: $0.2469 for an op that could never land.
The plan was thrown away besides: the planner read ``content[0].text`` and met
a thinking block.
"""
from __future__ import annotations

import ast
import asyncio
import types
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from backend.core import anthropic_seam
from backend.core.ouroboros.governance import proactive_mode as pm
from backend.core.ouroboros.governance.op_context import OperationContext, OperationPhase as P
from backend.core.ouroboros.governance.orchestrator import GovernedOrchestrator
from backend.core.ouroboros.governance.phase_dispatcher import PhaseRunnerRegistry, dispatch_pipeline
from backend.core.ouroboros.governance.phase_runner import PhaseResult, PhaseRunner
from backend.core.ouroboros.governance.risk_engine import RiskTier

REPO = Path(__file__).resolve().parents[2]
ACT_RUNGS = ("promote", "safe_auto", "notify_apply", "approval_required")
BEFORE_GENERATE = ("CLASSIFY", "ROUTE", "CONTEXT_EXPANSION", "PLAN")
FROM_GENERATE = ("GENERATE", "GENERATE_RETRY", "VALIDATE", "VALIDATE_RETRY")
AFTER_ADMISSION = ("GATE", "APPROVE", "APPLY", "VERIFY", "VISUAL_VERIFY", "COMPLETE", "CANCELLED",
                   "EXPIRED", "POSTMORTEM")


@pytest.fixture
def rung(monkeypatch):
    monkeypatch.setenv("JARVIS_PROACTIVE_MODE_ENABLED", "1")
    pm.reset_controller()
    controller = pm.get_controller()

    def set_rung(name):
        controller.request("pay-after-veto-test", name)
    yield set_rung
    controller.release("pay-after-veto-test")
    pm.reset_controller()


# -- the rung's answer, per phase ------------------------------------------------------------------

def test_every_phase_is_named_or_deliberately_left_out():
    named = set(pm.PHASE_NEEDS)
    assert named == set(BEFORE_GENERATE) | set(FROM_GENERATE)
    assert named | set(AFTER_ADMISSION) == {p.name for p in P}


@pytest.mark.parametrize("name", ACT_RUNGS)
def test_an_act_rung_permits_every_phase(rung, name):
    if name == "promote" and pm.position("promote") not in pm.reachable():
        pytest.skip("promote is not reachable without its evidence")
    rung(name)
    assert all(pm.phase_permitted(ph).permitted for ph in pm.PHASE_NEEDS)


def test_explore_runs_up_to_plan_and_is_refused_from_generate(rung):
    rung("explore")
    assert all(pm.phase_permitted(ph).permitted for ph in BEFORE_GENERATE)
    for ph in FROM_GENERATE:
        verdict = pm.phase_permitted(ph)
        assert verdict.permitted is False and verdict.position == "explore", ph
        assert "explore" in verdict.reason


def test_a_phase_is_asked_by_enum_or_by_name_alike(rung):
    rung("explore")
    for phase in P:
        assert pm.phase_permitted(phase) == pm.phase_permitted(phase.name), phase


def test_an_unhashable_phase_fails_open(rung):
    rung("watch")
    assert pm.phase_permitted(["CLASSIFY"]) == pm.MutationVerdict(True, "unknown", "mode unavailable")


def test_watch_is_refused_before_anything_runs(rung):
    rung("watch")
    for ph in pm.PHASE_NEEDS:
        verdict = pm.phase_permitted(ph)
        assert verdict.permitted is False and verdict.position == "watch", ph
        assert "nothing is admitted" in verdict.reason


@pytest.mark.parametrize("ph", AFTER_ADMISSION + ("NOT_A_PHASE", None))
def test_a_phase_after_admission_is_never_stopped(rung, ph):
    rung("watch")
    verdict = pm.phase_permitted(ph)
    assert verdict.permitted is True and verdict.position == "unnamed"


def test_off_refuses_nothing(monkeypatch):
    monkeypatch.delenv("JARVIS_PROACTIVE_MODE_ENABLED", raising=False)
    pm.get_controller().request("pay-after-veto-test", "watch")
    try:
        assert pm.phase_permitted("CLASSIFY") == pm.MutationVerdict(True, "disabled", "proactive mode off")
    finally:
        pm.get_controller().release("pay-after-veto-test")


def test_a_fault_fails_open(monkeypatch):
    monkeypatch.setenv("JARVIS_PROACTIVE_MODE_ENABLED", "1")

    def boom():
        raise RuntimeError("controller exploded")
    monkeypatch.setattr(pm, "get_controller", boom)
    assert pm.phase_permitted("GENERATE") == pm.MutationVerdict(True, "unknown", "mode unavailable")


@pytest.mark.parametrize("name", ("safe_auto", "approval_required", "explore", "watch"))
def test_mutation_permitted_is_the_question_asked_of_validate(rung, name):
    rung(name)
    assert pm.mutation_permitted() == pm.phase_permitted("VALIDATE")


# -- the orchestrator's one veto terminal --------------------------------------------------------------

def _ctx():
    return OperationContext.create(target_files=("a.py",), description="pay after veto")


def _orchestrator(postmortem=None, ledger=None):
    fake = types.SimpleNamespace(
        _stack=types.SimpleNamespace(comm=types.SimpleNamespace(emit_postmortem=postmortem or AsyncMock())),
        _record_ledger=ledger or AsyncMock(),
    )
    fake._record_mode_veto = GovernedOrchestrator._record_mode_veto.__get__(fake)
    fake._maybe_complete_mode_veto = GovernedOrchestrator._maybe_complete_mode_veto.__get__(fake)
    return fake


def test_a_permitted_phase_ends_nothing(rung):
    rung("safe_auto")
    fake = _orchestrator()
    assert asyncio.run(fake._maybe_complete_mode_veto(_ctx(), "GENERATE")) is None
    fake._record_ledger.assert_not_awaited()
    fake._stack.comm.emit_postmortem.assert_not_awaited()


def test_a_refused_phase_ends_the_op_as_a_benign_completion(rung):
    rung("watch")
    fake = _orchestrator()
    ctx = _ctx()
    done = asyncio.run(fake._maybe_complete_mode_veto(ctx, "CLASSIFY"))
    assert done.phase is P.COMPLETE and done.terminal_reason_code == "no_op_mode_veto"
    fake._stack.comm.emit_postmortem.assert_awaited_once_with(
        op_id=ctx.op_id, root_cause="no_op_mode_veto", failed_phase=None, next_safe_action="none")
    (args, _), = fake._record_ledger.await_args_list
    assert args[0] is done and args[2] == {"reason": "no_op_mode_veto", "position": "watch",
                                           "before": "CLASSIFY", "candidates": 0}


def test_the_candidates_a_late_veto_drops_are_counted(rung):
    rung("explore")
    fake = _orchestrator()
    generation = types.SimpleNamespace(candidates=("c1", "c2"))
    done = asyncio.run(fake._maybe_complete_mode_veto(_ctx(), "VALIDATE", generation))
    assert done.generation is generation
    assert fake._record_ledger.await_args.args[2]["candidates"] == 2


def test_a_failing_postmortem_or_ledger_still_ends_the_op(rung):
    rung("watch")
    fake = _orchestrator(AsyncMock(side_effect=RuntimeError("bus down")),
                         AsyncMock(side_effect=OSError("ledger full")))
    done = asyncio.run(fake._maybe_complete_mode_veto(_ctx(), "PLAN"))
    assert done.terminal_reason_code == "no_op_mode_veto"


def test_a_failing_verdict_fails_open(monkeypatch):
    def boom(phase):
        raise RuntimeError("no verdict")
    monkeypatch.setattr(pm, "phase_permitted", boom)
    assert asyncio.run(_orchestrator()._maybe_complete_mode_veto(_ctx(), "CLASSIFY")) is None


# -- the dispatcher: a vetoed op makes no paid call ------------------------------------------------------

CHAIN = (P.CLASSIFY, P.ROUTE, P.CONTEXT_EXPANSION, P.PLAN, P.GENERATE, P.VALIDATE)


def _paid_runner(phase, nxt, spent):
    class _Paid(PhaseRunner):
        async def run(self, ctx):
            spent.append(phase.name)
            if nxt is None:
                return PhaseResult(next_ctx=ctx, next_phase=None, status="ok")
            kw = {"risk_tier": RiskTier.SAFE_AUTO} if nxt is P.ROUTE else {}
            return PhaseResult(next_ctx=ctx.advance(nxt, **kw), next_phase=nxt, status="ok")
    _Paid.phase = phase
    return _Paid


def _paid_pipeline(spent):
    """One runner per phase, each a paid call (recorded in *spent*)."""
    reg = PhaseRunnerRegistry()
    for i, phase in enumerate(CHAIN):
        nxt = CHAIN[i + 1] if i + 1 < len(CHAIN) else None

        _Paid = _paid_runner(phase, nxt, spent)
        reg.register(phase, lambda o, s, p, c, _cls=_Paid: _cls())
    return reg


def _dispatch(spent):
    fake = _orchestrator()
    fake._maybe_complete_cosmetic_candidate = AsyncMock(return_value=None)
    fake._prune_cosmetic_siblings = AsyncMock(side_effect=lambda ctx, gen: gen)
    fake._is_cancel_requested = lambda *a, **k: False
    return fake, asyncio.run(dispatch_pipeline(fake, None, _ctx(), registry=_paid_pipeline(spent)))


def test_watch_makes_no_paid_call_at_all(rung):
    rung("watch")
    spent = []
    fake, done = _dispatch(spent)
    assert spent == [] and done.terminal_reason_code == "no_op_mode_veto"
    assert fake._record_ledger.await_args.args[2]["before"] == "CLASSIFY"


def test_explore_plans_and_is_refused_before_generate_is_paid_for(rung):
    rung("explore")
    spent = []
    fake, done = _dispatch(spent)
    assert spent == ["CLASSIFY", "ROUTE", "CONTEXT_EXPANSION", "PLAN"]
    assert done.terminal_reason_code == "no_op_mode_veto"
    assert fake._record_ledger.await_args.args[2]["before"] == "GENERATE"


def test_an_act_rung_runs_the_whole_pipeline(rung):
    rung("safe_auto")
    spent = []
    fake, done = _dispatch(spent)
    assert spent == [p.name for p in CHAIN] and done.terminal_reason_code != "no_op_mode_veto"
    fake._record_ledger.assert_not_awaited()


def test_a_dial_tightened_during_an_op_stops_it_at_its_next_phase(rung):
    rung("safe_auto")
    spent = []

    reg = _paid_pipeline(spent)
    plan_runner = reg.get(P.PLAN)

    def tightening(o, s, p, c):
        runner = plan_runner(o, s, p, c)
        original = runner.run

        async def run(ctx):
            result = await original(ctx)
            rung("watch")                                     # the operator turns the dial while PLAN runs
            return result
        runner.run = run
        return runner
    reg.register(P.PLAN, tightening)
    fake = _orchestrator()
    fake._maybe_complete_cosmetic_candidate = AsyncMock(return_value=None)
    fake._prune_cosmetic_siblings = AsyncMock(side_effect=lambda ctx, gen: gen)
    done = asyncio.run(dispatch_pipeline(fake, None, _ctx(), registry=reg))
    assert spent == ["CLASSIFY", "ROUTE", "CONTEXT_EXPANSION", "PLAN"]
    assert done.terminal_reason_code == "no_op_mode_veto"


def test_a_failing_veto_consult_passes_forward(rung):
    rung("watch")
    spent = []
    fake = _orchestrator()
    fake._maybe_complete_mode_veto = AsyncMock(side_effect=RuntimeError("consult broke"))
    fake._maybe_complete_cosmetic_candidate = AsyncMock(return_value=None)
    fake._prune_cosmetic_siblings = AsyncMock(side_effect=lambda ctx, gen: gen)
    asyncio.run(dispatch_pipeline(fake, None, _ctx(), registry=_paid_pipeline(spent)))
    assert spent == [p.name for p in CHAIN]                   # mandate 4: a gate fault never blocks


def test_the_rung_is_asked_before_either_route_starts():
    import inspect
    import textwrap
    from backend.core.ouroboros.governance import orchestrator as orch
    src = textwrap.dedent(inspect.getsource(orch.GovernedOrchestrator._run_pipeline))
    body = "\n".join(ast.unparse(s) for s in ast.parse(src).body[0].body)
    asked = body.index("self._maybe_complete_mode_veto(ctx, 'CLASSIFY')")
    assert asked < body.index("_dispatch_pipeline(self, _serpent, ctx)")


# -- reply text ---------------------------------------------------------------------------------------

def _block(kind, **fields):
    return types.SimpleNamespace(type=kind, **fields)


@pytest.mark.parametrize("content, text", [
    ([_block("thinking", thinking="hmm", signature="s"), _block("text", text="the plan")], "the plan"),
    ([_block("redacted_thinking", data="x"), _block("text", text="a"), _block("text", text="b")], "ab"),
    ([_block("text", text="call:"), _block("tool_use", id="t", name="read", input={})], "call:"),
    ([{"type": "thinking", "thinking": "hmm"}, {"type": "text", "text": "dict shape"}], "dict shape"),
    ([_block("thinking", thinking="only")], ""),
    ([], ""), (None, ""),
    ([_block("text", text=None), _block("text", text=3), _block("text")], ""),
    ([_block("text", text="kept"), _block("text", text=3), {"type": "text", "text": b"bytes"}], "kept"),
    ([types.SimpleNamespace(text="no type")], ""),
])
def test_reply_text_joins_only_the_text_blocks(content, text):
    assert anthropic_seam.reply_text(types.SimpleNamespace(content=content)) == text


@pytest.mark.parametrize("message", [None, object(), "a string", types.SimpleNamespace(content=5)])
def test_reply_text_of_something_that_is_not_a_reply_is_empty(message):
    assert anthropic_seam.reply_text(message) == ""


def test_o_and_v_never_reads_the_first_block_as_the_reply():
    offenders = []
    for path in sorted((REPO / "backend/core/ouroboros").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if (isinstance(node, ast.Attribute) and node.attr == "text"
                    and isinstance(node.value, ast.Subscript)
                    and isinstance(node.value.value, ast.Attribute) and node.value.value.attr == "content"):
                offenders.append(f"{path.relative_to(REPO)}:{node.lineno}")
    assert offenders == []


def test_the_planner_and_the_tool_loop_use_the_seam():
    src = (REPO / "backend/core/ouroboros/governance/providers.py").read_text()
    assert "from backend.core.anthropic_seam import reply_text as _reply_text" in src
    assert src.count("_reply_text(") >= 2


# -- every phase's spend counts against the op's cap ---------------------------------------------------

from backend.core.ouroboros.governance import cost_governor as cg  # noqa: E402


@pytest.fixture
def governor(monkeypatch):
    gov = cg.CostGovernor(cg.CostGovernorConfig())
    monkeypatch.setattr(cg, "_default_cost_governor", gov)
    return gov


def test_a_charge_in_scope_lands_on_that_op_and_phase(governor):
    token = cg.enter_scope("op-1", "PLAN")
    try:
        assert cg.charge_in_scope(0.0653, "claude-api") is True
    finally:
        cg.leave_scope(token)
    assert dict(governor.get_phase_breakdown("op-1").by_phase) == {"PLAN": pytest.approx(0.0653)}
    assert cg._SCOPE.get() is None


def test_outside_a_scope_nothing_is_charged(governor):
    assert cg.charge_in_scope(0.5, "claude-api") is False
    assert governor.session_total_cumulative_usd() == 0.0


def test_without_a_governor_nothing_is_charged(monkeypatch):
    monkeypatch.setattr(cg, "_default_cost_governor", None)
    token = cg.enter_scope("op-1", "PLAN")
    try:
        assert cg.charge_in_scope(0.5, "claude-api") is False
    finally:
        cg.leave_scope(token)


def test_a_failing_charge_never_raises(monkeypatch):
    class Broken:
        def charge(self, *a, **k):
            raise RuntimeError("ledger broke")
    monkeypatch.setattr(cg, "_default_cost_governor", Broken())
    token = cg.enter_scope("op-1", "PLAN")
    try:
        assert cg.charge_in_scope(0.5, "claude-api") is False
    finally:
        cg.leave_scope(token)


def test_scopes_nest_and_restore(governor):
    outer = cg.enter_scope("op-1", "CONTEXT_EXPANSION")
    inner = cg.enter_scope("op-2", "PLAN")
    cg.charge_in_scope(0.2, "claude-api")
    cg.leave_scope(inner)
    cg.charge_in_scope(0.1, "claude-api")
    cg.leave_scope(outer)
    assert dict(governor.get_phase_breakdown("op-2").by_phase) == {"PLAN": pytest.approx(0.2)}
    assert dict(governor.get_phase_breakdown("op-1").by_phase) == {"CONTEXT_EXPANSION": pytest.approx(0.1)}


def _plan_spending_pipeline(spent, cost):
    """The paid pipeline, with CONTEXT_EXPANSION and PLAN each making a text-only
    paid call that reports its cost nowhere but through the scope."""
    reg = _paid_pipeline(spent)
    for phase in (P.CONTEXT_EXPANSION, P.PLAN):
        make = reg.get(phase)

        def spending(o, s, p, c, _make=make):
            runner = _make(o, s, p, c)
            original = runner.run

            async def run(ctx):
                cg.charge_in_scope(cost, "claude-api")
                return await original(ctx)
            runner.run = run
            return runner
        reg.register(phase, spending)
    return reg


def test_each_phase_runner_runs_in_its_op_and_phase_scope(rung, governor):
    rung("safe_auto")
    spent = []
    fake = _orchestrator()
    fake._maybe_complete_cosmetic_candidate = AsyncMock(return_value=None)
    fake._prune_cosmetic_siblings = AsyncMock(side_effect=lambda ctx, gen: gen)
    ctx = _ctx()
    asyncio.run(dispatch_pipeline(fake, None, ctx, registry=_plan_spending_pipeline(spent, 0.03)))
    totals = dict(governor.get_phase_breakdown(ctx.op_id).by_phase)
    assert totals == {"CONTEXT_EXPANSION": pytest.approx(0.03), "PLAN": pytest.approx(0.03)}
    assert cg._SCOPE.get() is None


def test_a_runner_that_raises_still_leaves_its_scope(rung, governor):
    rung("safe_auto")
    reg = PhaseRunnerRegistry()

    class Boom(PhaseRunner):
        phase = P.CLASSIFY

        async def run(self, ctx):
            raise RuntimeError("runner broke")
    reg.register(P.CLASSIFY, lambda o, s, p, c: Boom())
    fake = _orchestrator()
    with pytest.raises(RuntimeError, match="runner broke"):
        asyncio.run(dispatch_pipeline(fake, None, _ctx(), registry=reg))
    assert cg._SCOPE.get() is None


def test_the_claude_planner_charges_its_cost_through_the_scope(governor, monkeypatch):
    from backend.core.ouroboros.governance.providers import ClaudeProvider
    src = (REPO / "backend/core/ouroboros/governance/providers.py").read_text()
    plan = src[src.index("    async def plan(self, prompt: str, deadline: datetime) -> str:\n        \"\"\"Send a "
                         "lightweight planning prompt; return raw string response.\n\n        Used by ContextExpander "
                         "for expansion rounds. Caller parses expansion.1 JSON.\n        Counts"):]
    assert "self._record_plan_cost(message)" in plan[:plan.index("return _reply_text(message)")]
    provider = types.SimpleNamespace(_daily_spend=0.0)
    provider._estimate_cost = lambda i, o: i / 1e6 * 3 + o / 1e6 * 15
    provider._record_cost = ClaudeProvider._record_cost.__get__(provider)
    provider.provider_name = "claude-api"
    message = types.SimpleNamespace(usage=types.SimpleNamespace(input_tokens=10_000, output_tokens=2_000))
    token = cg.enter_scope("op-9", "PLAN")
    try:
        cost = ClaudeProvider._record_plan_cost(provider, message)
    finally:
        cg.leave_scope(token)
    assert cost == pytest.approx(0.06) and provider._daily_spend == pytest.approx(0.06)
    assert dict(governor.get_phase_breakdown("op-9").by_phase) == {"PLAN": pytest.approx(0.06)}
    assert ClaudeProvider._record_plan_cost(provider, types.SimpleNamespace(usage=None)) == 0.0


def test_the_value_gate_is_asked_only_before_validate(rung):
    """A generation already in hand (a retry, or a resumed op) must not be
    walked for cosmetic-ness before any other phase."""
    from backend.core.ouroboros.governance.phase_dispatcher import PhaseContext, _gate_before
    rung("safe_auto")
    fake = _orchestrator()
    terminal = types.SimpleNamespace(op_id="op-cosmetic")
    fake._maybe_complete_cosmetic_candidate = AsyncMock(return_value=terminal)
    fake._prune_cosmetic_siblings = AsyncMock(side_effect=lambda ctx, gen: gen)
    pctx = PhaseContext()
    pctx.generation = types.SimpleNamespace(candidates=("c",))
    for phase in P:
        if phase is not P.VALIDATE:
            assert asyncio.run(_gate_before(fake, _ctx(), phase, pctx)) is None, phase
    fake._maybe_complete_cosmetic_candidate.assert_not_awaited()
    assert asyncio.run(_gate_before(fake, _ctx(), P.VALIDATE, pctx)) is terminal


def test_the_scope_is_left_in_the_callers_own_context(governor):
    """asyncio.run copies the context, so only a check inside the same task
    sees a scope that was never reset."""
    from backend.core.ouroboros.governance.phase_dispatcher import _run_in_scope

    class Plain(PhaseRunner):
        phase = P.PLAN

        async def run(self, ctx):
            assert cg._SCOPE.get() == (ctx.op_id, "PLAN")
            return PhaseResult(next_ctx=ctx, next_phase=None, status="ok")

    class Raising(Plain):
        async def run(self, ctx):
            raise RuntimeError("runner broke")

    async def inside():
        await _run_in_scope(Plain(), _ctx(), P.PLAN)
        after_ok = cg._SCOPE.get()
        with pytest.raises(RuntimeError):
            await _run_in_scope(Raising(), _ctx(), P.PLAN)
        return after_ok, cg._SCOPE.get()
    assert asyncio.run(inside()) == (None, None)


def test_spend_is_tagged_with_the_phase_dispatched_not_the_ctx_phase(rung, governor):
    """A runner may hand over without advancing ctx (the GENERATE -> VALIDATE
    handoff); the phase being run is the dispatcher's, not ctx.phase."""
    rung("safe_auto")
    reg = PhaseRunnerRegistry()

    class Expand(PhaseRunner):
        phase = P.CONTEXT_EXPANSION

        async def run(self, ctx):
            return PhaseResult(next_ctx=ctx, next_phase=P.PLAN, status="ok")    # ctx not advanced

    class Plan(PhaseRunner):
        phase = P.PLAN

        async def run(self, ctx):
            cg.charge_in_scope(0.05, "claude-api")
            return PhaseResult(next_ctx=ctx, next_phase=None, status="ok")
    reg.register(P.CONTEXT_EXPANSION, lambda o, s, p, c: Expand())
    reg.register(P.PLAN, lambda o, s, p, c: Plan())
    from backend.core.ouroboros.governance.risk_engine import RiskTier as _RT
    ctx = _ctx().advance(P.ROUTE, risk_tier=_RT.SAFE_AUTO).advance(P.CONTEXT_EXPANSION)
    asyncio.run(dispatch_pipeline(_orchestrator(), None, ctx, registry=reg))
    assert dict(governor.get_phase_breakdown(ctx.op_id).by_phase) == {"PLAN": pytest.approx(0.05)}
