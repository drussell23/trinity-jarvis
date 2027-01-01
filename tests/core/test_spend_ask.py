"""The question to the owner about one job (``spend_ask``), in the ledger's own transactions."""
from __future__ import annotations

import asyncio
import sqlite3

import pytest

from backend.core import policy_file, spend_allowance as sa, spend_ask as sk, spend_grant as sg, spend_ledger as sl
from backend.core import spend_pools as sp
from backend.core.ouroboros.governance import paid_lanes

LIVE, OV = "voice_fast:turn", "ouroboros:generation"
NOON, DAY = 1797336000.0, 86400.0                        # 2026-12-15 12:00 UTC
JOB = "ouroboros:g1"


@pytest.fixture(autouse=True)
def policy(tmp_path, monkeypatch):
    state = {"allowance": {"per_day_usd": 5.0, "per_hour_usd": 5.0, "per_op_usd": 1.0, "per_month_usd": {"soft": 40.0, "hard": 50.0},
                           "owner_direct_reserve_usd": 2.0, "grant": {"drift_factor": 1.5, "ttl_s": 2 * DAY},
                           "ask": {"max_pending_prompts": 3}},
             "spend_pools": {"default": "live", "provider_daily_cap_usd": 100.0, "pools": {"live": {}, "engine": {
                 "jobs": ["ouroboros"], "daily_cap_usd": 2.0, "keeps_for_live_usd": 2.0, "task_profile": "ouroboros_goal"}}}}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: state[name] if name in state else real(name))
    monkeypatch.setattr(sl, "ledger_path", lambda: tmp_path / "spend" / "ledger.db")
    for env in ("JARVIS_CLAUDE_DAILY_CAP_USD", sl.BUDGET_TZ_ENV, "JARVIS_CLAUDE_ENABLED", paid_lanes.MASTER_ENV):
        monkeypatch.delenv(env, raising=False)
    sa.reset_for_tests(), sp.reset_for_tests()
    yield state
    asyncio.run(sl.close_ledger())
    sa.reset_for_tests(), sp.reset_for_tests()


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    now = {"at": NOON}
    monkeypatch.setattr(sl.time, "time", lambda: now["at"])
    return now


def op(name=JOB):
    return sl.TaskCaps(name, 50.0, 50.0, 400, scope="ouroboros_goal")


async def spend(usd, job=LIVE, task=None):
    await sl.settle(await sl.reserve("claude", "m", job=job, usd=usd, task=task), usd)


async def share_used():
    for i in range(4):
        await spend(0.5, job=OV, task=op(f"ouroboros:other{i}"))


def question(job=JOB, usd=0.4, at=NOON + DAY / 2):
    return sk.Ask(0, job, f"improve {job}", usd, at)


async def states():
    return {a.ask_id: a.state for a in await sl.asks(sk.PENDING, sk.APPROVED, sk.WAITING, sk.DROPPED, sk.EXPIRED)}


async def opens(usd=0.4, job=JOB):
    return await sl.opening("claude", job=OV, usd=usd, task=op(job))


# -- yes ---------------------------------------------------------------------------------------------------------


async def test_a_yes_lets_that_job_alone_go_now_and_draws_on_the_reserve():
    await share_used()
    asked = await sl.ask(question())
    assert (await opens()).limit == "share"
    before, moved, grant = await sl.answer(asked.ask_id, sk.APPROVED)
    assert (before, moved, grant.job_id, grant.cap_usd) == (asked, True, JOB, pytest.approx(0.6))
    assert (await opens()).at == NOON and (await opens(job="ouroboros:g2")).at > NOON
    assert (await opens(usd=0.7)).at > NOON                       # past what was said: not covered
    await spend(0.4, job=OV, task=op())
    assert await sl.granted_spend(grant.grant_id) == pytest.approx(0.4)


async def test_a_yes_also_covers_what_the_day_keeps_for_the_owner():
    await share_used()
    await spend(0.8)                                              # 2.80 of 5.00: past 3.00 the day is the owner's
    asked = await sl.ask(question())
    assert (await opens()).at > NOON
    await sl.answer(asked.ask_id, sk.APPROVED)
    assert (await opens()).at == NOON
    await spend(0.4, job=OV, task=op())


async def test_the_same_yes_twice_is_one_grant_and_changes_nothing():
    await share_used()
    asked = await sl.ask(question())
    await sl.answer(asked.ask_id, sk.APPROVED)
    before, moved, grant = await sl.answer(asked.ask_id, sk.APPROVED)
    assert (before.state, moved, grant) == (sk.APPROVED, False, None)
    assert await sl.withdraw(JOB) == 1


async def test_two_yeses_at_once_make_one_grant():
    await share_used()
    asked = await sl.ask(question())
    found = await asyncio.gather(*(sl.answer(asked.ask_id, sk.APPROVED) for _ in range(5)))
    assert sum(moved for _, moved, _ in found) == 1 and await sl.withdraw(JOB) == 1


async def test_a_late_yes_after_the_day_opened_again_leaves_the_reserve_alone(clock):
    await share_used()
    asked = await sl.ask(question())
    clock["at"] = NOON + DAY
    _, moved, grant = await sl.answer(asked.ask_id, sk.APPROVED)
    await spend(0.4, job=OV, task=op())
    assert moved and await sl.granted_spend(grant.grant_id) == 0.0


async def test_a_yes_the_limits_cannot_pay_is_refused_and_the_question_stands():
    await share_used()
    asked = await sl.ask(question())
    await spend(2.8)
    with pytest.raises(sg.GrantRefused, match="is left of the"):
        await sl.answer(asked.ask_id, sk.APPROVED)
    assert await states() == {asked.ask_id: sk.PENDING} and await sl.withdraw(JOB) == 0


async def test_a_yes_under_a_policy_that_no_longer_holds_is_refused(policy):
    asked = await sl.ask(question())
    policy["allowance"] = {}
    sa.reset_for_tests()
    with pytest.raises(sg.GrantRefused, match="does not hold"):
        await sl.answer(asked.ask_id, sk.APPROVED)


# -- the other answers -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("first, then, moves", [
    (sk.WAITING, sk.APPROVED, True), (sk.WAITING, sk.DROPPED, True), (sk.WAITING, sk.WAITING, False),
    (sk.WAITING, sk.EXPIRED, True), (sk.DROPPED, sk.APPROVED, False), (sk.DROPPED, sk.DROPPED, False),
    (sk.DROPPED, sk.WAITING, False), (sk.APPROVED, sk.DROPPED, False), (sk.APPROVED, sk.WAITING, False),
    (sk.EXPIRED, sk.APPROVED, False), (sk.EXPIRED, sk.DROPPED, False)])
async def test_an_answer_moves_a_question_only_from_where_it_may(first, then, moves):
    asked = await sl.ask(question())
    assert (await sl.answer(asked.ask_id, first))[1] is True
    assert (await sl.answer(asked.ask_id, then))[1] is moves
    assert await states() == {asked.ask_id: then if moves else first}


async def test_nobody_can_answer_what_was_never_asked():
    with pytest.raises(sk.NoSuchAsk):
        await sl.answer(7, sk.APPROVED)


async def test_a_job_that_went_on_by_itself_needs_no_answer():
    mine, other = await sl.ask(question()), await sl.ask(question("ouroboros:g2"))
    await sl.answer(mine.ask_id, sk.WAITING)
    assert await sl.unask(JOB) == 1 and await sl.unask(JOB) == 0
    assert await states() == {mine.ask_id: sk.EXPIRED, other.ask_id: sk.PENDING}


# -- asking ------------------------------------------------------------------------------------------------------


async def test_a_number_is_never_given_twice_a_restart_included():
    first = await sl.ask(question())
    await sl.answer(first.ask_id, sk.DROPPED)
    await sl.close_ledger()
    with sqlite3.connect(sl.ledger_path()) as db:                 # its row is gone, as a clean-up would leave it
        db.execute("DELETE FROM asks")
    assert (await sl.ask(question())).ask_id == first.ask_id + 1


async def test_a_question_outlives_a_restart():
    asked = await sl.ask(question())
    await sl.close_ledger()
    assert await sl.asks(sk.PENDING) == [asked]


@pytest.mark.parametrize("answered", [None, sk.WAITING])
async def test_a_job_is_asked_about_once_at_one_quote_and_the_time_is_kept_fresh(answered):
    asked = await sl.ask(question())
    if answered:
        await sl.answer(asked.ask_id, answered)
    assert await sl.ask(question(at=None)) is None
    [found] = await sl.asks(sk.PENDING, sk.WAITING)
    assert (found.ask_id, found.resume_at) == (asked.ask_id, None)


async def test_another_quote_is_another_question():
    asked = await sl.ask(question())
    again = await sl.ask(question(usd=0.5))
    assert await states() == {asked.ask_id: sk.EXPIRED, again.ask_id: sk.PENDING} and again.quoted_usd == 0.5


async def test_no_more_stand_than_the_policy_allows_and_an_answer_makes_room():
    asked = [await sl.ask(question(f"ouroboros:g{i}")) for i in range(4)]
    assert asked[3] is None and [a.ask_id for a in await sl.asks(sk.PENDING)] == [a.ask_id for a in asked[:3]]
    await sl.answer(asked[0].ask_id, sk.WAITING)
    assert (await sl.ask(question("ouroboros:g3"))).state == sk.PENDING


async def test_a_job_that_has_its_yes_is_not_asked_about():
    await share_used()
    await sl.answer((await sl.ask(question())).ask_id, sk.APPROVED)
    assert await sl.ask(question()) is None and await sl.ask(question(usd=0.6)) is None


async def test_nothing_is_asked_that_a_yes_could_not_pay():
    await share_used()
    await spend(2.8)
    assert await sl.ask(question()) is None and await sl.yes_would_pay(JOB, 0.4) is False
    assert await sl.yes_would_pay(JOB, 0.2) is True


@pytest.mark.parametrize("job, usd", [("", 0.4), (JOB, 0.0), (JOB, 1.01)])
async def test_a_question_names_a_job_and_an_amount_one_operation_may_cost(job, usd):
    assert await sl.yes_would_pay(job, usd) is False and await sl.ask(question(job, usd)) is None


@pytest.mark.parametrize("name, bad", [
    ("ask", None), ("ask", {}), ("ask", {"max_pending_prompts": 0}), ("ask", {"max_pending_prompts": -1}),
    ("ask", {"max_pending_prompts": True}), ("ask", {"max_pending_prompts": "3"}), ("ask", {"max_pending_prompts": 2.5}),
    ("grant", None), ("per_day_usd", "much")])
async def test_without_a_policy_that_holds_nothing_is_asked(policy, name, bad):
    policy["allowance"][name] = bad
    sa.reset_for_tests()
    assert await sl.ask(question()) is None and await sl.yes_would_pay(JOB, 0.4) is False


def test_the_shipped_policy_asks(monkeypatch):
    monkeypatch.undo()
    assert sk.max_pending() == 3
