"""One job's grant from the owner's reserve, and when a refused call can be paid for
(``spend_grant``, ``spend_window``), checked in the ledger's own transaction."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest

from backend.core import policy_file, spend_allowance as sa, spend_grant as sg, spend_ledger as sl, spend_pools as sp
from backend.core import spend_window as sw
from backend.core.ouroboros.governance import paid_lanes

LIVE, OV = "voice_fast:turn", "ouroboros:generation"
NOON = datetime(2026, 12, 15, 12, tzinfo=timezone.utc).timestamp()
MIDNIGHT = datetime(2026, 12, 16, tzinfo=timezone.utc).timestamp()
JANUARY = datetime(2027, 1, 1, tzinfo=timezone.utc).timestamp()
TABLE = {"per_day_usd": 5.0, "per_hour_usd": 4.0, "per_op_usd": 1.0, "per_month_usd": {"soft": 40.0, "hard": 50.0},
         "owner_direct_reserve_usd": 2.0, "grant": {"drift_factor": 1.5, "ttl_s": 7200}}


def pools(**engine):
    return {"default": "live", "provider_daily_cap_usd": 100.0,
            "pools": {"live": {}, "engine": {"jobs": ["ouroboros"], "daily_cap_usd": 2.0, "keeps_for_live_usd": 2.0,
                                             "task_profile": "ouroboros_goal", **engine}}}


@pytest.fixture(autouse=True)
def policy(tmp_path, monkeypatch):
    state = {"allowance": {**TABLE}, "spend_pools": pools()}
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


@pytest.fixture(autouse=True)
def clock(monkeypatch):
    now = {"at": NOON}
    monkeypatch.setattr(sl.time, "time", lambda: now["at"])
    return now


def op(name="ouroboros:g1"):
    return sl.TaskCaps(name, 50.0, 50.0, 400, scope="ouroboros_goal")


async def spend(usd, job=LIVE, task=None, settle=True, actual=None):
    hold = await sl.reserve("claude", "m", job=job, usd=usd, task=task)
    if settle:
        await sl.settle(hold, usd if actual is None else actual)
    return hold


async def share_used(usd=2.0):
    """The engine's own share of the day, used by other jobs."""
    for i in range(int(usd * 2)):
        await spend(0.5, job=OV, task=op(f"ouroboros:other{i}"))


async def refused(usd, **more):
    with pytest.raises(sl.BudgetExhausted) as said:
        await spend(usd, **more)
    return said.value


# -- a yes is for one job --------------------------------------------------------------------------------------

async def test_a_granted_job_draws_on_the_reserve_and_no_other_job_does():
    await share_used()
    assert isinstance(await refused(0.12, job=OV, task=op()), sl.PoolExhausted)
    grant = await sl.grant("q1", "ouroboros:g1", 0.12)
    assert (grant.grant_id, grant.job_id, grant.quoted_usd, grant.expires_at) == ("q1", "ouroboros:g1", 0.12, NOON + 7200)
    assert grant.cap_usd == pytest.approx(0.18)
    assert isinstance(await refused(0.12, job=OV, task=op("ouroboros:g2")), sl.PoolExhausted)
    assert isinstance(await refused(0.12, job=OV), sl.PoolExhausted)
    await spend(0.12, job=OV, task=op())


async def test_a_job_that_costs_more_than_was_said_stops_and_asks_again():
    await share_used()
    await sl.grant("q1", "ouroboros:g1", 0.12)
    await spend(0.12, job=OV, task=op())
    assert isinstance(await refused(0.07, job=OV, task=op()), sl.PoolExhausted)
    await spend(0.05, job=OV, task=op())
    await sl.grant("q2", "ouroboros:g1", 0.12)
    await spend(0.12, job=OV, task=op())


async def test_what_a_granted_call_did_not_use_goes_back_to_the_grant():
    await share_used()
    await sl.grant("q1", "ouroboros:g1", 0.12)
    await spend(0.18, job=OV, task=op(), actual=0.03)
    await spend(0.15, job=OV, task=op())


async def test_a_call_inside_a_job_of_the_operation_uses_the_operations_grant():
    await share_used()
    await sl.grant("q1", "ouroboros:g1", 0.12)
    inner = sl.TaskCaps("ouroboros:g1/plan", 5.0, 5.0, 40, scope="plan", parent=op())
    await spend(0.12, job=OV, task=inner)


async def test_two_granted_calls_at_once_cannot_both_take_the_last_of_it():
    await share_used()
    await sl.grant("q1", "ouroboros:g1", 0.12)
    done = await asyncio.gather(*(spend(0.12, job=OV, task=op()) for _ in range(2)), return_exceptions=True)
    assert sorted(type(d).__name__ for d in done) == ["Hold", "PoolExhausted"]


# -- what a yes never does -------------------------------------------------------------------------------------

async def test_a_grant_never_passes_the_day_the_hour_or_the_operation(policy, clock):
    policy["allowance"] = {**TABLE, "per_hour_usd": 2.5}
    await share_used()
    grant = await sl.grant("q1", "ouroboros:g1", 0.4)
    assert grant.cap_usd == pytest.approx(0.5)                                     # the hour's last $0.50, not 0.60
    await spend(0.3)                                                               # the owner, meanwhile
    assert (await refused(0.4, job=OV, task=op())).envelope == "hour"
    clock["at"] += 3600
    policy["allowance"] = {**TABLE}
    await spend(2.5)
    assert (await refused(0.4, job=OV, task=op())).envelope == "day"


@pytest.mark.parametrize("change, spent, quoted, names", [
    ({}, 0.0, 0.8, 1.0),                                            # one operation: $1.00
    ({"owner_direct_reserve_usd": 0.5}, 0.0, 0.45, 0.5),            # the reserve
    ({"per_hour_usd": 2.6}, 0.0, 0.5, 0.6),                         # the hour
    ({}, 2.4, 0.5, 0.6),                                            # the day
    ({"per_month_usd": {"soft": 1.0, "hard": 2.7}}, 0.0, 0.6, 0.7)])
async def test_the_cap_is_the_least_of_what_is_left(policy, clock, change, spent, quoted, names):
    policy["allowance"] = {**TABLE, "per_hour_usd": 5.0, **change}
    await share_used()
    if spent:
        await spend(spent)
    assert (await sl.grant("q1", "ouroboros:g1", quoted)).cap_usd == pytest.approx(names)


async def test_what_the_operation_already_spent_counts_towards_its_dollar():
    await spend(0.7, job=OV, task=op())
    await share_used(1.0)
    assert (await sl.grant("q1", "ouroboros:g1", 0.25)).cap_usd == pytest.approx(0.3)


async def test_a_yes_that_could_not_pay_the_quote_is_refused_and_leaves_nothing(clock):
    await share_used()
    clock["at"] += 3600
    await spend(2.5)
    with pytest.raises(sg.GrantRefused, match=r"\$0.50 is left of the day; the job needs about \$0.60"):
        await sl.grant("q1", "ouroboros:g1", 0.6)
    assert isinstance(await refused(0.4, job=OV, task=op()), sl.PoolExhausted)
    assert (await sl.grant("q1", "ouroboros:g1", 0.5)).cap_usd == pytest.approx(0.5)     # exactly what is left


async def test_two_grants_never_promise_the_same_reserve(policy, clock):
    policy["allowance"] = {**TABLE, "owner_direct_reserve_usd": 1.0, "per_hour_usd": 5.0}
    await share_used()
    await sl.grant("q1", "ouroboros:g1", 0.6)                                      # 0.90 of the 1.00
    with pytest.raises(sg.GrantRefused, match="reserve"):
        await sl.grant("q2", "ouroboros:g2", 0.2)
    clock["at"] += 7200                                                            # q1 ended unspent
    assert (await sl.grant("q2", "ouroboros:g2", 0.2)).cap_usd == pytest.approx(0.3)


async def test_an_ended_grants_spending_still_counts_against_the_reserve(policy, clock):
    policy["allowance"] = {**TABLE, "owner_direct_reserve_usd": 1.0, "per_hour_usd": 5.0}
    await share_used()
    await sl.grant("q1", "ouroboros:g1", 0.6)
    await spend(0.8, job=OV, task=op())
    clock["at"] += 7200
    with pytest.raises(sg.GrantRefused, match="reserve"):
        await sl.grant("q2", "ouroboros:g2", 0.3)


async def test_the_engine_still_waits_while_the_owner_is_served(policy, clock):
    policy["spend_pools"] = pools(yields_to_live_s=120)
    await share_used()
    await sl.grant("q1", "ouroboros:g1", 0.12)
    await spend(0.01)
    clock["at"] += 1
    assert (await refused(0.12, job=OV, task=op())).waits_s == pytest.approx(119)


# -- late, twice, or for nothing -------------------------------------------------------------------------------

async def test_a_late_yes_after_the_day_opened_again_leaves_the_reserve_alone(clock):
    await share_used()
    await sl.grant("q1", "ouroboros:g1", 0.12)
    clock["at"] = MIDNIGHT
    await sl.grant("q2", "ouroboros:g1", 0.12)
    await spend(0.12, job=OV, task=op())
    assert await sl.granted_spend("q1") == await sl.granted_spend("q2") == 0.0


async def test_the_same_yes_twice_is_one_grant():
    await share_used()
    first = await sl.grant("q1", "ouroboros:g1", 0.12)
    assert await sl.grant("q1", "ouroboros:g1", 0.12) == first
    await spend(0.18, job=OV, task=op())
    assert await sl.granted_spend("q1") == pytest.approx(0.18)
    assert isinstance(await refused(0.01, job=OV, task=op()), sl.PoolExhausted)


async def test_a_yes_answers_only_the_job_it_was_asked_for():
    await sl.grant("q1", "ouroboros:g1", 0.12)
    with pytest.raises(sg.GrantRefused, match="another job"):
        await sl.grant("q1", "ouroboros:g2", 0.12)


async def test_an_expired_or_withdrawn_grant_pays_for_nothing(clock):
    await share_used()
    await sl.grant("q1", "ouroboros:g1", 0.12)
    clock["at"] += 7200
    assert isinstance(await refused(0.12, job=OV, task=op()), sl.PoolExhausted)
    await sl.grant("q2", "ouroboros:g1", 0.12)
    assert await sl.withdraw("ouroboros:g1") == 1 and await sl.withdraw("ouroboros:g1") == 0
    assert isinstance(await refused(0.12, job=OV, task=op()), sl.PoolExhausted)


async def test_a_grant_outlives_a_crash_and_a_lost_call_counts_as_spent(clock):
    await share_used()
    await sl.grant("q1", "ouroboros:g1", 0.12)
    await spend(0.12, job=OV, task=op(), settle=False)
    await sl.close_ledger()
    clock["at"] += sl.hold_ttl_s()
    assert isinstance(await refused(0.12, job=OV, task=op()), sl.PoolExhausted)
    assert await sl.granted_spend("q1") == pytest.approx(0.12)
    await spend(0.05, job=OV, task=op())


@pytest.mark.parametrize("bad", [None, {}, {"drift_factor": 0.9, "ttl_s": 60}, {"drift_factor": 1.5, "ttl_s": 0},
                                 {"drift_factor": "x", "ttl_s": 60}, {"drift_factor": float("inf"), "ttl_s": 60}])
async def test_without_a_rule_for_grants_there_are_none(policy, bad):
    policy["allowance"] = {**TABLE, "grant": bad}
    with pytest.raises(sg.GrantRefused, match="policy"):
        await sl.grant("q1", "ouroboros:g1", 0.12)
    policy["allowance"] = {}
    with pytest.raises(sg.GrantRefused, match="policy"):
        await sl.grant("q1", "ouroboros:g1", 0.12)


@pytest.mark.parametrize("quoted", [0.0, -1.0, float("nan"), float("inf")])
async def test_a_quote_is_an_amount(quoted):
    with pytest.raises(sg.GrantRefused, match="amount"):
        await sl.grant("q1", "ouroboros:g1", quoted)


# -- when a refused call can be paid for ----------------------------------------------------------------------

def test_the_hour_opens_when_enough_of_it_is_old_enough():
    rows = [(100.0, 1.0), (200.0, 0.5), (300.0, 2.0)]
    for usd, at in ((0.4, 1000.0), (1.0, 3700.0), (1.6, 3800.0), (3.9, 3900.0), (4.0, 3900.0), (4.1, None)):
        assert sw.hour_opens_at(rows, usd, 4.0, 1000.0) == at, usd


def test_an_amount_that_fits_only_by_a_rounding_waits_and_a_whole_limit_fits_an_empty_window():
    assert sw.fits(0.0, 2.0, 2.0) and sw.fits(1.0, 0.9, 2.0)
    assert not sw.fits(1.0, 1.0, 2.0 + 1e-10) and not sw.fits(0.0, 2.1, 2.0)


def test_the_hours_calls_are_read_oldest_first_whatever_order_they_were_written_in():
    import sqlite3
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE holds (created_at, state, reserved_usd, actual_usd)")
    db.executemany("INSERT INTO holds VALUES (?, ?, ?, ?)", [
        (300.0, "settled", 9.0, 2.0), (100.0, "held", 1.0, None), (50.0, "released", 5.0, 0.0), (200.0, "lapsed", 0.5, 0.5),
        (0.0, "settled", 7.0, 7.0)])
    assert sa.hour_rows(db, 3600.0, held="held", counted=("settled", "lapsed")) == [(100.0, 1.0), (200.0, 0.5), (300.0, 2.0)]


async def test_the_owners_part_of_the_day_is_kept_over_every_provider(policy, clock):
    policy["spend_pools"] = pools(daily_cap_usd=None)
    await sl.settle(await sl.reserve("doubleword", "m", job=LIVE, usd=2.8), 2.8)
    clock["at"] += 3600
    assert await sl.opening("claude", job=OV, usd=0.5) == sw.Opening(MIDNIGHT, "share")


async def test_the_opening_is_the_latest_of_every_limit_the_call_would_pass(clock, policy):
    assert await sl.opening("claude", job=OV, usd=0.5) == sw.Opening(NOON, "")
    await share_used()
    assert await sl.opening("claude", job=OV, usd=0.5) == sw.Opening(MIDNIGHT, "share")
    assert await sl.opening("claude", job=LIVE, usd=0.5) == sw.Opening(NOON, "")
    clock["at"] += 60
    await spend(1.5)
    assert await sl.opening("claude", job=LIVE, usd=1.0) == sw.Opening(NOON + 3600, "hour")
    assert await sl.opening("claude", job=LIVE, usd=2.0) == sw.Opening(MIDNIGHT, "day")
    policy["allowance"] = {**TABLE, "per_month_usd": {"soft": 1.0, "hard": 4.0}}
    assert await sl.opening("claude", job=LIVE, usd=1.0) == sw.Opening(JANUARY, "month")


async def test_at_the_opening_the_call_is_taken_and_not_a_moment_before(clock):
    for minute in range(4):
        clock["at"] = NOON + 60 * minute
        await spend(0.9)
    found = await sl.opening("claude", job=LIVE, usd=1.0)
    assert found == sw.Opening(NOON + 3600, "hour")
    clock["at"] = found.at - 0.001
    await refused(1.0)
    clock["at"] = found.at
    await spend(1.0)


@pytest.mark.parametrize("usd, job, limit", [(4.5, LIVE, "hour"), (2.5, OV, "share")])
async def test_a_call_dearer_than_the_limit_itself_never_opens(usd, job, limit):
    assert await sl.opening("claude", job=job, usd=usd) == sw.Opening(None, limit)


async def test_an_operation_at_its_dollar_is_not_helped_by_waiting():
    await spend(0.8, job=OV, task=op())
    assert await sl.opening("claude", job=OV, usd=0.3, task=op()) == sw.Opening(None, "op")
    assert (await sl.opening("claude", job=OV, usd=0.2, task=op())).at == NOON


async def test_the_providers_own_day_counts_and_so_does_what_it_keeps(policy):
    policy["spend_pools"] = {**pools(daily_cap_usd=None), "provider_daily_cap_usd": 3.0}
    await spend(0.6)
    assert await sl.opening("claude", job=OV, usd=0.5) == sw.Opening(MIDNIGHT, "share")
    assert await sl.opening("claude", job=LIVE, usd=2.5) == sw.Opening(MIDNIGHT, "day")
    assert await sl.opening("claude", job=LIVE, usd=3.5) == sw.Opening(None, "day")


async def test_without_an_allowance_nothing_opens(policy):
    policy["allowance"] = {}
    assert await sl.opening("claude", job=LIVE, usd=0.1) == sw.Opening(None, "policy")


def test_the_next_day_and_month_start_on_the_budgets_own_clock(monkeypatch):
    monkeypatch.setenv(sl.BUDGET_TZ_ENV, "America/Los_Angeles")
    spring = datetime(2027, 3, 14, 9, tzinfo=timezone.utc).timestamp()              # 1 AM, the day clocks go forward
    assert sl.next_day_at(spring) == datetime(2027, 3, 15, 7, tzinfo=timezone.utc).timestamp()
    assert sl.next_month_at(NOON) == datetime(2027, 1, 1, 8, tzinfo=timezone.utc).timestamp()
    assert sl.next_month_at(spring) == datetime(2027, 4, 1, 7, tzinfo=timezone.utc).timestamp()


def test_the_shipped_rule_leaves_room_for_the_quoted_call(policy):
    from backend.core import spend_estimate
    policy.clear()
    rule = sg.rule()
    assert rule is not None and rule.drift_factor >= spend_estimate.policy().reserve_safety_factor > 1.0


# -- what a call is held at ------------------------------------------------------------------------------------

@pytest.mark.parametrize("factor, held", [(1.25, 0.125), (1.0, 0.1), (50.0, 1.0)])
async def test_a_call_is_held_above_its_prediction_and_never_above_its_ceiling(policy, monkeypatch, factor, held):
    from types import SimpleNamespace

    from backend.core import spend_estimate as se
    monkeypatch.setattr(se, "_predicted", lambda *a: asyncio.sleep(0, (0, 100, se.PRIOR, 0)))
    policy["allocator"] = {**policy_file.sections()["allocator"], "reserve_safety_factor": factor}
    price = SimpleNamespace(provider="claude", model="m", upper_bound=lambda _p, out, *_: out / 1000)
    found = await se.estimate(price, job=OV, prompt_tokens=0, max_output_tokens=1000)
    assert (found.usd, found.ceiling_usd) == (pytest.approx(held), 1.0)


@pytest.mark.parametrize("bad", [0.99, float("inf"), None, "x"])
def test_without_a_sound_factor_every_call_is_held_at_its_ceiling(policy, bad):
    from backend.core import spend_estimate as se
    policy["allocator"] = {**policy_file.sections()["allocator"], "reserve_safety_factor": bad}
    assert se.policy() == se.Policy()
