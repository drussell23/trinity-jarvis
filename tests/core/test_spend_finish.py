"""Finishing money (``spend_finish``): one extra amount per job, checked in the ledger's own transaction."""
from __future__ import annotations

import asyncio

import pytest

from backend.core import spend_finish as sf, spend_grant as sg, spend_ledger as sl
from tests.core.test_spend_grant import (  # noqa: F401 -- the two fixtures are this file's too
    LIVE, MIDNIGHT, OV, TABLE, clock, policy, refused, share_used, spend)

JOB = "ouroboros:g1"


@pytest.fixture(autouse=True)
def extra(policy):  # noqa: F811
    policy["allowance"] = {**TABLE, "finish": {"extra_usd": 0.5}}
    return policy


def op(name=JOB, finishing=True, hard=50.0, calls=400):
    return sl.TaskCaps(name, 50.0, hard, calls, scope="ouroboros_goal", finishing=finishing)


async def test_a_finishing_job_goes_on_past_the_share_and_no_other_does():
    await share_used()
    assert isinstance(await refused(0.2, job=OV, task=op(finishing=False)), sl.PoolExhausted)
    hold = await spend(0.2, job=OV, task=op())
    assert hold.extra_opened_usd == pytest.approx(0.5)
    assert isinstance(await refused(0.2, job=OV, task=op("ouroboros:g2", finishing=False)), sl.PoolExhausted)
    assert isinstance(await refused(0.2, job=OV, task=op(finishing=False)), sl.PoolExhausted)   # no longer closer


async def test_a_finishing_job_goes_on_past_its_own_ceiling_by_the_extra_and_no_further():
    await spend(0.9, job=OV, task=op())
    assert isinstance(await refused(0.2, job=OV, task=op(finishing=False)), sl.TaskBudgetExhausted)
    await spend(0.2, job=OV, task=op())
    await spend(0.3, job=OV, task=op())
    assert isinstance(await refused(0.05, job=OV, task=op()), sl.TaskBudgetExhausted)           # $0.50 of extra is used


async def test_the_extra_is_not_touched_while_the_jobs_own_money_pays():
    for usd in (0.6, 0.3):                                                                       # (0.3 is within the extra too)
        hold = await spend(usd, job=OV, task=op())
        assert hold.extra_opened_usd == 0.0 and await sl.granted_spend(sf.grant_id(JOB)) == 0.0


async def test_it_is_said_once_that_a_job_uses_it():
    await share_used()
    first, second = await spend(0.1, job=OV, task=op()), await spend(0.1, job=OV, task=op())
    assert first.extra_opened_usd == pytest.approx(0.5) and second.extra_opened_usd == 0.0


async def test_a_job_gets_it_once_even_on_another_day(clock):  # noqa: F811
    await share_used()
    await spend(0.1, job=OV, task=op())
    clock["at"] = MIDNIGHT + 60
    await share_used()
    assert isinstance(await refused(0.1, job=OV, task=op()), sl.PoolExhausted)
    await spend(0.1, job=OV, task=op("ouroboros:g3"))


async def test_what_a_call_did_not_use_goes_back_to_it():
    await share_used()
    await spend(0.5, job=OV, task=op(), actual=0.1)
    await spend(0.4, job=OV, task=op())


async def test_it_comes_out_of_the_owners_reserve(extra):
    extra["allowance"]["owner_direct_reserve_usd"] = 2.0
    await share_used()
    for i in range(4):
        await spend(0.5, job=OV, task=op(f"ouroboros:f{i}"))
    assert isinstance(await refused(0.1, job=OV, task=op("ouroboros:f5")), sl.PoolExhausted)     # $2.00 is given out
    with pytest.raises(sg.GrantRefused):
        await sl.grant("q1", "ouroboros:g9", 0.1)


async def test_a_yes_and_the_extra_draw_on_one_reserve():
    await share_used()
    await sl.grant("q1", "ouroboros:a", 1.0)
    await sl.grant("q2", "ouroboros:b", 0.2)                                                     # 1.0 + 0.3 are promised
    await spend(0.5, job=OV, task=op())
    assert isinstance(await refused(0.4, job=OV, task=op("ouroboros:g2")), sl.PoolExhausted)     # 0.2 is left
    await spend(0.2, job=OV, task=op("ouroboros:g2"))


@pytest.mark.parametrize("change, envelope", [({"per_hour_usd": 1.5}, "hour"), ({"per_day_usd": 4.0}, "day")])
async def test_it_never_passes_the_hour_or_the_day(extra, change, envelope):
    extra["allowance"].update(change)
    extra["spend_pools"]["pools"]["engine"]["keeps_for_live_usd"] = 0.0
    await spend(1.4 if envelope == "hour" else 3.9)
    said = await refused(0.2, job=OV, task=op())
    assert said.envelope == envelope


async def test_it_never_lifts_a_providers_cap_or_the_number_of_calls(extra):
    await share_used()
    await spend(0.1, job=OV, task=op(calls=2))
    await spend(0.1, job=OV, task=op(calls=2))
    assert isinstance(await refused(0.1, job=OV, task=op(calls=2)), sl.TaskBudgetExhausted)
    extra["spend_pools"]["provider_daily_cap_usd"] = 2.25
    assert type(await refused(0.1, job=OV, task=op("ouroboros:g2"))) is sl.BudgetExhausted


async def test_it_never_lifts_a_smaller_frame_inside_the_job():
    inner = sl.TaskCaps(f"{JOB}/plan", 0.1, 0.1, 40, scope="plan", parent=op())
    assert isinstance(await refused(0.2, job=OV, task=inner), sl.TaskBudgetExhausted)
    await spend(0.95, job=OV, task=op())
    await spend(0.1, job=OV, task=inner)                                                         # the job's own is lifted


async def test_a_refused_call_does_not_use_the_one_time_up():
    await share_used()
    assert isinstance(await refused(0.6, job=OV, task=op()), sl.PoolExhausted)                   # more than all of it
    assert isinstance(await refused(0.1, job=OV, task=op(calls=0)), sl.TaskBudgetExhausted)
    assert sl.sqlite3.connect(sl.ledger_path()).execute("SELECT COUNT(*) FROM grants").fetchone()[0] == 0
    await spend(0.5, job=OV, task=op())


async def test_two_calls_at_once_cannot_both_take_the_last_of_it():
    await share_used()
    done = await asyncio.gather(*(spend(0.3, job=OV, task=op()) for _ in range(2)), return_exceptions=True)
    assert sorted(type(d).__name__ for d in done) == ["Hold", "PoolExhausted"]


async def test_a_job_that_ended_gets_no_more_of_it():
    await share_used()
    await spend(0.1, job=OV, task=op())
    assert await sl.withdraw(JOB) == 1
    assert isinstance(await refused(0.1, job=OV, task=op()), sl.PoolExhausted)


@pytest.mark.parametrize("rule", [None, {}, {"extra_usd": 0}, {"extra_usd": -1}, {"extra_usd": True}, {"extra_usd": "0.5"},
                                  {"extra_usd": float("nan")}, {"extra_usd": float("inf")}, {"extra_usd": 2.01}, {"extra_usd": 3.01}])
async def test_a_rule_that_does_not_hold_gives_nothing(extra, rule):
    extra["allowance"]["finish"] = rule
    await share_used()
    assert isinstance(await refused(0.1, job=OV, task=op()), sl.PoolExhausted)


async def test_a_jobs_ceiling_and_the_extra_together_stay_inside_the_hour(extra):
    extra["allowance"]["per_hour_usd"] = 1.4                                                     # 1.00 + 0.50 is more
    await spend(0.95, job=OV, task=op())
    assert isinstance(await refused(0.1, job=OV, task=op()), sl.TaskBudgetExhausted)


async def test_the_owners_own_work_and_a_live_turn_are_as_before():
    await spend(0.9, job=LIVE)
    assert (await spend(0.9, job=LIVE)).extra_opened_usd == 0.0


def test_the_shipped_figure_is_the_one_the_operator_said_yes_to():
    from pathlib import Path
    import yaml
    raw = yaml.safe_load(Path("backend/core/ouroboros/governance/brain_selection_policy.yaml").read_text())["allowance"]
    assert raw["finish"] == {"extra_usd": 0.50}
    assert raw["per_op_usd"] + raw["finish"]["extra_usd"] <= raw["per_hour_usd"]
