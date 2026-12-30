"""Waiting for money, through the real parts: the ledger's own refusal of a real metered call, GENERATE's own
ending, and the intake's own resume of one saved job. Nothing reaches a provider."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from backend.core import policy_file, spend_ledger as sl, spend_pools, voice_brain_lane as lane
from backend.core.ouroboros.governance import (
    _governance_state, budget_desk as bd, fsm_checkpoint as ck, live_preemption, metered_claude as mc)
from backend.core.ouroboros.governance.governed_loop_service import GovernedLoopService
from backend.core.ouroboros.governance.intake.unified_intake_router import UnifiedIntakeRouter
from backend.core.ouroboros.governance.ledger import LedgerEntry, OperationLedger, OperationState
from backend.core.ouroboros.governance.phase_runners.generate_runner import GENERATERunner
from tests.governance.phase_runner.test_generate_runner_parity import _generate_ctx, _orch
from tests.governance.test_live_preemption import ask_claude, ledger  # noqa: F401
from tests.governance.test_ledger_states_exist import _Raises
from tests.governance.test_metered_claude import Wire, client_on

NOON = datetime(2026, 12, 15, 20, tzinfo=timezone.utc).timestamp()             # noon Pacific
MIDNIGHT = datetime(2026, 12, 16, 8, tzinfo=timezone.utc).timestamp()          # the next Pacific day
TABLE = {"per_day_usd": 5.0, "per_hour_usd": 4.0, "per_op_usd": 1.0, "per_month_usd": {"soft": 40.0, "hard": 50.0},
         "owner_direct_reserve_usd": 2.0, "grant": {"drift_factor": 1.5, "ttl_s": 7200}, "day_zone": "America/Los_Angeles",
         "wait": {"max_waiting_jobs": 4, "longest_sleep_s": 60, "retry_s": 5, "max_waits_per_job": 3}}
POOLS = {"default": "live", "provider_daily_cap_usd": 100.0,
         "pools": {"live": {}, "engine": {"jobs": ["ouroboros"], "daily_cap_usd": 2.0, "keeps_for_live_usd": 2.0,
                                          "task_profile": "ouroboros_goal"}}}


@pytest.fixture
def desk(ledger, monkeypatch, tmp_path):  # noqa: F811
    tables, real = {"allowance": TABLE, "spend_pools": POOLS}, policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: tables[name] if name in tables else real(name))
    monkeypatch.setattr(sl.time, "time", lambda: NOON)
    monkeypatch.setenv("JARVIS_CHECKPOINT_DIR", str(tmp_path / "ck" / "checkpoints"))
    monkeypatch.delenv("JARVIS_FSM_RESUME_ENABLED", raising=False)
    from backend.core import spend_allowance
    spend_allowance.reset_for_tests()
    spend_pools.reset_for_tests()

    async def resubmit(_ctx):
        return "bgop"
    made = bd.BudgetDesk(resubmit)
    pool = SimpleNamespace(budget=made, queue_depth=lambda: 0, is_resumed_dispatch=lambda _op: False)
    monkeypatch.setattr(_governance_state, "get_bound_bg_pool", lambda: pool)
    yield made
    spend_allowance.reset_for_tests()


async def refused_call():
    """The engine's share of the day is used by other jobs; then one real metered call for goal g1."""
    for i in range(4):
        hold = await sl.reserve("claude", "m", job="ouroboros:generate", usd=0.5,
                                task=sl.TaskCaps(f"ouroboros:other{i}", 9.0, 9.0, 99, scope="ouroboros_goal"))
        await sl.settle(hold, 0.5)
    wire, token = Wire(), mc.goal_var.set("g1")
    try:
        with mc.purpose("generate"), pytest.raises(lane.BrainFault) as said:
            await ask_claude(client_on(wire))
    finally:
        mc.goal_var.reset(token)
    assert said.value.kind == "spend_cap" and wire.requests == []
    return said.value


async def test_the_ledgers_refusal_says_what_was_asked_and_the_job_waits_for_midnight(desk):
    fault = await refused_call()
    assert (fault.wanted.provider, fault.wanted.task_id) == ("claude", "ouroboros:g1") and fault.wanted.usd > 0
    with live_preemption.bound("op-1"), pytest.raises(bd.WaitForBudget) as wait:
        await bd.instead_of_ending(fault)
    job = wait.value.job
    assert (job.resume_at, job.reason, job.job_id) == (MIDNIGHT, "share", "ouroboros:g1")
    assert job.job.startswith("ouroboros:") and job.est_usd == fault.wanted.usd


async def test_a_job_that_used_its_own_dollar_does_not_wait_for_midnight(desk):
    """Its frame is what the ledger is asked about: no day gives this job more than its own limit."""
    task = sl.TaskCaps("ouroboros:g1", 9.0, 9.0, 99, scope="ouroboros_goal")
    await sl.settle(await sl.reserve("claude", "m", job="ouroboros:generate", usd=0.9, task=task), 0.9)
    wanted = lane.Wanted("claude", "m", "ouroboros:generate", "ouroboros:g1", 0.4)
    with live_preemption.bound("op-1"):
        assert await bd.instead_of_ending(lane.BrainFault("spend_cap", "over", wanted=wanted)) is None


async def test_a_held_call_tells_the_desk(desk):
    desk.queue._let_go["op-1"] = 0.4
    with live_preemption.bound("op-1"):
        await ask_claude(client_on(Wire()))
    assert desk.queue.expected() == {}


async def test_generate_records_the_wait_and_leaves_without_an_ending(desk, tmp_path):
    fault = await refused_call()
    orch, kept = _orch(tmp_path, generator=_Raises(fault)), []

    async def record(ctx, state, data, entry_id=None):
        kept.append((state, data, entry_id))
    orch._record_ledger = record
    ctx = _generate_ctx(tmp_path)
    with live_preemption.bound(ctx.op_id), pytest.raises(bd.WaitForBudget):
        await GENERATERunner(orch, None, None).run(ctx)
    [(state, data, entry_id)] = kept
    assert state is OperationState.WAITING_FOR_BUDGET and entry_id
    assert data == {"reason": "share", "resume_at": MIDNIGHT, "est_usd": fault.wanted.usd}


async def test_generate_ends_as_before_when_nothing_can_wait(desk, tmp_path, monkeypatch):
    fault = await refused_call()
    monkeypatch.setattr(_governance_state, "get_bound_bg_pool", lambda: None)
    orch = _orch(tmp_path, generator=_Raises(fault))
    result = await GENERATERunner(orch, None, None).run(_generate_ctx(tmp_path))
    assert result.status == "fail" and orch.ledger_records[-1][1] is OperationState.FAILED
    assert result.reason.startswith("economic_admission:daily_cap_reached")


async def test_a_second_wait_of_the_same_job_is_recorded_too(tmp_path):
    from backend.core.ouroboros.governance.orchestrator import GovernedOrchestrator
    ledger_ = OperationLedger(tmp_path / "ops")
    orch = SimpleNamespace(_stack=SimpleNamespace(ledger=ledger_))
    for entry in ("wait:1", "wait:2"):
        await GovernedOrchestrator._record_ledger(orch, SimpleNamespace(op_id="op-1"), OperationState.WAITING_FOR_BUDGET,
                                                  {"resume_at": 1.0}, entry_id=entry)
    history = await ledger_.get_history("op-1")
    assert [(e.state, e.entry_id) for e in history] == [(OperationState.WAITING_FOR_BUDGET, "wait:1"),
                                                       (OperationState.WAITING_FOR_BUDGET, "wait:2")]
    assert isinstance(history[0], LedgerEntry)


# -- the intake ----------------------------------------------------------------------------------------------------
@pytest.fixture
def router(monkeypatch):
    monkeypatch.setattr(ck, "restore_workspace_stashes", lambda pending: 0)
    seen = []

    async def ingest(envelope):
        seen.append(envelope.evidence["resumed_op_id"])
        return "enqueued"

    async def nothing_refused(_cp):
        return ""
    made = SimpleNamespace(ingest=ingest, _resume_refusal=nothing_refused, seen=seen)
    made._hydrate_fsm_checkpoints = lambda only="": UnifiedIntakeRouter._hydrate_fsm_checkpoints(made, only)
    made.resume_waiting = lambda op_id: UnifiedIntakeRouter.resume_waiting(made, op_id)
    return made


def save(name, **waiting):
    ctx = SimpleNamespace(op_id=name, description=name, target_files=("a.py",), phase="GENERATE")
    cp = ck.capture_from_context(ctx, phase="GENERATE")
    cp.waiting = waiting
    assert ck.write_checkpoint(cp)


async def test_boot_resumes_the_suspended_and_leaves_the_waiting_until_it_is_asked_for(desk, router):
    save("op-s")
    save("op-w", resume_at=MIDNIGHT)
    await router._hydrate_fsm_checkpoints()
    assert router.seen == ["op-s"] and [c.op_id for c in ck.list_pending()] == ["op-w"]
    await GovernedLoopService._resume_waiting_op(SimpleNamespace(_intake_router=router), "op-w")
    assert router.seen == ["op-s", "op-w"] and ck.list_pending() == []


async def test_before_the_intake_is_up_a_waiting_job_is_not_taken(desk):
    with pytest.raises(RuntimeError, match="not up yet"):
        await GovernedLoopService._resume_waiting_op(SimpleNamespace(), "op-w")


async def test_resuming_switched_off_leaves_them_all_on_disk(desk, router, monkeypatch):
    save("op-w", resume_at=MIDNIGHT)
    monkeypatch.setenv("JARVIS_FSM_RESUME_ENABLED", "off")
    loaded = []
    desk._resume_saved, desk.load = router.resume_waiting, lambda: loaded.append(1) or asyncio.sleep(0)
    desk.start()
    for _ in range(5):
        await asyncio.sleep(0)
    await desk.stop()
    await router.resume_waiting("op-w")
    assert loaded == [] and router.seen == [] and len(ck.list_pending()) == 1


async def test_the_desk_loads_what_waits_when_it_starts(desk, router):
    save("op-w", op_id="op-w", job_id="ouroboros:g1", provider="claude", est_usd=0.4, resume_at=MIDNIGHT, reason="day",
         asked_by_a_person=False, job="ouroboros:generate", waits=1)
    desk._resume_saved = router.resume_waiting
    desk.start()

    async def loaded():
        while not desk.queue.waiting():
            await asyncio.sleep(0)
    await asyncio.wait_for(loaded(), 5)
    await desk.stop()
    assert [j.op_id for j in desk.queue.waiting()] == ["op-w"] and not desk.running
