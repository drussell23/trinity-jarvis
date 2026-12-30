"""The operator's allowance over every provider (``backend.core.spend_allowance``),
enforced in ``spend_ledger.reserve``'s own transaction."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from backend.core import policy_file, spend_allowance as sa, spend_ledger as sl, spend_pools as sp, task_budget
from backend.core.ouroboros.aegis import battle_test_defaults
from backend.core.ouroboros.governance import paid_lanes

LIVE, OV = "voice_fast:turn", "ouroboros:generation"
NOON = datetime(2026, 12, 15, 12, tzinfo=timezone.utc).timestamp()
HOUR, DAY = 3600.0, 86400.0
TABLE = {"per_day_usd": 5.0, "per_hour_usd": 4.0, "per_op_usd": 0.5, "per_month_usd": {"soft": 8.0, "hard": 10.0},
         "owner_direct_reserve_usd": 2.0}
POOLS = {"default": "live_interactive", "provider_daily_cap_usd": 100.0,
         "pools": {"live_interactive": {}, "engine": {"jobs": ["ouroboros"], "keeps_for_live_usd": 2.0,
                                                      "task_profile": "ouroboros_goal"}}}


@pytest.fixture(autouse=True)
def policy(tmp_path, monkeypatch):
    state = {"allowance": {**TABLE}, "spend_pools": POOLS}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: state[name] if name in state else real(name))
    monkeypatch.setattr(sl, "ledger_path", lambda: tmp_path / "spend" / "ledger.db")
    for env in ("JARVIS_CLAUDE_DAILY_CAP_USD", "JARVIS_DW_DAILY_CAP_USD", sl.BUDGET_TZ_ENV, "JARVIS_CLAUDE_ENABLED",
                "JARVIS_DW_ENABLED", paid_lanes.MASTER_ENV):
        monkeypatch.delenv(env, raising=False)
    sa.reset_for_tests()
    sp.reset_for_tests()
    yield state
    asyncio.run(sl.close_ledger())
    sa.reset_for_tests()
    sp.reset_for_tests()


@pytest.fixture
def clock(monkeypatch):
    now = {"at": NOON}
    monkeypatch.setattr(sl.time, "time", lambda: now["at"])
    return now


async def spend(usd, job=LIVE, provider="claude", settle=True, actual=None, task=None):
    hold = await sl.reserve(provider, "m", job=job, usd=usd, task=task)
    if settle:
        await sl.settle(hold, usd if actual is None else actual)
    return hold


def refused(usd, **more):
    async def call():
        with pytest.raises(sl.BudgetExhausted) as said:
            await spend(usd, **more)
        return said.value
    return call()


# -- the envelopes ---------------------------------------------------------------------------------------------

async def test_the_day_is_one_day_over_every_provider(clock):
    await spend(3.0)
    clock["at"] += 2 * HOUR
    await spend(1.5, provider="doubleword")
    said = await refused(0.51)
    assert isinstance(said, sl.AllowanceExhausted) and (said.envelope, said.cap, said.reason) == ("day", 5.0, sl.EXHAUSTED)
    assert "over every provider" in str(said) and "$5.00 per day" in str(said)
    await spend(0.5)                                               # what still fits exactly, fits
    clock["at"] += DAY
    await spend(1.0)                                               # a new day


async def test_an_hour_is_any_sixty_minutes_and_opens_again(clock):
    await spend(3.0)
    clock["at"] += HOUR - 1
    assert (await refused(1.5)).envelope == "hour"
    clock["at"] += 1
    await spend(1.5)


async def test_the_hour_reaches_back_over_midnight(clock):
    clock["at"] = datetime(2026, 12, 15, 23, 50, tzinfo=timezone.utc).timestamp()
    await spend(3.0)
    clock["at"] += 1200
    assert (await refused(1.5)).envelope == "hour"


async def test_the_month_stops_at_its_hard_limit_and_the_next_month_is_new(clock):
    for _ in range(3):
        await spend(3.0)
        clock["at"] += DAY
    said = await refused(1.5)
    assert (said.envelope, said.spent, said.cap) == ("month", 9.0, 10.0)
    clock["at"] = datetime(2027, 1, 1, 1, tzinfo=timezone.utc).timestamp()
    await spend(1.5)


async def test_the_last_hour_of_a_month_is_not_the_next_months(clock, policy):
    policy["allowance"] = {**TABLE, "per_month_usd": {"soft": 3.0, "hard": 3.5}}
    clock["at"] = datetime(2026, 11, 30, 23, 50, tzinfo=timezone.utc).timestamp()
    await spend(3.0)
    clock["at"] += 1200
    await spend(0.9)


async def test_what_is_held_counts_at_its_hold_and_what_settled_at_its_cost(clock):
    await spend(3.0, settle=False)
    assert (await refused(1.5)).envelope == "hour"
    clock["at"] += 2 * HOUR                                        # the hold lapses, counted as reserved
    await spend(1.9, actual=0.1)
    await spend(1.9)


async def test_a_released_hold_costs_nothing(clock):
    await sl.release(await spend(3.9, settle=False))
    await spend(3.9)


async def test_a_refused_call_holds_nothing(clock):
    await refused(4.5)
    await spend(4.0)


async def test_two_calls_at_once_cannot_both_take_the_last_of_it(clock):
    done = await asyncio.gather(*(spend(2.5, provider=p) for p in ("claude", "doubleword")), return_exceptions=True)
    assert sorted(type(d).__name__ for d in done) == ["AllowanceExhausted", "Hold"]


# -- the owner's part ------------------------------------------------------------------------------------------

async def test_the_engines_own_work_leaves_the_owners_reserve_over_every_provider(clock):
    await spend(2.0, provider="doubleword")
    clock["at"] += 2 * HOUR
    said = await refused(1.01, job=OV)
    assert isinstance(said, sl.PoolExhausted) and said.pool == "engine" and said.waits_s == 0
    assert "$1.99 of the $5.00 a day" in str(said) and "must leave $2.00" in str(said)
    await spend(1.0, job=OV)
    await spend(2.0)                                               # the owner takes the rest


async def test_one_operation_stops_at_its_ceiling_and_another_kind_of_task_keeps_its_own(clock):
    op = sl.TaskCaps("op-1", 5.0, 5.0, 40, scope="ouroboros_goal")
    await spend(0.4, job=OV, task=op)
    said = await refused(0.2, job=OV, task=op)
    assert isinstance(said, sl.TaskBudgetExhausted) and said.limit == 0.5
    await spend(0.6, job=OV, task=sl.TaskCaps("bench", 5.0, 5.0, 40, scope="sight_bench_run"))
    await spend(0.6, task=sl.TaskCaps("asked", 5.0, 5.0, 40, scope="ouroboros_goal"))
    assert (await refused(0.4, job=OV, task=sl.TaskCaps("op-2", 0.1, 0.3, 40, scope="ouroboros_goal"))).limit == 0.3


# -- telling the owner -----------------------------------------------------------------------------------------

async def test_past_the_soft_limit_the_owner_is_told_once_and_the_call_goes(clock, caplog):
    for _ in range(2):
        await spend(3.9)
        clock["at"] += DAY
    await spend(0.3)
    assert "asked to be told" not in caplog.text                  # 7.80 before it
    await spend(0.1)
    await spend(0.1)
    assert caplog.text.count("asked to be told") == 1
    assert caplog.text.count("$8.10 spent or held, past the $8.00 you asked to be told at; paid calls stop at $10.00") == 1


# -- the policy ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("change", [
    {"per_day_usd": 0}, {"per_hour_usd": 0}, {"per_hour_usd": "1.50"}, {"per_op_usd": True}, {"per_month_usd": 75}, {"per_day_usd": float("nan")},
    {"per_month_usd": {"soft": 80, "hard": 75}}, {"owner_direct_reserve_usd": 5.01}, {"per_hour_usd": float("inf")},
    {"owner_direct_reserve_usd": -0.01}, {"per_hour_usd": 5.01}, {"per_op_usd": 4.01}])
async def test_with_no_allowance_that_holds_nothing_is_paid_for_and_it_is_said_once(policy, change, caplog):
    policy["allowance"] = {**TABLE, **change}
    for _ in range(2):
        assert isinstance(await refused(0.01), sl.AllowanceUnreadable)
    assert [r.levelname for r in caplog.records if "allowance does not hold" in r.message] == ["ERROR"]
    assert "nothing is paid for until it does" in caplog.text
    assert battle_test_defaults.hourly_burn_default() == "0.00"


async def test_a_mistake_made_while_running_keeps_the_last_table_that_held(policy, clock, caplog):
    await spend(1.0)
    for _ in range(2):                                             # said again for a second mistake
        policy["allowance"] = {**TABLE, "per_hour_usd": "4"}
        await spend(0.1)
        assert (await refused(3.5)).envelope == "hour"
        policy["allowance"] = {**TABLE}
        await spend(0.1)
    assert caplog.text.count("the last one that did still applies") == 2


def test_the_limits_may_equal_one_another_and_the_reserve_may_be_nothing_or_all():
    even = {**TABLE, "per_op_usd": 5.0, "per_hour_usd": 5.0}
    for reserve in (0, 5.0):
        assert sa.parse({**even, "owner_direct_reserve_usd": reserve}).owner_direct_reserve_usd == reserve


def test_the_policy_that_ships_holds_the_operators_locked_figures(policy):
    policy.clear()
    assert sa.current() == sa.Allowance(5.00, 1.50, 1.00, 50.00, 75.00, 2.00)      # North Star 6, 2026-12-06


def test_the_shipped_tables_agree_with_the_allowance(policy):
    policy.clear()
    allowed, pools = sa.current(), sp.pools()
    engine = pools["ouroboros_autonomous"]
    assert engine.keeps_for_live_usd == allowed.owner_direct_reserve_usd
    assert engine.daily_cap_usd <= allowed.per_day_usd - allowed.owner_direct_reserve_usd
    assert task_budget.limits(engine.task_profile)[1] <= allowed.per_op_usd
    assert battle_test_defaults.hourly_burn_default() == f"{allowed.per_hour_usd:.2f}"
