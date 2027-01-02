"""What is spent of the allowance, as a person reads it: ``core.spend_view``, ``/budget`` and the hint line's facts."""
from __future__ import annotations

import asyncio
import dataclasses
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from backend.core import policy_file, spend_allowance as sa, spend_ledger as sl, spend_view as sv
from backend.core.ouroboros.battle_test.harness import BattleTestHarness
from backend.core.ouroboros.governance import paid_lanes
from backend.core.ouroboros.ui import cockpit_live, cockpit_sources as cs
from backend.core.ouroboros.ui.cockpit_hints import hint_state
from backend.core.ouroboros.ui.cockpit_view_model import CockpitViewModel, HintFacts, Money

NOON = datetime(2026, 12, 15, 12, tzinfo=timezone.utc).timestamp()
MIDNIGHT = datetime(2026, 12, 16, tzinfo=timezone.utc).timestamp()
TABLE = {"per_day_usd": 5.0, "per_hour_usd": 4.0, "per_op_usd": 1.0, "per_month_usd": {"soft": 6.0, "hard": 9.0},
         "owner_direct_reserve_usd": 2.0}
RULE = {"near_fraction": 0.8, "spent_left_usd": 0.02, "read_s": 5.0}


def pools(**engine):
    return {"default": "live_interactive", "provider_daily_cap_usd": 100.0,
            "pools": {"live_interactive": {}, "engine": {"jobs": ["ouroboros"], "daily_cap_usd": 2.0, **engine}}}


@pytest.fixture(autouse=True)
def policy(tmp_path, monkeypatch):
    state = {"allowance": {**TABLE}, "spend_pools": pools()}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: state[name] if name in state else real(name))
    monkeypatch.setattr(sl, "ledger_path", lambda: tmp_path / "sp end#1" / "ledger.db")
    monkeypatch.setattr(sl.time, "time", lambda: NOON)
    for env in (sl.BUDGET_TZ_ENV, "JARVIS_CLAUDE_ENABLED", "JARVIS_DW_ENABLED", paid_lanes.MASTER_ENV):
        monkeypatch.delenv(env, raising=False)
    sa.reset_for_tests()
    yield state
    asyncio.run(sl.close_ledger())
    sa.reset_for_tests()


async def spend(usd, job="voice_fast:turn", settle=True, provider="claude"):
    hold = await sl.reserve(provider, "m", job=job, usd=usd)
    if settle:
        await sl.settle(hold, usd)


async def test_finishing_money_used_today_is_shown_and_none_is_not_mentioned(policy):
    policy["allowance"]["finish"] = {"extra_usd": 0.5}
    policy["spend_pools"] = pools(keeps_for_live_usd=2.0, task_profile="ouroboros_goal")
    assert "finishing money" not in "\n".join(sv.lines(sv.read(NOON)))
    for name, usd in (("ouroboros:a", 1.0), ("ouroboros:b", 1.0), ("ouroboros:a", 0.2), ("ouroboros:c", 0.1)):
        task = sl.TaskCaps(name, 9.0, 9.0, 40, scope="ouroboros_goal", finishing=True)
        await sl.settle(await sl.reserve("claude", "m", job="ouroboros:repair", usd=usd, task=task), usd)
    text = "\n".join(sv.lines(sv.read(NOON)))
    assert "finishing money $0.30 by 2 jobs" in text and "at most $1.00, $0.50 more once if it is getting closer" in text
    assert sv.read(MIDNIGHT + 60).finishing == (0, 0.0)
    policy["allowance"].pop("finish")
    assert "more once" not in "\n".join(sv.lines(sv.read(NOON)))


# -- reading ---------------------------------------------------------------------------------------------------

async def test_the_reading_is_the_ledgers_spent_and_held_and_the_engines_own_share():
    await spend(0.5)
    await spend(0.25, settle=False, provider="doubleword")
    await spend(1.0, job="ouroboros:generation")
    await spend(0.5, job="ouroboros", settle=False)
    found = sv.read(NOON)
    assert (found.used, found.engine_usd, found.engine_limit_usd) == (sa.Used(2.25, 2.25, 2.25), 1.5, 2.0)
    assert found.engine_left_usd == 0.5 and found.new_day_at == MIDNIGHT


async def test_what_the_owner_used_leaves_the_engine_less_and_never_less_than_nothing():
    await spend(2.75)
    assert sv.read(NOON).engine_left_usd == 0.25                    # $3.00 of the day is the most it may see used
    await spend(1.0)
    assert sv.read(NOON).engine_left_usd == 0.0


def test_the_engines_share_is_the_smaller_of_its_pools_and_the_days(policy):
    for cap, want in ((2.0, 2.0), (4.0, 3.0), (None, 3.0)):
        policy["spend_pools"] = pools(daily_cap_usd=cap)
        assert sv.read(NOON).engine_limit_usd == want
    for undivided in ({"default": "live", "pools": {"live": {}}}, {}):
        policy["spend_pools"] = undivided
        assert sv.read(NOON).engine_limit_usd == 3.0


def test_reading_an_absent_ledger_makes_none():
    found = sv.read(NOON)
    assert found.used == sa.Used(0.0, 0.0, 0.0) and found.engine_usd == 0.0 and not sl.ledger_path().parent.exists()


async def test_reading_changes_nothing_not_even_a_hold_that_is_overdue():
    await spend(1.0, settle=False)
    before = sl.ledger_path().read_bytes()
    assert sv.read(NOON + 7200).used.day_usd == 1.0
    held = (await sl.standing("claude")).held_usd
    assert sl.ledger_path().read_bytes() == before and held == 1.0


@pytest.mark.parametrize("broken", ["policy", "ledger"])
def test_what_cannot_be_read_is_no_figure(policy, broken):
    if broken == "policy":
        policy["allowance"] = {}
    else:
        sl.ledger_path().parent.mkdir()
        sl.ledger_path().write_text("not a database, not even close to being one")
    assert sv.read(NOON) is None


def test_the_ledger_is_opened_to_read_and_an_allowance_that_does_not_hold_opens_nothing(policy, monkeypatch):
    sl.ledger_path().parent.mkdir()
    sl.ledger_path().touch()
    opened, real = [], sv.sqlite3.connect
    monkeypatch.setattr(sv.sqlite3, "connect", lambda name, **more: opened.append(name) or real(name, **more))
    sv.read(NOON)
    assert len(opened) == 1 and opened[0].endswith("?mode=ro")
    policy["allowance"] = {}
    sa.reset_for_tests()
    assert sv.read(NOON) is None and len(opened) == 1


@pytest.mark.parametrize("env, zone, at, said", [
    ("", "America/Los_Angeles", datetime(2026, 12, 16, 8, tzinfo=timezone.utc), "12:00 AM PST"),
    ("", None, datetime(2026, 12, 16, 0, tzinfo=timezone.utc), "12:00 AM UTC"),
    ("", "Not/AZone", datetime(2026, 12, 16, 0, tzinfo=timezone.utc), "12:00 AM UTC"),
    ("America/New_York", "America/Los_Angeles", datetime(2026, 12, 16, 5, tzinfo=timezone.utc), "12:00 AM EST")])
def test_a_new_day_starts_at_midnight_in_the_budgets_own_zone(policy, monkeypatch, env, zone, at, said):
    monkeypatch.setenv(sl.BUDGET_TZ_ENV, env)
    policy["allowance"]["day_zone"] = zone
    found = sv.read(NOON)
    assert found.new_day_at == at.timestamp() and sv.clock_time(found.new_day_at) == said


def test_the_shipped_day_starts_at_midnight_pacific_in_winter_and_in_summer(policy):
    policy.clear()
    for utc, day, starts in (((2026, 12, 16, 7, 59), "2026-12-15", "12:00 AM PST"), ((2026, 12, 16, 8, 0), "2026-12-16", "12:00 AM PST"),
                             ((2027, 7, 2, 6, 59), "2027-07-01", "12:00 AM PDT"), ((2027, 7, 2, 7, 0), "2027-07-02", "12:00 AM PDT")):
        at = datetime(*utc, tzinfo=timezone.utc).timestamp()
        assert sl.budget_day(at) == day and sv.clock_time(sl.next_day_at(at)) == starts
    assert sv.clock_time(NOON + 5400) == "5:30 AM PST"             # no leading zero


def test_a_policy_that_cannot_be_read_ends_days_at_utc_midnight(monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: (_ for _ in ()).throw(OSError("gone")))
    assert sl.budget_day(NOON + 43199) == "2026-12-15" and sl.budget_day(NOON + 43200) == "2026-12-16"


def test_a_reading_is_kept_until_it_is_old():
    now, taken = [0.0], []
    watch = sv.Watch(5.0, take=lambda: taken.append(now[0]) or len(taken), clock=lambda: now[0])
    seen = []
    for now[0] in (0.0, 4.9, 5.0, 9.9, 10.0):
        seen.append(watch())
    assert seen == [1, 1, 2, 2, 3]


# -- /budget ---------------------------------------------------------------------------------------------------

def reading(engine=0.0, day=0.0, month=0.0, limit=2.0):
    return sv.Reading(sa.parse(TABLE), sa.Used(day, 0.5, month), engine, limit, MIDNIGHT)


def test_budget_lists_every_limit_from_the_policy():
    text = "\n".join(sv.lines(reading(engine=0.25, day=1.5, month=3.0)))
    for said in ("$1.50 of $5.00", "$0.50 of $4.00", "$3.00 of $9.00", "told at $6.00", "$0.25 of $2.00",
                 "$2.00 a day is kept for you", "at most $1.00", f"starts at {sv.clock_time(MIDNIGHT)}"):
        assert said in text


def _harness():
    h = BattleTestHarness.__new__(BattleTestHarness)
    h.printed = []
    h._repl_print = h.printed.append
    h._cost_tracker, h._config = SimpleNamespace(total_spent=0.1), SimpleNamespace(cost_cap_usd=1.0)
    return h


def test_the_command_prints_the_session_and_then_the_allowance(policy):
    h = _harness()
    h._repl_cmd_budget("/budget")
    assert "$0.1000 / $1.00" in h.printed[0] and "of $5.00" in h.printed[1] and len(h.printed) == 7
    policy["allowance"] = {}
    sa.reset_for_tests()
    h = _harness()
    h._repl_cmd_budget("/budget")
    assert "could not be read" in h.printed[1] and len(h.printed) == 2


# -- the hint line ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("found,want", [
    (reading(engine=1.59), {}),
    (reading(engine=1.6), {"near_cap": Money(1.6, 2.0)}),
    (reading(engine=1.5, day=2.75), {"near_cap": Money(1.75, 2.0)}),        # the owner's spending took its room
    (reading(engine=1.98), {"near_cap": Money(1.98, 2.0)}),
    (reading(engine=1.99), {"autonomous_spent_resumes": "12:00 AM UTC"}),
    (reading(month=6.0), {}),
    (reading(month=6.5), {"month_past_soft": Money(6.5, 9.0)}),
])
def test_the_money_facts(found, want):
    got = cs.money_facts(found, RULE)
    assert got.pop("today") == Money(found.engine_usd, found.engine_limit_usd)     # said in every state
    assert {k: dataclasses.astuple(v) if isinstance(v, Money) else v for k, v in got.items()} == {
        k: pytest.approx(dataclasses.astuple(v)) if isinstance(v, Money) else v for k, v in want.items()}


def test_a_models_name_fits_the_status_bar():
    from backend.core.ouroboros.battle_test import status_line
    assert status_line._short_model("vendor/" + "m" * 60) == "m" * 28


def test_a_budget_with_exactly_the_last_amount_left_is_not_spent_yet():
    assert cs.money_facts(reading(engine=1.5), {**RULE, "spent_left_usd": 0.5}) == {"today": Money(1.5, 2.0)}


def test_nothing_is_said_of_what_is_not_known():
    assert cs.money_facts(None, RULE) == cs.money_facts(reading(engine=2.0), None) == {}


@pytest.mark.parametrize("bad", [None, {}, {**RULE, "near_fraction": 1}, {**RULE, "near_fraction": 0},
                                 {**RULE, "spent_left_usd": 0}, {**RULE, "read_s": 0}, {**RULE, "read_s": "x"}])
def test_a_rule_that_does_not_hold_shows_no_money_state(policy, bad):
    policy["cockpit"] = {"budget": bad}
    assert cs.budget_hints() is None and cs.BudgetFacts(lambda: reading(engine=2.0))() == {}


def test_the_rule_that_ships_holds_and_the_facts_come_from_the_ledger():
    assert cs.budget_hints() == {"near_fraction": 0.8, "spent_left_usd": 0.02, "read_s": 5.0}
    assert cs.BudgetFacts(lambda: reading(engine=2.0))() == {
        "today": Money(2.0, 2.0), "autonomous_spent_resumes": sv.clock_time(MIDNIGHT)}
    assert set(cs.BudgetFacts()()) == {"today"}                                 # its own watch, over an unspent ledger


def test_the_month_is_said_as_a_person_reads_it():
    vm = CockpitViewModel(hints=HintFacts(month_past_soft=Money(51.2, 75.0)))
    assert hint_state(vm)[2:] == ("month_soft", ("$51.20 spent this month", "paid calls stop at $75.00"))


def test_the_running_cockpit_carries_the_money_facts():
    facts = {"near_cap": Money(1.6, 2.0)}
    found = cockpit_live.cockpit_mode.resolve()[1]
    live = cockpit_live.CockpitLive("shadow", found, roster=lambda: [], budget=lambda: facts)
    live.refresh()
    assert live.vm.hints.near_cap == Money(1.6, 2.0)
    facts.clear()
    assert live.refresh() is True and live.vm.hints.near_cap is None
