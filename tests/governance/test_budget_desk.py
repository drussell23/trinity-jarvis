"""A job no lane can pay for waits instead of ending (``governance.budget_desk``): the real pool, the real
signed checkpoints and the real queue; only the money and the orchestrator are the test's."""
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.governance import budget_desk as bd, economic_admission as ea, fsm_checkpoint as ck
from backend.core.ouroboros.governance import live_preemption, preemption
from backend.core.ouroboros.governance.background_agent_pool import BackgroundAgentPool
from backend.core.ouroboros.governance.budget_wait import Waiting
from backend.core.ouroboros.governance.op_context import OperationContext
from backend.core.spend_window import Opening
from backend.core.voice_brain_lane import BrainFault, Wanted

HOUR = 3600.0


class Money:
    def __init__(self):
        self.now, self.opens_at, self.limit = 1000.0, 1000.0 + HOUR, "hour"

    async def opening(self, job, usd):
        return Opening(self.opens_at if self.opens_at is None else max(self.now, self.opens_at), self.limit)


@pytest.fixture(autouse=True)
def saved(tmp_path, monkeypatch):
    folder = tmp_path / "checkpoints"
    folder.mkdir()
    monkeypatch.setattr(ck, "checkpoint_dir", lambda base_dir=None: str(folder))
    preemption.reset_preemptions()
    yield folder
    preemption.reset_preemptions()


@pytest.fixture
def money():
    return Money()


def fault(usd=0.4, provider="claude", task="ouroboros:g1"):
    return BrainFault("spend_cap", "over", wanted=Wanted(provider, "m", "ouroboros:generate", task, usd))


def context(name="op-1"):
    return OperationContext.create(target_files=("a.py",), description=f"improve {name}", op_id=name)


def waiting(name="op-1", at=1000.0 + HOUR):
    return Waiting(name, "ouroboros:g1", "claude", 0.4, at, "hour", False, "ouroboros:generate")


def files(folder):
    return sorted(p.stem for p in folder.glob("*.json"))


async def until(true, seconds=5.0):
    async def look():
        while not true():
            await asyncio.sleep(0)
    await asyncio.wait_for(look(), seconds)


class Orchestrator:
    """Refused for money until *paid*; then it completes."""

    def __init__(self):
        self.paid, self.ran, self.exc = False, [], None

    async def run(self, ctx):
        self.ran.append(ctx.op_id)
        if not self.paid:
            raise self.exc or bd.WaitForBudget(waiting(ctx.op_id))
        return SimpleNamespace(op_id=ctx.op_id)


@pytest.fixture
async def pool(money, monkeypatch):
    monkeypatch.setattr(bd, "ledger_opening", money.opening)
    monkeypatch.setattr(bd, "wall_clock", lambda: money.now)
    made = BackgroundAgentPool(Orchestrator(), pool_size=1, queue_size=8)
    await made.start()
    yield made
    await made.stop()


def status(pool):
    return [op.status for op in pool.list_all()]


# -- the pool ----------------------------------------------------------------------------------------------------
async def test_a_refused_job_waits_and_frees_its_worker_then_runs_again_when_the_money_is_there(pool, money, saved):
    orch = pool._orchestrator
    await pool.submit(context())
    await until(lambda: pool.budget.queue.waiting())
    assert status(pool) == ["waiting_for_budget"] and files(saved) == ["op-1"]
    await pool.budget.queue.look()
    assert orch.ran == ["op-1"]                                         # not before its time
    orch.paid, money.now = True, money.now + HOUR
    pool.budget.queue.changed()
    await until(lambda: "completed" in status(pool) and not pool.budget.queue.waiting() and not files(saved))
    assert orch.ran == ["op-1", "op-1"]
    assert pool.budget.queue.expected() == {}                           # it ended: nothing is held for it


async def test_what_waits_is_neither_failed_nor_forgotten_by_the_pool(pool):
    await pool.submit(context())
    await until(lambda: pool.budget.queue.waiting())
    [op] = pool.list_all()
    assert not op.is_terminal and pool.health()["failed_count"] == 0


async def test_a_waiting_job_can_be_cancelled_and_its_file_goes(pool, saved, monkeypatch):
    ended = []

    async def withdraw(job_id):
        ended.append(job_id)
    monkeypatch.setattr(bd.spend_ledger, "withdraw", withdraw)
    pool_id = await pool.submit(context())
    await until(lambda: pool.budget.queue.waiting())
    assert await pool.cancel(pool_id) is True
    assert pool.budget.queue.waiting() == [] and files(saved) == [] and status(pool) == ["cancelled"]
    assert ended == ["ouroboros:g1"]                                    # a yes given to it ends with it
    assert await pool.cancel(pool_id) is False


async def test_a_job_that_cannot_be_saved_waits_all_the_same(pool, monkeypatch, caplog):
    monkeypatch.setattr(ck, "write_checkpoint", lambda cp, base_dir=None: None)
    await pool.submit(context())
    await until(lambda: pool.budget.queue.waiting())
    assert "a restart would forget it" in caplog.text


async def test_a_job_released_while_the_pool_is_full_keeps_its_place_and_its_file(pool, money, saved, monkeypatch):
    await pool.submit(context())
    await until(lambda: pool.budget.queue.waiting())

    async def full(_ctx):
        raise RuntimeError("full")
    monkeypatch.setattr(pool, "resubmit_resurrected", full)
    money.now += HOUR
    await pool.budget.queue.look()
    assert len(pool.budget.queue.waiting()) == 1 and files(saved) == ["op-1"]


async def test_a_job_refused_again_and_again_as_it_is_let_go_still_runs_in_the_end(pool, money, saved):
    orch, money.opens_at = pool._orchestrator, money.now                  # it opens at once, every time
    run = orch.run

    async def third_time(ctx):
        orch.paid = len(orch.ran) >= 2
        return await run(ctx)
    orch.run = third_time
    await pool.submit(context())
    await until(lambda: "completed" in status(pool) and not pool.budget.queue.waiting() and not files(saved))
    assert orch.ran == ["op-1"] * 3


async def test_a_job_refused_while_it_is_handed_back_keeps_its_new_place_and_its_new_file(money, monkeypatch, saved):
    tries = []

    async def refused_at_once(ctx):
        tries.append(ctx.op_id)
        if len(tries) == 1:
            assert await one.park(ctx, waiting(at=money.now + HOUR)) is True
            money.opens_at = money.now + HOUR
    one = desk(money, monkeypatch, resubmit=refused_at_once)
    await one.park(context(), waiting())
    money.now += HOUR
    await one.queue.look()
    assert [j.op_id for j in one.queue.waiting()] == ["op-1"] and files(saved) == ["op-1"] and one.queue.expected() == {}
    money.now += HOUR
    await one.queue.look()
    assert tries == ["op-1", "op-1"] and one.queue.waiting() == [] and files(saved) == [] and one._contexts == {}


async def test_a_job_refused_while_its_old_file_is_removed_has_its_new_one_afterwards(money, monkeypatch, saved):
    loop, parked, late = asyncio.get_running_loop(), threading.Event(), []
    remove, write = ck.mark_resumed, ck.write_checkpoint

    def slow_remove(op_id, **more):
        loop.call_soon_threadsafe(lambda: late.append(asyncio.ensure_future(one.park(context(), waiting()))))
        parked.wait(0.3)                                                  # a new file written now would be removed
        return remove(op_id, **more)

    def noted_write(cp, **more):
        done = write(cp, **more)
        parked.set()
        return done

    async def resubmit(_ctx):
        monkeypatch.setattr(ck, "write_checkpoint", noted_write)
    one = desk(money, monkeypatch, resubmit=resubmit)
    await one.park(context(), waiting())
    monkeypatch.setattr(ck, "mark_resumed", slow_remove)
    money.now += HOUR
    await one.queue.look()
    await asyncio.gather(*late)
    assert len(late) == 1 and files(saved) == ["op-1"] and [j.op_id for j in one.queue.waiting()] == ["op-1"]


async def test_stopping_the_pool_leaves_the_waiting_job_on_disk(pool, saved):
    await pool.submit(context())
    await until(lambda: pool.budget.queue.waiting())
    await pool.stop()
    assert files(saved) == ["op-1"] and pool.budget.running is False


async def test_a_job_the_full_line_turns_away_leaves_no_file_and_no_trace(money, monkeypatch, saved):
    full = desk(money, monkeypatch)
    monkeypatch.setattr(bd, "max_waiting", lambda: 0)
    assert await full.park(context(), waiting()) is False
    assert files(saved) == [] and full._contexts == {} and full.may_wait("op-1") is False


async def test_a_job_is_on_disk_before_it_stands_in_the_line(money, monkeypatch, saved):
    first, seen = desk(money, monkeypatch), []
    add = first.queue.add
    monkeypatch.setattr(first.queue, "add", lambda job: seen.append(files(saved)) or add(job))
    await first.park(context(), waiting())
    assert seen == [["op-1"]]


# -- after a restart -----------------------------------------------------------------------------------------------
def desk(money, monkeypatch, resume_saved=None, resubmit=None):
    monkeypatch.setattr(bd, "ledger_opening", money.opening)
    monkeypatch.setattr(bd, "wall_clock", lambda: money.now)
    return bd.BudgetDesk(resubmit, resume_saved)


async def test_a_restart_finds_the_waiting_job_and_resumes_it_only_when_it_can_be_paid_for(money, monkeypatch, saved):
    assert await desk(money, monkeypatch).park(context(), waiting()) is True
    resumed = []

    async def resume_saved(op_id):
        resumed.append(op_id)
        ck.mark_resumed(op_id)
    after = desk(money, monkeypatch, resume_saved)
    assert await after.load() == 1
    [job] = after.queue.waiting()
    assert (job.job_id, job.est_usd, job.resume_at, job.reason, job.job) == (
        "ouroboros:g1", 0.4, 1000.0 + HOUR, "hour", "ouroboros:generate")
    await after.queue.look()
    assert resumed == []
    money.now += HOUR
    await after.queue.look()
    assert resumed == ["op-1"] and after.queue.waiting() == [] and files(saved) == []


async def test_a_saved_job_the_router_did_not_take_keeps_waiting(money, monkeypatch, saved):
    await desk(money, monkeypatch).park(context(), waiting())

    async def not_ready(_op_id):
        return None
    after = desk(money, monkeypatch, not_ready)
    await after.load()
    money.now += HOUR
    await after.queue.look()
    assert len(after.queue.waiting()) == 1 and files(saved) == ["op-1"]


async def test_a_saved_job_refused_as_the_intake_takes_it_waits_as_a_job_of_this_process(money, monkeypatch, saved):
    await desk(money, monkeypatch).park(context(), waiting())
    ran = []

    async def taken_and_refused(op_id):
        ck.mark_resumed(op_id)
        assert await after.park(context(), waiting(at=money.now + HOUR)) is True
        money.opens_at = money.now + HOUR

    async def resubmit(ctx):
        ran.append(ctx.op_id)
    after = desk(money, monkeypatch, taken_and_refused, resubmit)
    await after.load()
    money.now += HOUR
    assert await after.queue.look() is None                               # nothing went wrong: no early retry
    assert len(after.queue.waiting()) == 1 and files(saved) == ["op-1"] and after._saved == {}
    money.now += HOUR
    await after.queue.look()
    assert ran == ["op-1"] and after.queue.waiting() == [] and files(saved) == []


async def test_a_resumed_job_is_counted_under_the_id_it_comes_back_with(money, monkeypatch):
    await desk(money, monkeypatch).park(context(), waiting())
    [cp] = ck.waiting_ones(ck.list_pending())
    cp.trace_lineage = {"origin_goal_id": "goal-op"}
    ck.write_checkpoint(cp)

    async def resume_saved(op_id):
        ck.mark_resumed(op_id)
    after = desk(money, monkeypatch, resume_saved)
    await after.load()
    money.now += HOUR
    await after.queue.look()
    assert after.queue.expected() == {"goal-op": 0.4}
    after.ended("goal-op")
    assert after.queue.expected() == {}


async def test_what_the_boot_resumes_at_once_leaves_the_waiting_ones_alone(money, monkeypatch):
    await desk(money, monkeypatch).park(context("op-w"), waiting("op-w"))
    ck.write_checkpoint(ck.capture_from_context(context("op-s"), phase="GENERATE"))
    pending = ck.list_pending()
    assert [c.op_id for c in ck.due(pending)] == ["op-s"]
    assert [c.op_id for c in ck.due(pending, "op-w")] == ["op-w"]


def test_a_waiting_checkpoint_grows_old_only_after_its_time(monkeypatch):
    cp = ck.capture_from_context(context(), phase="GENERATE")
    monkeypatch.setattr(ck, "_checkpoint_ttl_s", lambda: 100.0)
    now = ck.time.time()
    cp.created_at, cp.waiting = now - 500, {"resume_at": now + 1000}
    ck.write_checkpoint(cp)
    assert len(ck.list_pending()) == 1
    cp.waiting = {"resume_at": now - 200}
    ck.write_checkpoint(cp)
    assert ck.list_pending() == []


async def test_a_saved_job_that_does_not_read_is_left_out_and_the_rest_load(money, monkeypatch):
    first = desk(money, monkeypatch)
    await first.park(context("op-a"), waiting("op-a"))
    await first.park(context("op-b"), waiting("op-b"))
    bad = next(c for c in ck.list_pending() if c.op_id == "op-a")
    bad.waiting = {**bad.waiting, "est_usd": "lots"}
    ck.write_checkpoint(bad)
    after = desk(money, monkeypatch)
    assert await after.load() == 1 and [j.op_id for j in after.queue.waiting()] == ["op-b"]


# -- whether to wait -----------------------------------------------------------------------------------------------
async def ask(pool, exc, op="op-1"):
    with live_preemption.bound(op):
        return await bd.instead_of_ending(exc)


async def test_a_refusal_for_money_becomes_a_wait_that_says_until_when(pool):
    with pytest.raises(bd.WaitForBudget) as said:
        await ask(pool, fault())
    job = said.value.job
    assert (job.op_id, job.job_id, job.provider, job.est_usd, job.resume_at, job.reason, job.job) == (
        "op-1", "ouroboros:g1", "claude", 0.4, 1000.0 + HOUR, "hour", "ouroboros:generate")
    assert isinstance(said.value, preemption.OperationPreemptedError)


async def test_of_two_refused_lanes_the_one_that_opens_first_is_waited_for(pool, monkeypatch):
    async def opening(job, usd):
        return Opening(5000.0 if job.provider == "claude" else 2000.0, "day")
    monkeypatch.setattr(bd, "ledger_opening", opening)
    both = ea.refused(fault(provider="doubleword"), *ea.refusals_of(fault()))
    with pytest.raises(bd.WaitForBudget) as said:
        await ask(pool, both)
    assert (said.value.job.provider, said.value.job.resume_at) == ("doubleword", 2000.0)


@pytest.mark.parametrize("exc", [
    BrainFault("task_budget_exhausted", "used up"), BrainFault("server", "500"), ValueError("a bug"),
    BrainFault("spend_cap", "without its amount")])
async def test_nothing_else_waits(pool, exc):
    assert await ask(pool, exc) is None


async def test_a_job_whose_own_budget_is_also_used_up_does_not_wait(pool):
    both = ea.refused(fault(), *ea.refusals_of(BrainFault("task_budget_exhausted", "used up")))
    assert await ask(pool, both) is None


async def test_a_limit_that_neither_waiting_nor_a_yes_can_help_ends_the_job_as_before(pool, money, monkeypatch):
    monkeypatch.setattr(bd.spend_ask, "max_pending", lambda: 0)          # nobody may be asked
    money.opens_at = None
    assert await ask(pool, fault()) is None


async def test_a_ledger_that_cannot_answer_ends_the_job_as_before(pool, monkeypatch):
    async def broken(_job, _usd):
        raise OSError("disk")
    monkeypatch.setattr(bd, "ledger_opening", broken)
    assert await ask(pool, fault()) is None


async def test_work_outside_the_pool_does_not_wait(pool):
    assert await bd.instead_of_ending(fault()) is None


async def test_without_a_pool_nothing_waits():
    with live_preemption.bound("op-1"):
        assert await bd.instead_of_ending(fault()) is None


async def test_no_more_jobs_wait_than_the_policy_allows(pool, monkeypatch):
    monkeypatch.setattr(bd, "max_waiting", lambda: 1)
    with pytest.raises(bd.WaitForBudget):
        await ask(pool, fault())
    assert await ask(pool, fault(), op="op-2") is None                   # the first is on its way to the line
    with pytest.raises(bd.WaitForBudget):
        await ask(pool, fault())                                         # it holds its own place


async def test_a_job_that_keeps_being_refused_stops_waiting_after_the_policys_count(pool, money, monkeypatch, saved):
    monkeypatch.setattr(bd, "max_waits_per_job", lambda: 2)
    pool._orchestrator.exc = None
    for _ in range(2):
        with pytest.raises(bd.WaitForBudget) as said:
            await ask(pool, fault())
        assert await pool.budget.park(context(), said.value.job)
    assert await ask(pool, fault()) is None
    pool.budget.ended("op-1")
    with pytest.raises(bd.WaitForBudget):
        await ask(pool, fault())                                         # over: a new run counts anew


async def test_the_count_survives_a_restart(money, monkeypatch, saved):
    monkeypatch.setattr(bd, "max_waits_per_job", lambda: 1)
    await desk(money, monkeypatch).park(context(), waiting())
    after = desk(money, monkeypatch)
    await after.load()
    assert after.may_wait("op-1") is False


async def test_whose_job_it_is_travels_with_it(pool):
    from backend.core.ouroboros.governance import metered_claude
    with metered_claude.asked_scope(True), pytest.raises(bd.WaitForBudget) as said:
        await ask(pool, fault())
    assert said.value.job.asked_by_a_person is True


# -- what the refused call asked for -------------------------------------------------------------------------------
def test_the_refusal_carries_what_the_call_asked_for():
    [r] = ea.refusals_of(fault())
    assert (r.verdict, r.provider, r.model, r.needed_usd, r.task_id, r.job) == (
        ea.DAILY_CAP_REACHED, "claude", "m", 0.4, "ouroboros:g1", "ouroboros:generate")


async def test_a_call_that_is_held_is_counted_by_the_ledger_from_then_on(pool):
    pool.budget.queue._let_go["op-1"] = 0.4
    with live_preemption.bound("op-1"):
        bd.held()
    assert pool.budget.queue.expected() == {}


# -- the desk's own life -------------------------------------------------------------------------------------------
async def test_starting_twice_serves_one_line_and_a_policy_change_looks_at_it_until_it_stops(money, monkeypatch):
    from backend.core import policy_file
    policy_file.reset_for_tests()
    one, looked = desk(money, monkeypatch), []
    monkeypatch.setattr(one.queue, "changed", lambda: looked.append(1))
    one.start()
    serving = one._task
    one.start()
    assert one._task is serving
    policy_file.tell_changed()
    assert looked == [1]
    await one.stop()
    policy_file.tell_changed()
    assert looked == [1] and serving.done()


async def test_a_job_let_go_gives_its_place_in_the_line_to_the_next(money, monkeypatch):
    async def resubmit(_ctx):
        return "bgop"
    one = desk(money, monkeypatch, resubmit=resubmit)
    monkeypatch.setattr(bd, "max_waiting", lambda: 1)
    one.expect("op-1")
    await one.park(context(), waiting())
    assert one.may_wait("op-2") is False
    money.now += HOUR
    await one.queue.look()
    assert one.may_wait("op-2") is True


async def test_cancelling_a_job_of_an_earlier_process_removes_its_own_file(money, monkeypatch, saved):
    await desk(money, monkeypatch).park(context(), waiting())
    [cp] = ck.list_pending()
    cp.trace_lineage = {"origin_goal_id": "goal-op"}
    ck.write_checkpoint(cp)

    async def withdraw(_job_id):
        return 0
    monkeypatch.setattr(bd.spend_ledger, "withdraw", withdraw)
    after = desk(money, monkeypatch)
    await after.load()
    assert await after.cancel("goal-op") is True and files(saved) == []


async def test_a_halted_session_does_not_wait(pool):
    halted = ea.EconomicAdmissionRefused((ea.Refusal(ea.SPEND_HALTED), *ea.refusals_of(fault())))
    assert await ask(pool, halted) is None


async def test_a_job_cancelled_before_a_worker_takes_it_is_expected_to_spend_nothing(pool):
    pool.pause(reason="test")
    pool_id = await pool.submit(context())
    pool.budget.queue._let_go["op-1"] = 0.4
    assert await pool.cancel(pool_id) is True
    assert pool.budget.queue.expected() == {}


async def test_a_job_the_line_has_no_place_for_fails_and_says_why(pool, monkeypatch):
    monkeypatch.setattr(bd, "max_waiting", lambda: 0)
    await pool.submit(context())
    await until(lambda: pool.health()["failed_count"])
    [op] = pool.list_all()
    assert op.status == "failed" and "too many jobs wait" in op.error
