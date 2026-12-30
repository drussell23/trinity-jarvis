"""A step the money does not cover goes to a cheaper model where the policy allows it
(``governance.cheaper_model``): the real SDK client over a mock transport, the real ledger and the shipped policy."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

httpx = pytest.importorskip("httpx")
pytest.importorskip("anthropic")

from backend.core import policy_file, spend_ledger as sl  # noqa: E402
from backend.core.ouroboros.governance import _governance_state as gs, budget_desk as bd, cheaper_model as cm  # noqa: E402
from backend.core.ouroboros.governance import fsm_checkpoint as ck, live_preemption, metered_claude as mc, paid_lanes  # noqa: E402
from backend.core.ouroboros.governance import preemption, session_budget_authority  # noqa: E402
from backend.core.ouroboros.governance.budget_wait import Waiting  # noqa: E402
from backend.core.ouroboros.governance.op_context import OperationContext, OperationPhase  # noqa: E402
from backend.core.ouroboros.governance.risk_engine import RiskTier  # noqa: E402
from backend.core.voice_brain_lane import BrainFault  # noqa: E402

SAFE, NORMAL, ASKS = RiskTier.SAFE_AUTO, RiskTier.NOTIFY_APPLY, RiskTier.APPROVAL_REQUIRED
ROLES = policy_file.section("model_roles")
HIGH, MID, FAST = ROLES["tier_high"], ROLES["tier_mid"], ROLES["tier_fast"]


@pytest.fixture(autouse=True)
def world(tmp_path, monkeypatch):
    from tests.support import fake_credentials as fake
    folder = tmp_path / "checkpoints"
    folder.mkdir()
    monkeypatch.setattr(ck, "checkpoint_dir", lambda base_dir=None: str(folder))
    monkeypatch.setattr(sl, "ledger_path", lambda: tmp_path / "spend" / "ledger.db")
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    monkeypatch.setenv(paid_lanes.MASTER_ENV, "true")
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_PROVIDER_CLAUDE_DISABLED", "JARVIS_CLAUDE_DAILY_CAP_USD", "JARVIS_AEGIS_URL",
                "JARVIS_AEGIS_ENABLED", sl.BUDGET_TZ_ENV, "JARVIS_SPEND_HOLD_TTL_S"):
        monkeypatch.delenv(env, raising=False)
    paid_lanes.reset_for_tests()
    session_budget_authority.reset_for_tests()              # a session another test left has its own, smaller budget
    cm._work.clear()
    mc._repairs.clear()
    yield
    asyncio.run(sl.close_ledger())
    paid_lanes.reset_for_tests()
    cm._work.clear()
    preemption.reset_preemptions()


class Limit:
    """The real ledger, whose every hold above *usd* for a dearer model is refused as the day's share would."""

    def __init__(self, monkeypatch, *refused):
        self.refused, self.asked = set(refused), []
        real = sl.reserve

        async def reserve(provider, model, **more):
            self.asked.append(model)
            if model in self.refused:
                raise sl.PoolExhausted("ouroboros_autonomous", "its share is used")
            return await real(provider, model, **more)
        monkeypatch.setattr(sl, "reserve", reserve)


@pytest.fixture
def limit(monkeypatch):
    return Limit(monkeypatch, HIGH, MID, FAST)


def client(sent):
    from anthropic import AsyncAnthropic  # noqa: F401

    def handler(request):
        body = json.loads(request.content)
        sent.append(body)
        message = {"id": "m", "type": "message", "role": "assistant", "model": body["model"], "stop_reason": "end_turn",
                   "stop_sequence": None, "content": [{"type": "text", "text": "ok"}],
                   "usage": {"input_tokens": 10, "output_tokens": 2}}
        if not body.get("stream"):
            return httpx.Response(200, json=message)
        events = [("message_start", {"message": {**message, "content": [], "stop_reason": None}}),
                  ("message_delta", {"delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"output_tokens": 2}}),
                  ("message_stop", {})]
        text = "".join(f"event: {name}\ndata: {json.dumps({'type': name, **data})}\n\n" for name, data in events)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=text)
    return mc.metered_class()(api_key="k", max_retries=0, http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


def ctx(tier=NORMAL, files=("backend/core/clock.py",), phase=None):
    return SimpleNamespace(op_id="op-1", risk_tier=tier, target_files=files, phase=SimpleNamespace(name=phase or "PLAN"),
                           intake_evidence_json="")


async def step(kind, context=None, *, turns=(), failed=False, stream=False):
    """One step of op-1; the body that was sent."""
    sent = []
    messages = [{"role": "user", "content": "go"}, *turns]
    with live_preemption.bound("op-1"), mc.purpose(kind, context, after_a_failed_check=failed):
        api = client(sent)
        if stream:
            async with api.messages.stream(max_tokens=100, messages=messages, model=mc.default_model()) as s:
                async for _ in s:
                    pass
        else:
            await api.messages.create(max_tokens=100, messages=messages, model=mc.default_model())
    return sent[-1]


# -- how far each kind of work drops -----------------------------------------------------------------------------------


@pytest.mark.parametrize("tier, files, refused, model", [
    (NORMAL, ("backend/core/clock.py",), {HIGH}, MID), (SAFE, ("docs/a.md",), {HIGH}, MID),
    (SAFE, ("docs/a.md",), {HIGH, MID}, FAST), (SAFE, ("docs\\a.md",), {HIGH, MID}, FAST), (SAFE, ("tests/core/test_clock.py", "docs/a.md"), {HIGH, MID}, FAST),
    (NORMAL, ("backend/core/clock.py",), set(), HIGH)])
@pytest.mark.parametrize("stream", [False, True])
async def test_a_refused_step_goes_to_the_next_cheaper_model_its_risk_allows(monkeypatch, tier, files, refused, model, stream):
    Limit(monkeypatch, *refused)
    body = await step("plan", ctx(tier, files), stream=stream)
    assert body["model"] == model and body["output_config"] == {"effort": "high"}


@pytest.mark.parametrize("tier, files", [
    (NORMAL, ("backend/core/clock.py",)),                              # normal work never goes to the cheapest
    (SAFE, ("backend/core/clock.py",)),                                # a small code change is not a document
    (SAFE, ("docs/a.md", "backend/core/clock.py"))])                   # its riskiest file decides
async def test_code_never_goes_to_the_cheapest_model(monkeypatch, tier, files):
    limit = Limit(monkeypatch, HIGH, MID)
    with pytest.raises(BrainFault):
        await step("plan", ctx(tier, files))
    assert limit.asked == [HIGH, MID]


@pytest.mark.parametrize("tier, files", [
    (ASKS, ("docs/a.md",)), (RiskTier.BLOCKED, ("docs/a.md",)), (RiskTier.ORDER_2_GOVERNANCE, ("docs/a.md",)),
    (None, ("docs/a.md",)), ("safe_auto", ("docs/a.md",)), (SAFE, ()),
    (SAFE, ("backend/core/ouroboros/governance/risk_engine.py",)), (SAFE, ("unified_supervisor.py",)),
    (SAFE, ("tests/governance/test_metered_claude.py",)),              # a guard test, in a protected zone
    (SAFE, ("tests/ui/test_cockpit_privacy.py",)), (SAFE, ("tests\\core\\test_Security_scan.py",)),
    (SAFE, ("docs/a.md", "tests/core/test_token_store.py")), (SAFE, ("pytest.ini",)),
    (SAFE, ("tests/core/test_spend_pools.py",))])                      # only the protected zones know it guards something
async def test_what_needs_approval_or_is_not_known_or_guards_something_never_drops(limit, tier, files):
    with pytest.raises(BrainFault):
        await step("plan", ctx(tier, files))
    assert limit.asked == [HIGH]


async def test_the_risk_of_an_operation_only_rises(limit):
    with pytest.raises(BrainFault):
        await step("plan", ctx(ASKS))
    with pytest.raises(BrainFault):
        await step("plan", ctx(SAFE, ("docs/a.md",)))
    assert limit.asked == [HIGH, HIGH]


async def test_a_repair_of_a_file_outside_the_goal_takes_that_files_risk(limit):
    with live_preemption.bound("op-1"):
        mc.enter("repair", "g", ctx=ctx(SAFE, ("docs/a.md",)),
                 touched=SimpleNamespace(current_candidate_file_path="unified_supervisor.py"))
        assert cm._work["op-1"].risk is RiskTier.BLOCKED


async def test_a_risk_that_cannot_be_read_is_not_a_low_one(monkeypatch, limit):
    monkeypatch.setattr(cm.RiskEngine, "classify", lambda self, profile: 1 / 0)
    with pytest.raises(BrainFault):
        await step("plan", ctx(SAFE, ("docs/a.md",)))
    assert limit.asked == [HIGH]


async def test_outside_an_operation_and_for_a_person_nothing_drops(limit):
    with pytest.raises(BrainFault):
        with mc.purpose("plan", ctx()):
            await client([]).messages.create(max_tokens=9, messages=[{"role": "user", "content": "x"}], model=mc.default_model())
    with mc.asked_scope(True), pytest.raises(BrainFault):
        await step("plan", ctx())
    assert limit.asked == [HIGH, HIGH]


async def test_only_a_spending_limit_makes_a_step_cheaper(monkeypatch):
    asked = []

    async def reserve(provider, model, **more):
        asked.append(model)
        raise OSError("the ledger cannot be read")
    monkeypatch.setattr(sl, "reserve", reserve)
    with pytest.raises(BrainFault, match="ledger"):
        await step("plan", ctx())
    assert asked == [HIGH]


# -- one conversation, one model ---------------------------------------------------------------------------------------

TOOL = ({"role": "assistant", "content": "I read it"}, {"role": "user", "content": "go on"})


async def test_a_conversation_stays_with_the_model_it_began_with(monkeypatch):
    limit = Limit(monkeypatch, HIGH)
    await step("plan", ctx())
    limit.refused.clear()
    assert (await step("plan", turns=TOOL))["model"] == MID
    assert (await step("review", turns=TOOL))["model"] == HIGH          # another step's is its own
    assert (await step("plan"))["model"] == HIGH                       # a new one begins with the job's own model
    assert (await step("plan", turns=TOOL))["model"] == HIGH


async def test_a_conversation_under_way_is_never_handed_to_another_model(monkeypatch):
    limit = Limit(monkeypatch)
    await step("plan", ctx())
    limit.refused |= {HIGH}
    with pytest.raises(BrainFault):
        await step("plan", turns=TOOL)
    assert limit.asked == [HIGH, HIGH]


# -- one strike --------------------------------------------------------------------------------------------------------


async def test_after_one_failed_check_of_a_cheaper_models_work_nothing_drops_any_more(monkeypatch):
    limit = Limit(monkeypatch, HIGH)
    await step("plan", ctx())
    assert not cm.halted("op-1")
    monkeypatch.setattr(bd, "instead_of_ending", _noted(waited := []))
    limit.asked.clear()
    await step("repair", ctx(), failed=True)
    assert cm.halted("op-1") and limit.asked == [MID]                  # its own model, paid for
    with pytest.raises(BrainFault):
        await step("plan", ctx())
    assert limit.asked == [MID, HIGH] and len(waited) == 1


def _noted(kept):
    async def note(fault):
        kept.append(fault)
    return note


async def test_a_refusal_before_any_strike_leaves_as_it_always_did(monkeypatch, limit):
    monkeypatch.setattr(bd, "instead_of_ending", _noted(waited := []))
    with pytest.raises(BrainFault):
        await step("plan", ctx())
    assert waited == []


async def test_a_policy_that_breaks_while_a_job_runs_ends_the_dropping_and_nothing_else(monkeypatch):
    limit = Limit(monkeypatch, HIGH)
    monkeypatch.setattr(bd, "instead_of_ending", _noted(waited := []))
    await step("plan", ctx())
    changed(monkeypatch, allowed=None)
    limit.asked.clear()
    with pytest.raises(BrainFault):
        await step("plan", ctx())
    assert limit.asked == [HIGH] and waited == []


async def test_a_generation_that_repairs_is_the_failed_check(monkeypatch):
    Limit(monkeypatch, HIGH)
    await step("plan", ctx())
    with live_preemption.bound("op-1"):
        mc.enter("generate", "g", ctx=ctx())
        assert cm.failures("op-1") == 0
        mc.enter("repair", "g", ctx=ctx())
        assert cm.failures("op-1") == 1


async def test_a_failure_of_the_jobs_own_model_is_no_strike(monkeypatch):
    limit = Limit(monkeypatch)
    await step("plan", ctx())
    await step("repair", ctx(), failed=True)
    assert cm.failures("op-1") == 0
    limit.refused |= {HIGH}
    assert (await step("review", ctx()))["model"] == MID


async def test_a_cheaper_model_that_was_never_paid_for_did_nothing_that_can_fail(limit):
    with pytest.raises(BrainFault):
        await step("plan", ctx())
    with pytest.raises(BrainFault):
        await step("repair", ctx(), failed=True)
    assert cm.failures("op-1") == 0


async def test_the_policy_says_how_many_strikes(monkeypatch):
    changed(monkeypatch, max_failed_attempts_before_halt=2)
    Limit(monkeypatch, HIGH)
    for strikes in (1, 2):
        mc._repairs.clear()                                            # (its own count: a repair after a repair is escalated)
        await step("plan", ctx())
        await step("repair", ctx(), failed=True)
        assert (cm.failures("op-1"), cm.halted("op-1")) == (strikes, strikes == 2)


async def test_a_halted_step_waits_for_the_money_or_the_owner(monkeypatch):
    limit = Limit(monkeypatch, HIGH)
    monkeypatch.setattr(gs, "get_bound_bg_pool", lambda: SimpleNamespace(budget=bd.BudgetDesk(None)))
    monkeypatch.setattr(bd, "ledger_opening", _opens_at(5e9))
    await step("plan", ctx())
    limit.refused |= {MID}
    with pytest.raises(bd.WaitForBudget) as said:
        await step("repair", ctx(), failed=True)
    assert (said.value.job.resume_at, said.value.job.cheaper_failed, said.value.job.job) == (5e9, 1, "ouroboros:repair")


def _opens_at(at):
    from backend.core.spend_window import Opening

    async def opening(job, usd):
        return Opening(at, "share")
    return opening


@pytest.mark.parametrize("phase", ["APPLY", "VERIFY", "VISUAL_VERIFY"])
async def test_a_change_that_is_applied_already_is_not_left_waiting(monkeypatch, phase):
    limit = Limit(monkeypatch, HIGH)
    monkeypatch.setattr(bd, "instead_of_ending", _noted(waited := []))
    await step("plan", ctx())
    limit.refused |= {MID}
    with pytest.raises(BrainFault):
        await step("repair", ctx(phase=phase), failed=True)
    assert waited == []


async def test_the_owners_own_work_is_not_left_waiting_here(monkeypatch):
    limit = Limit(monkeypatch, HIGH)
    monkeypatch.setattr(bd, "instead_of_ending", _noted(waited := []))
    await step("plan", ctx())
    limit.refused |= {MID}
    with preemption.shielded("op-1"), pytest.raises(BrainFault):
        await step("repair", ctx(), failed=True)
    assert waited == []


async def test_the_strike_outlives_a_restart_and_ends_with_the_operation(monkeypatch):
    context = OperationContext.create(target_files=("a.py",), description="d", op_id="op-1")
    job = Waiting("op-1", "ouroboros:g", "claude", 0.4, 5e9, "share", cheaper_failed=1)
    await bd.BudgetDesk(None).park(context, job)
    cm._work.clear()
    after = bd.BudgetDesk(None, None)
    assert await after.load() == 1 and cm.halted("op-1")
    await after.over("op-1")
    assert not cm.halted("op-1") and cm._work == {}


def test_only_the_newest_operations_are_remembered(monkeypatch):
    monkeypatch.setattr(cm, "_KEPT", 2)
    for name in ("a", "b", "c"):
        with live_preemption.bound(name):
            cm.working_on(ctx())
    assert list(cm._work) == ["b", "c"]


# -- the policy --------------------------------------------------------------------------------------------------------


def changed(monkeypatch, **change):
    real, budget = policy_file.section, policy_file.section("budget")
    there = {**budget["downgrade"], **change}
    monkeypatch.setattr(policy_file, "section", lambda name: {"downgrade": there} if name == "budget" else real(name))


@pytest.mark.parametrize("change", [
    {"allowed": {"approval_required": ["tier_high", "tier_mid"]}}, {"allowed": {"safe_auto": ["tier_high", "tier_free"]}},
    {"allowed": {"safe_auto": []}}, {"allowed": {"safe_auto": "tier_high"}}, {"allowed": None},
    {"allowed": {"safe_auto": ["tier_high", "tier_high"]}}, {"safe_files": []}, {"safe_files": None}, {"safe_files": [""]},
    {"guard_words": None}, {"guard_words": [3]}, {"max_failed_attempts_before_halt": 0},
    {"max_failed_attempts_before_halt": True}, {"max_failed_attempts_before_halt": None}, {"max_failed_attempts_before_halt": 1.5}])
async def test_a_policy_that_does_not_hold_replaces_no_model(monkeypatch, limit, change):
    changed(monkeypatch, **change)
    assert cm.rule() is None
    with pytest.raises(BrainFault):
        await step("plan", ctx(SAFE, ("docs/a.md",)))
    assert limit.asked == [HIGH]


def test_the_shipped_policy_is_what_the_owner_approved():
    found = cm.rule()
    assert dict(found.ladders) == {SAFE: (HIGH, MID, FAST), NORMAL: (HIGH, MID)} and found.max_failed == 1
    prices = policy_file.section("paid_model_prices")["providers"]["claude"]["models"]
    assert all(name in prices for name in (HIGH, MID, FAST))


def test_the_engines_jobs_and_this_module_name_models_only_by_role():
    text = (Path(cm.__file__).parent / "brain_selection_policy.yaml").read_text(encoding="utf-8")
    jobs = text[text.index("    ouroboros: &ouroboros_base"):text.index("# The conversational brain's decision call")]
    assert "claude-" not in jobs and "claude-" not in open(cm.__file__, encoding="utf-8").read()


def test_the_steps_say_what_they_work_on():
    import inspect
    from backend.core.ouroboros.governance import interactive_repair, plan_generator, providers
    assert 'with _purpose("plan", ctx):' in inspect.getsource(plan_generator)
    assert 'purpose("micro_repair", after_a_failed_check=True)' in inspect.getsource(interactive_repair)
    assert "ctx=context, touched=repair_context)" in inspect.getsource(providers.ClaudeProvider.generate)
    assert OperationPhase.APPLY.name in cm._APPLIED and all(name in OperationPhase.__members__ for name in cm._APPLIED)
