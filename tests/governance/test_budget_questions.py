"""The owner is asked about a job O+V's own share cannot pay for, and the answer is carried out: the real pool,
spend ledger, checkpoints, command plane and cockpit socket, under the shipped policy. Only the clock and the
paid work are the test's."""
from __future__ import annotations

import asyncio
import json
import shutil
import tempfile
from pathlib import Path

import pytest

from backend.core import spend_ask as sk, spend_ledger as sl
from backend.core.ouroboros.battle_test import cockpit_attach as ca
from backend.core.ouroboros.battle_test.harness import BattleTestHarness
from backend.core.ouroboros.governance import _governance_state as gs, budget_ask_repl as repl, budget_desk as bd
from backend.core.ouroboros.governance import fsm_checkpoint as ck, goal_reconciliation_ledger as goals
from backend.core.ouroboros.governance import live_preemption, op_events, preemption
from backend.core.ouroboros.governance.background_agent_pool import BackgroundAgentPool
from backend.core.ouroboros.governance.budget_wait import Waiting
from backend.core.ouroboros.governance.op_context import OperationContext
from backend.core.ouroboros.ui import cockpit_live
from backend.core.voice_brain_lane import BrainFault, Wanted

HOUR = 3600.0
NOON = 1797364800.0                                      # Tue 2026-12-15, noon in Los Angeles
MIDNIGHT = NOON + 12 * HOUR
OV = "ouroboros:generation"


def frame(goal):
    return sl.TaskCaps(f"ouroboros:{goal}", 50.0, 50.0, 400, scope="ouroboros_goal")


class Work:
    """An orchestrator whose one paid call goes through the real ledger."""

    def __init__(self):
        self.usd, self.done, self.asked = 0.4, [], {}

    async def run(self, ctx):
        goal, usd = "g-" + ctx.op_id, self.asked.get(ctx.op_id, self.usd)
        with live_preemption.bound(ctx.op_id):
            try:
                hold = await sl.reserve("claude", "m", job=OV, usd=usd, task=frame(goal))
            except sl.BudgetExhausted:
                await bd.instead_of_ending(BrainFault("spend_cap", "over", wanted=Wanted(
                    "claude", "m", OV, f"ouroboros:{goal}", usd)))
                raise
        await sl.settle(hold, usd)
        self.done.append(ctx.op_id)
        return ctx


@pytest.fixture
def clock(monkeypatch):
    now = {"at": NOON - 3 * HOUR}
    monkeypatch.setattr(sl.time, "time", lambda: now["at"])
    monkeypatch.setattr(bd, "wall_clock", lambda: now["at"])
    return now


@pytest.fixture
async def pool(tmp_path, monkeypatch, clock):
    folder = tmp_path / "checkpoints"
    folder.mkdir()
    monkeypatch.setattr(ck, "checkpoint_dir", lambda base_dir=None: str(folder))
    monkeypatch.setattr(sl, "ledger_path", lambda: tmp_path / "spend" / "ledger.db")
    preemption.reset_preemptions()
    for i in range(4):                                   # O+V's own $2.00 of the day is used, an hour apart
        clock["at"] = NOON - (6 - i) * HOUR
        await sl.settle(await sl.reserve("claude", "m", job=OV, usd=0.49, task=frame(f"before{i}")), 0.49)
    clock["at"] = NOON
    made = BackgroundAgentPool(Work(), pool_size=1, queue_size=8)
    monkeypatch.setattr(gs, "get_bound_bg_pool", lambda: made)
    made.folder, made.work = folder, made._orchestrator
    await made.start()
    yield made
    await made.stop()
    await sl.close_ledger()


def context(name="op-1", **more):
    return OperationContext.create(target_files=("a.py",), description=f"improve  {name}\nnow", op_id=name, **more)


async def until(true, seconds=3.0):
    async def look():
        while not true():
            await asyncio.sleep(0.005)
    await asyncio.wait_for(look(), seconds)


async def asked(pool, count=1, *ops):
    """Submit *ops* and wait until *count* questions stand."""
    heard = []
    stop = bd.on_question(heard.append)
    for op in ops or ("op-1",):
        await pool.submit(context(op))
    await until(lambda: len(heard) >= count)
    stop()
    return heard


def files(pool):
    return sorted(p.stem for p in pool.folder.glob("*.json"))


async def state(ask_id):
    every = await sl.asks(sk.PENDING, sk.APPROVED, sk.WAITING, sk.DROPPED, sk.EXPIRED)
    return next(a.state for a in every if a.ask_id == ask_id)


# -- the answers -------------------------------------------------------------------------------------------------


async def test_a_yes_runs_the_job_from_the_reserve_and_its_grant_ends_with_it(pool):
    [ask] = await asked(pool)
    assert (ask.say, ask.quoted_usd, ask.resume_at, pool.work.done) == ("improve op-1 now", 0.4, MIDNIGHT, [])
    said = await repl.dispatch(f"/budget yes {ask.ask_id}", now=NOON)
    assert said.ok and "may use up to $0.60 of your reserve within 24h" in said.text
    await until(lambda: pool.list_all()[-1].status == "completed" and pool.budget._jobs == {})
    assert pool.work.done == ["op-1"] and await sl.granted_spend(ask.grant_id) == pytest.approx(0.4)
    assert await sl.withdraw(ask.job_id) == 0 and files(pool) == []


async def test_a_yes_after_the_job_went_on_by_itself_changes_nothing(pool, clock):
    [ask] = await asked(pool)
    clock["at"] = MIDNIGHT + 1
    pool.budget.queue.changed()
    await until(lambda: pool.work.done == ["op-1"])
    late = await repl.dispatch(f"/budget yes {ask.ask_id}")
    assert "needs no answer any more" in late.text and await sl.granted_spend(ask.grant_id) == 0.0
    assert await state(ask.ask_id) == sk.EXPIRED


async def test_wait_keeps_it_waiting_is_not_asked_again_and_can_become_a_yes(pool):
    [ask] = await asked(pool)
    heard = []
    stop = bd.on_question(heard.append)
    said = await repl.dispatch(f"/budget wait {ask.ask_id}")
    assert said.text == f"#{ask.ask_id}: it keeps waiting. It waits until 12:00 AM PST on Wed, Dec 16."
    await pool.budget.queue.look()
    await pool.budget.ask_owner()
    assert heard == [] and pool.work.done == [] and "waits, as you said" in (await repl.dispatch("/budget list")).text
    await repl.dispatch(f"/budget yes {ask.ask_id}")
    await until(lambda: pool.work.done == ["op-1"])
    stop()


async def test_drop_cancels_the_job_everywhere(pool, monkeypatch):
    said, let_go = [], []
    monkeypatch.setattr(op_events, "ended", lambda ctx, raised=None: said.append((ctx.phase.name, ctx.terminal_reason_code)))
    monkeypatch.setattr(goals, "record_terminal", lambda **kw: _noted(let_go, (kw["goal_id"], kw["op_id"])))
    pool._on_op_active_unregister = unregistered = _Calls()
    heard = []
    stop = bd.on_question(heard.append)
    await pool.submit(context(intake_evidence_json='{"goal_id": "g-1", "goal_digest": "d"}'))
    await until(lambda: heard)
    stop()
    before = len(unregistered)
    told = await repl.dispatch(f"/budget drop #{heard[0].ask_id}")
    assert told.ok and "is cancelled; nothing was spent" in told.text
    assert pool.budget.queue.waiting() == [] and files(pool) == [] and pool.list_all()[0].status == "cancelled"
    assert said == [("CANCELLED", "cancelled_while_waiting_for_budget")] and let_go == [("g-1", "op-1")]
    assert unregistered[before:] == ["op-1"]                           # its files are let go
    assert "dropped already" in (await repl.dispatch(f"/budget yes {heard[0].ask_id}")).text and pool.work.done == []


class _Calls(list):
    def __call__(self, op_id):
        self.append(op_id)


async def _noted(kept, what):
    kept.append(what)


async def test_a_job_dropped_as_it_was_let_go_does_not_run(pool, clock, monkeypatch, caplog):
    [ask] = await asked(pool)
    real, reached, go_on = sl.unask, asyncio.Event(), asyncio.Event()

    async def slow(job_id):
        reached.set()
        await go_on.wait()
        return await real(job_id)
    monkeypatch.setattr(bd.spend_ledger, "unask", slow)
    clock["at"] = MIDNIGHT + 1
    pool.budget.queue.changed()
    await reached.wait()
    dropping = asyncio.create_task(repl.dispatch(f"/budget drop {ask.ask_id}"))
    await until(lambda: pool.budget.queue.waiting() == [])
    go_on.set()
    assert (await dropping).ok
    await until(lambda: pool.budget.queue.expected() == {})
    assert pool.work.done == [] and len(pool.list_all()) == 1 and "could not be resumed" not in caplog.text


async def test_drop_leaves_every_other_job_waiting(pool):
    asks = await asked(pool, 2, "op-1", "op-2")
    await repl.dispatch(f"/budget drop {asks[0].ask_id}")
    assert [j.op_id for j in pool.budget.queue.waiting()] == ["op-2"] and await state(asks[1].ask_id) == sk.PENDING


async def test_a_job_an_earlier_process_left_can_be_dropped(pool):
    pool.budget.queue.add(Waiting("op-old", "ouroboros:old", "claude", 0.4, MIDNIGHT, "share", False, OV))
    [ask] = [await sl.ask(sk.Ask(0, "ouroboros:old", "old", 0.4, MIDNIGHT))]
    assert (await repl.dispatch(f"/budget drop {ask.ask_id}")).ok and pool.budget.queue.waiting() == []


async def test_a_job_cancelled_another_way_takes_its_question_along(pool):
    [ask] = await asked(pool)
    assert await pool.cancel(pool.list_all()[0].op_id) is True
    assert await state(ask.ask_id) == sk.EXPIRED


async def test_a_job_whose_yes_ran_out_while_it_waited_is_asked_about_again(pool, clock):
    pool.budget.queue.look = _nothing                                  # it is held back by another limit all day
    [ask] = await asked(pool)
    await repl.dispatch(f"/budget yes {ask.ask_id}")
    await pool.budget.ask_owner()
    assert await sl.asks(sk.PENDING) == []
    clock["at"] += 25 * HOUR
    await pool.budget.ask_owner()
    assert [a.quoted_usd for a in await sl.asks(sk.PENDING)] == [0.4]


async def test_a_job_the_full_line_turns_away_is_said_to_have_ended(pool, monkeypatch):
    said = []
    monkeypatch.setattr(op_events, "ended", lambda ctx, raised=None: said.append(ctx.terminal_reason_code))
    monkeypatch.setattr(pool.budget.queue, "add", lambda job: False)
    job = Waiting("op-1", "ouroboros:g", "claude", 0.4, MIDNIGHT, "share", False, OV)
    assert await pool.budget.park(context(), job) is False and said == ["too_many_jobs_wait"]


async def test_a_yes_the_limits_cannot_pay_says_why_and_the_question_stands(pool):
    [ask] = await asked(pool)
    await sl.settle(await sl.reserve("claude", "m", job="voice_fast:turn", usd=1.3), 1.3)
    said = await repl.dispatch(f"/budget yes {ask.ask_id}")
    assert not said.ok and "left of the hour" in said.text and "keeps waiting" in said.text
    assert await state(ask.ask_id) == sk.PENDING and pool.work.done == []


async def test_a_job_that_costs_more_than_was_said_stops_and_asks_again(pool):
    [ask] = await asked(pool)
    pool.work.usd = 0.7
    again = []
    stop = bd.on_question(again.append)
    await repl.dispatch(f"/budget yes {ask.ask_id}")
    await until(lambda: again)
    stop()
    assert (again[0].quoted_usd, pool.work.done) == (0.7, []) and again[0].ask_id > ask.ask_id


# -- asking ------------------------------------------------------------------------------------------------------


async def test_the_approved_job_goes_before_those_that_arrived_earlier(pool):
    asks = await asked(pool, 2, "op-1", "op-2")
    await repl.dispatch(f"/budget yes {asks[1].ask_id}")
    await until(lambda: pool.work.done)
    assert pool.work.done == ["op-2"] and [j.op_id for j in pool.budget.queue.waiting()] == ["op-1"]


async def test_the_next_question_is_asked_when_one_is_answered(pool, monkeypatch):
    monkeypatch.setattr(sk, "max_pending", lambda: 1)
    [first] = await asked(pool, 1, "op-1", "op-2")
    await until(lambda: len(pool.budget.queue.waiting()) == 2)
    heard = []
    stop = bd.on_question(heard.append)
    await pool.budget.ask_owner()
    assert heard == []
    await repl.dispatch(f"/budget wait {first.ask_id}")
    await until(lambda: heard)
    stop()
    assert heard[0].job_id == "ouroboros:g-op-2"


async def test_a_job_waiting_will_never_cover_is_kept_for_the_owners_yes(pool, monkeypatch):
    from backend.core.spend_window import Opening
    real = bd.ledger_opening

    async def never(job, usd):
        found = await real(job, usd)
        return found if found.at is not None and found.at <= NOON else Opening(None, "share")
    monkeypatch.setattr(bd, "ledger_opening", never)
    [ask] = await asked(pool)
    assert ask.resume_at is None and "Waiting won't cover this job." in repl.question(ask)
    await repl.dispatch(f"/budget yes {ask.ask_id}")
    await until(lambda: pool.work.done == ["op-1"])


async def test_a_persons_job_that_waiting_cannot_help_ends_as_before(pool, monkeypatch):
    from backend.core.ouroboros.governance import metered_claude
    from backend.core.spend_window import Opening

    async def never(job, usd):
        return Opening(None, "day")
    monkeypatch.setattr(bd, "ledger_opening", never)
    fault = BrainFault("spend_cap", "over", wanted=Wanted("claude", "m", OV, "ouroboros:g", 0.4))
    with live_preemption.bound("op-1"), metered_claude.asked_scope(True):
        assert await bd.instead_of_ending(fault) is None


async def test_what_a_person_asked_for_is_not_asked_about(pool, monkeypatch):
    heard = []
    stop = bd.on_question(heard.append)
    pool.budget.queue.add(Waiting("op-9", "ouroboros:g9", "claude", 0.4, MIDNIGHT, "day", True, OV))
    await pool.budget.ask_owner()
    stop()
    assert heard == []


async def test_a_listener_that_fails_does_not_keep_the_next_from_hearing(pool):
    def bad(_ask):
        raise ValueError("a bug")
    stop = bd.on_question(bad)
    assert len(await asked(pool)) == 1
    stop()


async def test_a_ledger_that_cannot_ask_leaves_the_job_waiting(pool, monkeypatch, caplog):
    async def broken(_ask):
        raise OSError("disk")
    monkeypatch.setattr(bd.spend_ledger, "ask", broken)
    await pool.submit(context())
    await until(lambda: "was not asked about op=op-1" in caplog.text)
    assert len(pool.budget.queue.waiting()) == 1 and pool.budget.running


# -- a restart ---------------------------------------------------------------------------------------------------


async def restarted(pool):
    """The line of the next process, loaded; what it resumed."""
    await pool.stop()
    resumed = []

    async def resume_saved(op_id):
        resumed.append(op_id)
        ck.mark_resumed(op_id)
    after = bd.BudgetDesk(None, resume_saved)
    await after.load()
    await after._settle_old_questions()
    return after, resumed


async def test_a_yes_given_before_a_restart_still_counts_after_it(pool, monkeypatch):
    asks = await asked(pool, 2, "op-1", "op-2")
    await sl.answer(asks[1].ask_id, sk.APPROVED)                       # the process ends before it looks again
    after, resumed = await restarted(pool)
    await after.queue.look()
    assert resumed == ["op-2"] and [j.op_id for j in after.queue.waiting()] == ["op-1"]


async def test_a_question_outlives_a_restart_and_one_without_its_job_expires(pool):
    [ask] = await asked(pool)
    stray = await sl.ask(sk.Ask(0, "ouroboros:gone", "gone", 0.3, MIDNIGHT))
    after, _ = await restarted(pool)
    assert await state(ask.ask_id) == sk.PENDING and await state(stray.ask_id) == sk.EXPIRED
    await after.ask_owner()
    assert [a.ask_id for a in await sl.asks(sk.PENDING)] == [ask.ask_id]


async def test_the_line_settles_the_old_questions_when_it_starts(pool):
    stray = await sl.ask(sk.Ask(0, "ouroboros:gone", "gone", 0.3, MIDNIGHT))
    await pool.stop()
    after = bd.BudgetDesk(None)
    after.start()
    for _ in range(400):
        if await state(stray.ask_id) == sk.EXPIRED:
            break
        await asyncio.sleep(0.005)
    await after.stop()
    assert await state(stray.ask_id) == sk.EXPIRED


async def test_a_job_dropped_just_before_the_process_ended_does_not_come_back(pool, clock):
    [ask] = await asked(pool)
    clock["at"] += 1
    await sl.answer(ask.ask_id, sk.DROPPED)
    after, _ = await restarted(pool)
    assert after.queue.waiting() == [] and files(pool) == []


async def test_a_job_dropped_long_ago_may_wait_again(pool, clock):
    old = await sl.ask(sk.Ask(0, "ouroboros:g-op-1", "x", 0.4, MIDNIGHT))
    await sl.answer(old.ask_id, sk.DROPPED)
    clock["at"] += 1
    await asked(pool)
    after, _ = await restarted(pool)
    assert [j.op_id for j in after.queue.waiting()] == ["op-1"]


# -- the words ---------------------------------------------------------------------------------------------------


def test_the_question_says_when_it_could_go_on_and_what_each_answer_does():
    text = repl.question(sk.Ask(7, "ouroboros:g1", "tidy the parser", 0.4, MIDNIGHT))
    assert text.splitlines() == [
        "Budget question #7: \"tidy the parser\" needs about $0.40, more than O+V's share of today has left. "
        "It waits until 12:00 AM PST on Wed, Dec 16.",
        "  /budget yes 7   pay for it from your reserve (this job only, at most $0.60)",
        "  /budget wait 7  keep it waiting (the same as no answer)",
        "  /budget drop 7  cancel it"]


@pytest.mark.parametrize("line, is_mine", [
    ("/budget yes 3", True), ("budget list", True), ("/budget no 3", True), ("/budget DROP 1", True),
    ("/budget", False), ("/budget 2.50", False), ("/budgets yes 3", False), ("", False)])
def test_only_answers_are_taken_and_the_session_budget_stays_as_it_was(line, is_mine):
    assert repl.mine(line) is is_mine


@pytest.mark.parametrize("line", ["/budget no 3", "/budget yes", "/budget yes x", "/budget yes 3 4", "/budget yes -1",
                                  "/budget list 3", "/budget yes ²"])
async def test_anything_unclear_answers_nothing_and_says_how(pool, line):
    [ask] = await asked(pool)
    assert await repl.dispatch(line) == repl.Said(False, repl.USAGE) and await state(ask.ask_id) == sk.PENDING


async def test_an_unknown_number_and_a_process_without_jobs_are_said(pool, monkeypatch):
    assert "no budget question #99" in (await repl.dispatch("/budget yes 99")).text
    assert (await repl.dispatch("/budget list")).text == "/budget: no question is open"
    [ask] = await asked(pool)
    monkeypatch.setattr(gs, "get_bound_bg_pool", lambda: None)
    said = await repl.dispatch(f"/budget yes {ask.ask_id}")
    assert not said.ok and "no jobs run in this process" in said.text and await state(ask.ask_id) == sk.PENDING


@pytest.mark.parametrize("answers, word", [(("wait", "wait"), "waits already"), (("yes", "drop"), "already has your yes")])
async def test_an_answer_that_changes_nothing_says_so(pool, monkeypatch, answers, word):
    [ask] = await asked(pool)
    pool.budget.queue.look = _nothing                                  # the job stays where it is
    for one in answers:
        said = await repl.dispatch(f"/budget {one} {ask.ask_id}")
    assert said.ok and word in said.text


async def _nothing():
    return None


# -- the cockpit -------------------------------------------------------------------------------------------------


def harness():
    h = BattleTestHarness.__new__(BattleTestHarness)
    h._printed = []
    h._repl_print = h._printed.append
    return h


async def test_the_command_plane_answers_and_brackets_in_a_goal_are_not_markup(pool, monkeypatch):
    h = harness()
    [ask] = await asked(pool)
    assert await h._plane_dispatch(f"/budget wait {ask.ask_id}") is True
    assert "it keeps waiting" in h._printed[-1]
    await h._plane_dispatch("/budget yes 99")
    assert "no budget question #99" in h._printed[-1] and h._printed[-1].endswith("[/]")
    monkeypatch.setattr(cockpit_live, "terminals", lambda: 1)
    h._show_budget_question(sk.Ask(1, "j", "[red]x", 0.4, None))
    assert "\\[red]x" in h._printed[-1]


async def test_budget_alone_lists_the_open_questions_too(pool):
    from types import SimpleNamespace
    h = harness()
    h._cost_tracker, h._config = SimpleNamespace(total_spent=0.0), SimpleNamespace(cost_cap_usd=1.0)
    [ask] = await asked(pool)
    await h._plane_dispatch("/budget")
    assert f"Budget question #{ask.ask_id}" in h._printed[-1]


async def test_the_question_loop_runs_beside_the_cockpits_own():
    h, ran = harness(), []

    async def loop(name, *_):
        ran.append(name)
    h._attach_heartbeat_loop, h._cockpit_live_loop = lambda b: loop("beat"), lambda b: loop("view")
    h._budget_questions_loop = lambda: loop("questions")
    await h._arm_attach_loops(None)
    assert sorted(ran) == ["beat", "questions", "view"]


async def test_the_cockpit_shows_what_stands_and_then_each_new_one_only_to_someone(pool, monkeypatch):
    h, there = harness(), {"n": 1}
    monkeypatch.setattr(cockpit_live, "terminals", lambda: there["n"])
    [first] = await asked(pool)
    loop = asyncio.create_task(h._budget_questions_loop())
    await until(lambda: h._printed)
    assert f"Budget question #{first.ask_id}" in h._printed[0]
    [second] = await asked(pool, 1, "op-2")
    assert len(h._printed) == 2 and f"#{second.ask_id}" in h._printed[1]
    there["n"] = 0
    await asked(pool, 1, "op-3")
    assert len(h._printed) == 2                                        # nobody is there: shown when someone comes
    loop.cancel()
    await asyncio.gather(loop, return_exceptions=True)
    assert bd._LISTENERS == {}


async def test_a_cockpit_that_comes_back_is_shown_what_still_stands(pool):
    [other, ask] = await asked(pool, 2, "op-1", "op-2")                # the first is left waiting: not shown again
    await repl.dispatch(f"/budget wait {other.ask_id}")
    folder = tempfile.mkdtemp(prefix="ovb", dir="/tmp")
    bridge = ca.CockpitAttachBridge(path=Path(folder) / "a.sock", truth_provider=lambda: {}, truth_paths=lambda: [])
    try:
        assert await bridge.start()
        for _ in range(2):                                             # gone, and back again
            reader, writer = await asyncio.open_unix_connection(path=str(Path(folder) / "a.sock"))
            await reader.readline()
            writer.write((json.dumps({"type": "resume", "session": "raw-1"}) + "\n").encode())
            texts = []
            while not texts:
                got = json.loads(await asyncio.wait_for(reader.readline(), 5))
                texts += [got["text"]] if "Budget question" in str(got.get("text")) else []
            assert f"#{ask.ask_id}" in texts[0]
            writer.close()
        assert repl.open_questions(False) == [ask]
    finally:
        await bridge.stop()
        shutil.rmtree(folder, ignore_errors=True)
