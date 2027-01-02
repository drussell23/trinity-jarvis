"""Who may use the finishing money (``governance.finishing_money``): a job that is getting closer. The real SDK client over
a mock transport, the real ledger and the shipped policy."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

pytest.importorskip("anthropic")

from backend.core import policy_file, spend_ledger as sl  # noqa: E402
from backend.core.ouroboros.governance import boot_repair, finishing_money as fm, live_preemption, metered_claude as mc  # noqa: E402
from backend.core.ouroboros.governance.phase_runners import validate_runner as vr  # noqa: E402
from backend.core.voice_brain_lane import BrainFault  # noqa: E402
from tests.governance.test_cheaper_model import HIGH, MID, SAFE, client, ctx, world  # noqa: E402,F401

OP, GOAL, JOB = "op-1", "goal:g1", "ouroboros:goal:g1"


@pytest.fixture(autouse=True)
def clean(monkeypatch, tmp_path):
    monkeypatch.setattr(boot_repair, "path", lambda: tmp_path / "boot_repairs.json")
    fm._tries.clear()
    yield
    fm._tries.clear()
    assert fm._LISTENERS == {}


def tries(*counts, op=OP):
    with live_preemption.bound(op):
        for count in counts:
            fm.tried(count)


async def may(op=OP, goal=GOAL, asked=False):
    with live_preemption.bound(op):
        mc.enter("repair", goal, asked=asked)
        return await fm.may_use()


# -- getting closer --------------------------------------------------------------------------------------------

@pytest.mark.parametrize("counts, closer", [
    ([], False), ([(5, 9)], False),                                    # nothing to compare with
    ([(5, 9), (4, 9)], True), ([(5, 9), (5, 9)], False), ([(5, 9), (6, 9)], False),
    ([(5, 9), (4, 9), (4, 9)], False), ([(5, 9), (6, 9), (5, 9)], True),   # the latest against the one before it
    ([(5, 9), (4, 12)], True), ([(5, 9), (4, 8)], False),              # a test that is gone is not a test that passes
    ([(5, 9), None], False), ([(5, 9), None, (3, 9)], False), ([(5, 9), None, (3, 9), (2, 9)], True), ([None, (1, 9)], False)])
async def test_only_a_try_that_failed_fewer_tests_than_the_one_before_is_closer(counts, closer):
    tries(*counts)
    assert await may() is closer


async def test_it_is_that_operations_own_and_never_a_persons():
    tries((5, 9), (4, 9))
    assert await may()
    mc.goal_var.set("")
    with live_preemption.bound(OP):
        assert not await fm.may_use()                                            # work of no known goal
    assert not await may(op="op-2") and not await may(op="") and not await may(goal="", op="op-3") and not await may(asked=True)


async def test_outside_an_operation_no_try_is_kept_and_the_oldest_are_forgotten(monkeypatch):
    fm.tried((3, 9))
    assert fm._tries == {}
    monkeypatch.setattr(fm, "_KEPT", 2)
    for n in range(4):
        tries((3, 9), op=f"op-{n}")
    assert list(fm._tries) == ["op-2", "op-3"]


async def test_the_repair_of_a_broken_start_may_until_a_try_got_no_closer(monkeypatch):
    monkeypatch.setattr(boot_repair, "_rows", lambda: [{"goal": GOAL}])
    assert await may() and not await may(goal="goal:other", op="op-9")
    for counts, expected in (((None,), True), ((None, (5, 9)), True), (((5, 9),), True), (((5, 9), (4, 9)), True), (((5, 9), (5, 9)), False)):
        fm._tries.clear()
        tries(*counts)
        assert await may() is expected


async def test_a_record_that_cannot_be_read_gives_nothing():
    boot_repair.path().write_text("not json")
    assert await may() is False


# -- counting a try ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("closing, code, count", [
    ("=== 2 failed, 7 passed in 0.15s ===", 1, (2, 9)), ("12 failed, 1 passed, 3 warnings in 61.20s (0:01:01)", 1, (12, 13)),
    ("\x1b[31m\x1b[1m2 failed\x1b[0m\x1b[31m in 0.15s\x1b[0m", 1, (2, 2)), ("1 failed, 4 passed, 2 errors in 3.0s", 1, (3, 7)),
    ("1 error in 0.2s", 1, (1, 1)), ("3 passed in 0.1s", 1, None), ("", 1, None), ("Segmentation fault", 1, None),
    ("2 failed, 7 passed in 0.15s", -1, None), ("1 error in 0.2s", 2, None), ("2 failed, 7 passed in 0.15s", 0, None)])
def test_a_run_is_counted_by_its_own_closing_line(closing, code, count):
    # The listing above it is cut at five elsewhere (failure_classifier): it is never what is counted.
    out = "FAILED tests/a.py::t - assert 9 failed in 3 passed\n" * 5 + closing + "\n"
    assert fm.counted(out, code) == count


def test_the_last_such_line_is_the_closing_one():
    assert fm.counted("E  assert '9 failed in 3.00s' == ''\n2 failed, 7 passed in 0.15s\n", 1) == (2, 9)


def judged(failed, total, kind="test"):
    return ({}, SimpleNamespace(failure_class=kind, test_failed=failed, test_total=total, passed=False))


async def test_an_attempts_best_candidate_is_the_try(monkeypatch):
    monkeypatch.setattr(vr, "_identical_failure_terminal", lambda *a: None)
    with live_preemption.bound(OP):
        vr._judged(ctx(), None, [judged(6, 9), judged(5, 9), judged(0, 9, "build"), RuntimeError("x")], None, None)
        assert fm._tries[OP] == fm.Tried(5, 9)
        vr._judged(ctx(), None, [judged(4, 9), judged(7, 9)], None, object())
        assert fm._tries[OP] == fm.Tried(4, 9, True)
        vr._judged(ctx(), None, [judged(3, 9)], {"file": "x"}, None)              # one passed: no failed try
        assert fm._tries[OP].failed == 4
        vr._judged(ctx(), None, [judged(1, 9, "build")], None, None)
        assert fm._tries[OP].closer is False
        fm.tried_candidates([SimpleNamespace(failure_class="test", test_failed=None, test_total=2)])
        assert OP not in fm._tries


def test_the_repair_loop_counts_each_of_its_tries(monkeypatch):
    from tests.governance import test_l2_failure_evidence as l2
    outs, seen = ["9 failed, 1 passed in 1s", "7 failed, 3 passed in 1s", "10 passed in 1s"], []

    class Box(l2._PytestSandbox):
        async def run_tests(self, test_targets, timeout_s):
            seen.append(fm._tries.get(OP))
            out = outs.pop(0)
            return l2.SandboxValidationResult(passed=not outs, stdout=out, stderr="", returncode=1 if outs else 0, duration_s=0.1)
    monkeypatch.setattr(l2, "_PytestSandbox", Box)
    with live_preemption.bound(OP):
        _, result = l2._run_loop(monkeypatch)
    assert result.terminal == "L2_CONVERGED"
    assert seen == [None, fm.Tried(9, 10), fm.Tried(7, 10, True)]
    assert fm._tries[OP] == fm.Tried(7, 10, True)                                # the one that passed is not a failed try


# -- the money -----------------------------------------------------------------------------------------------------

NOON = datetime(2026, 12, 15, 20, tzinfo=timezone.utc).timestamp()


@pytest.fixture
def clock(monkeypatch):
    now = {"at": NOON}
    monkeypatch.setattr(sl.time, "time", lambda: now["at"])
    return now


async def fill(clock, usd, job="ouroboros:generate", goal="other"):
    from backend.core import task_budget
    clock["at"] += 3700                                                          # the hour's limit is not what is tested
    with task_budget.task_scope(f"ouroboros:{goal}", "ouroboros_goal") as budget:
        await sl.settle(await sl.reserve("claude", MID, job=job, usd=usd, task=budget.caps), usd)


async def repair(sent, context=None):
    with live_preemption.bound(OP):
        mc.enter("repair", GOAL, asked=False, ctx=context or ctx())
        await client(sent).messages.create(max_tokens=100, messages=[{"role": "user", "content": "go"}], model=mc.default_model())


@pytest.fixture
def heard():
    lines = []
    stop = fm.on_used(lines.append)
    yield lines
    stop()


@pytest.mark.parametrize("full", ["the share", "the job"])
async def test_a_job_getting_closer_is_paid_for_and_one_that_is_not_stops(full, heard, clock):
    for goal in (("a", "b") if full == "the share" else ("goal:g1",)):
        await fill(clock, 0.9999 if full != "the share" else 1.0, goal=goal)
    clock["at"] += 3700
    sent = []
    tries((5, 9), (5, 9))
    with pytest.raises(BrainFault):
        await repair(sent)
    assert not sent and not heard
    tries((4, 9))
    await repair(sent)
    await repair(sent)
    assert len(sent) == 2 and len(heard) == 1
    assert "op-1 may use up to $0.50 more" in heard[0] and "failed 4 of 9 tests" in heard[0]
    tries((4, 9))
    with pytest.raises(BrainFault):                                              # it stopped getting closer
        await repair(sent)


async def test_the_repair_of_a_broken_start_says_so(monkeypatch, heard, clock):
    monkeypatch.setattr(boot_repair, "_rows", lambda: [{"goal": GOAL}])
    await fill(clock, 1.0, goal="a")
    await fill(clock, 1.0, goal="b")
    clock["at"] += 3700
    await repair([])
    assert "it repairs a change that stopped JARVIS from starting" in heard[0]


async def test_a_cheaper_model_that_may_do_it_comes_first(monkeypatch, heard):
    real, asked = sl.reserve, []

    async def reserve(provider, model, *, task=None, **more):
        asked.append((model, task.finishing))
        if model == HIGH or not task.finishing and len(asked) < 3:
            raise sl.PoolExhausted("ouroboros_autonomous", "its share is used")
        return await real(provider, model, task=task, **more)
    monkeypatch.setattr(sl, "reserve", reserve)
    tries((5, 9), (4, 9))
    with live_preemption.bound(OP):
        mc.enter("plan", GOAL, asked=False, ctx=ctx(SAFE, ("backend/core/clock.py",)))
        await client([]).messages.create(max_tokens=9, messages=[{"role": "user", "content": "go"}], model=mc.default_model())
    assert asked == [(HIGH, False), (MID, False), (MID, True)]


async def test_what_is_not_about_money_is_not_tried_again(monkeypatch):
    asked = []

    async def reserve(*a, **k):
        asked.append(1)
        raise OSError("the ledger cannot be opened")
    monkeypatch.setattr(sl, "reserve", reserve)
    tries((5, 9), (4, 9))
    with pytest.raises(BrainFault):
        await repair([])
    assert asked == [1]


async def test_a_fault_of_the_provider_does_not_pay_twice(monkeypatch):
    tries((5, 9), (4, 9))
    entered = []
    with live_preemption.bound(OP):
        mc.enter("repair", GOAL, asked=False, ctx=ctx())
        with pytest.raises(BrainFault):
            async with mc._affordable({"model": MID, "max_tokens": 9, "messages": [{"role": "user", "content": "x"}]}):
                entered.append(1)
                raise BrainFault("spend_cap", "inside")
    assert entered == [1]


async def test_a_listener_that_fails_stops_nothing(heard):
    stop = fm.on_used(lambda line: 1 / 0)
    with live_preemption.bound(OP):
        fm.used(SimpleNamespace(extra_opened_usd=0.5))
        fm.used(SimpleNamespace(extra_opened_usd=0.0))
        fm.used(None)
    stop()
    assert len(heard) == 1


async def test_the_cockpit_shows_it_to_someone_who_is_there(monkeypatch):
    from backend.core.ouroboros.battle_test.harness import BattleTestHarness
    from backend.core.ouroboros.governance import budget_ask_repl, budget_desk
    from backend.core.ouroboros.ui import cockpit_live
    there, h = {"n": 1}, BattleTestHarness.__new__(BattleTestHarness)
    printed = []
    h._repl_print = printed.append
    monkeypatch.setattr(cockpit_live, "terminals", lambda: there["n"])
    monkeypatch.setattr(budget_ask_repl, "open_questions", lambda waiting_too=True: [])
    loop = asyncio.create_task(h._budget_questions_loop())
    while not fm._LISTENERS:
        await asyncio.sleep(0)
    with live_preemption.bound("[red]op"):
        fm.used(SimpleNamespace(extra_opened_usd=0.5))
        there["n"] = 0
        fm.used(SimpleNamespace(extra_opened_usd=0.5))
    loop.cancel()
    await asyncio.gather(loop, return_exceptions=True)
    assert len(printed) == 1 and "\\[red]op may use up to $0.50 more" in printed[0]
    assert fm._LISTENERS == {} and budget_desk._LISTENERS == {}


def test_the_engine_may_not_change_who_gets_it():
    from backend.core.ouroboros.governance import protected_zones as pz
    for name in ("backend/core/spend_finish.py", "backend/core/ouroboros/governance/finishing_money.py"):
        assert pz.zone_of(name, ".").zone == "spend_and_routing"
    assert policy_file.section("allowance")["finish"]["extra_usd"] == 0.5
