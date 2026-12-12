"""A session's spend is what the spend ledger says its process spent -- nothing scraped, nothing missed.

2026-12-06: the cockpit's footer showed $0.00 beside real spend. The battle
test's tracker was filled by polling two attributes of two provider objects,
so a paid call made by anything else never reached it. The ledger holds every
paid call (it is where the daily caps are counted): the tracker follows it.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import time

import pytest

from backend.core import spend_ledger as sl
from backend.core.ouroboros.battle_test.cost_tracker import CostTracker
from backend.core.ouroboros.governance import paid_lanes


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    for env in ("JARVIS_CLAUDE_DAILY_CAP_USD", "JARVIS_DW_DAILY_CAP_USD", sl.BUDGET_TZ_ENV, "JARVIS_SPEND_HOLD_TTL_S",
                "JARVIS_CLAUDE_ENABLED", "JARVIS_DW_ENABLED", paid_lanes.MASTER_ENV,
                "JARVIS_PROVIDER_CLAUDE_DISABLED", "JARVIS_PROVIDER_DOUBLEWORD_DISABLED"):
        monkeypatch.delenv(env, raising=False)
    yield path
    asyncio.run(sl.close_ledger())


def run(coro):
    return asyncio.run(coro)


def _insert(path, **over):
    row = {"id": f"h-{time.time_ns()}", "provider": "claude", "model": "m", "job": "t", "mode": "realtime",
           "day": sl.budget_day(), "reserved_usd": 1.5, "actual_usd": 1.5, "state": "settled",
           "owner_pid": os.getpid(), "owner_started_at": 123.0, "created_at": time.time(),
           "expires_at": time.time() + 600, "closed_at": time.time(), "detail": ""}
    row.update(over)
    db = sqlite3.connect(str(path))
    db.execute(f"INSERT INTO holds ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
    db.commit()
    db.close()


# -- the ledger's read ---------------------------------------------------------------------------------------

def test_a_process_that_spent_nothing_has_no_spend(ledger):
    assert run(sl.owner_spend()) == {}


def test_spend_is_what_was_settled_by_provider_and_what_is_held_or_released_is_not(ledger):
    async def go():
        first = await sl.reserve("claude", "claude-haiku-5-5", job="t:generate", usd=0.60)
        assert await sl.owner_spend() == {}                                # held: not spent
        await sl.settle(first, 0.1785)
        second = await sl.reserve("claude", "claude-haiku-5-5", job="t:review", usd=0.40)
        await sl.settle(second, 0.069)
        dw = await sl.reserve("doubleword", "zai-org/GLM-5.3", job="t:plan", usd=0.30)
        await sl.settle(dw, 0.01)
        dropped = await sl.reserve("doubleword", "zai-org/GLM-5.3", job="t:plan", usd=0.30)
        await sl.release(dropped, "never sent")
        await sl.reserve("claude", "claude-haiku-5-5", job="t", usd=0.25)  # left held
        return await sl.owner_spend()
    spent = run(go())
    assert spent == {"claude": pytest.approx(0.2475), "doubleword": pytest.approx(0.01)}


def test_another_process_and_an_earlier_one_with_this_pid_are_not_this_process(ledger):
    async def go():
        mine = await sl.reserve("claude", "claude-haiku-5-5", job="t", usd=0.50)
        await sl.settle(mine, 0.20)
    run(go())
    from backend.core.process_identity import process_started_at
    _insert(ledger, owner_pid=os.getpid() + 1, actual_usd=3.0)             # another process
    _insert(ledger, owner_pid=os.getpid() + 1, actual_usd=6.0,             # another process started at the same instant
            owner_started_at=process_started_at(os.getpid()))
    _insert(ledger, owner_pid=os.getpid(), owner_started_at=123.0, actual_usd=4.0)   # this pid, an earlier life
    _insert(ledger, owner_pid=os.getpid(), owner_started_at=None, actual_usd=5.0)    # this pid, life unknown
    assert run(sl.owner_spend()) == {"claude": pytest.approx(0.20)}


def _expire_every_hold(path):
    db = sqlite3.connect(str(path))
    db.execute("UPDATE holds SET expires_at = ?", (time.time() - 1,))
    db.commit()
    db.close()


def test_a_lapsed_hold_counts_at_what_it_reserved_and_a_late_settle_corrects_it(ledger):
    async def go():
        hold = await sl.reserve("claude", "claude-haiku-5-5", job="t", usd=0.80)
        _expire_every_hold(ledger)
        await sl.standing("claude")                                        # a write path lapses it
        lapsed = await sl.owner_spend()
        await sl.settle(hold, 0.30)
        return lapsed, await sl.owner_spend()
    lapsed, settled = run(go())
    assert lapsed == {"claude": pytest.approx(0.80)} and settled == {"claude": pytest.approx(0.30)}


def test_the_read_lapses_nothing_and_writes_nothing(ledger):
    async def go():
        await sl.reserve("claude", "claude-haiku-5-5", job="t", usd=0.80)
        _expire_every_hold(ledger)
        return await sl.owner_spend()
    assert run(go()) == {}
    db = sqlite3.connect(str(ledger))
    assert db.execute("SELECT state FROM holds").fetchall() == [("held",)]
    db.close()


def test_spend_is_this_processes_on_any_day(ledger):
    async def go():
        hold = await sl.reserve("claude", "claude-haiku-5-5", job="t", usd=0.50)
        await sl.settle(hold, 0.20)
    run(go())
    db = sqlite3.connect(str(ledger))
    db.execute("UPDATE holds SET day = '2001-01-01'")
    db.commit()
    db.close()
    assert run(sl.owner_spend()) == {"claude": pytest.approx(0.20)}


# -- the tracker follows its source --------------------------------------------------------------------------

def test_the_tracker_takes_the_sources_whole_figures_not_their_sum():
    tracker = CostTracker(budget_usd=1.0)
    tracker.observe({"claude": 0.10})
    tracker.observe({"claude": 0.10})                                      # the same whole figure: nothing more
    tracker.observe({"claude": 0.25, "doubleword": 0.01})
    assert tracker.total_spent == pytest.approx(0.26)
    assert tracker.breakdown == {"claude": pytest.approx(0.25), "doubleword": pytest.approx(0.01)}
    assert tracker.remaining == pytest.approx(0.74) and not tracker.budget_event.is_set()


def test_a_figure_that_falls_lowers_the_tracker():
    tracker = CostTracker(budget_usd=1.0)
    tracker.observe({"claude": 0.80})
    tracker.observe({"claude": 0.30})                                      # a lapsed hold settled late
    assert tracker.total_spent == pytest.approx(0.30) and tracker.breakdown == {"claude": pytest.approx(0.30)}


def test_a_provider_the_source_no_longer_names_keeps_its_figure():
    tracker = CostTracker(budget_usd=1.0)
    tracker.observe({"claude": 0.20, "doubleword": 0.05})
    tracker.observe({"claude": 0.30})
    assert tracker.total_spent == pytest.approx(0.35)


def test_what_was_recorded_or_loaded_otherwise_stays_beside_the_source(tmp_path):
    kept = tmp_path / "cost.json"
    first = CostTracker(budget_usd=5.0, persist_path=kept)
    first.record("claude", 1.0)
    first.save()
    resumed = CostTracker(budget_usd=5.0, persist_path=kept)               # an earlier process's spend
    resumed.observe({"claude": 0.25})
    resumed.record("gcp", 0.5)
    resumed.observe({"claude": 0.20})
    assert resumed.total_spent == pytest.approx(1.70)
    assert resumed.breakdown == {"claude": pytest.approx(1.20), "gcp": pytest.approx(0.5)}


@pytest.mark.parametrize("bad", [True, "0.5", None, -0.01, float("nan"), float("inf")])
def test_a_figure_that_is_not_a_finite_amount_is_ignored(bad):
    tracker = CostTracker(budget_usd=1.0)
    tracker.observe({"claude": 0.10})
    tracker.observe({"claude": bad, "doubleword": 0.02})
    assert tracker.total_spent == pytest.approx(0.12) and tracker.breakdown["claude"] == pytest.approx(0.10)


def test_zero_is_a_figure():
    tracker = CostTracker(budget_usd=1.0)
    tracker.observe({"claude": 0.10})
    tracker.observe({"claude": 0})
    assert tracker.total_spent == 0.0 and tracker.breakdown["claude"] == 0.0


def test_a_correction_never_takes_the_tracker_below_nothing():
    tracker = CostTracker(budget_usd=1.0)
    tracker.observe({"claude": 0.50})
    tracker._total_spent = 0.10                                            # something else lowered it
    tracker._breakdown["claude"] = 0.10
    tracker.observe({"claude": 0.0})
    assert tracker.total_spent == 0.0 and tracker.breakdown["claude"] == 0.0


def test_reaching_the_budget_fires_the_event_once_and_exactly_at_it(caplog):
    tracker = CostTracker(budget_usd=0.50)
    tracker.observe({"claude": 0.4999})
    assert not tracker.budget_event.is_set()
    caplog.set_level("WARNING")
    tracker.observe({"claude": 0.50})
    assert tracker.budget_event.is_set() and caplog.text.count("exhausted") == 1
    tracker.observe({"claude": 0.60})
    assert caplog.text.count("exhausted") == 1


def test_an_empty_look_still_says_a_budget_already_passed():
    tracker = CostTracker(budget_usd=0.50)
    tracker._total_spent = 0.75
    tracker.observe({})
    assert tracker.budget_event.is_set()


# -- the harness reads the ledger ----------------------------------------------------------------------------

def _harness(tmp_path):
    from backend.core.ouroboros.battle_test.harness import BattleTestHarness, HarnessConfig
    return BattleTestHarness(HarnessConfig(repo_path=tmp_path, session_dir=tmp_path / "session",
                                           notebook_output_dir=tmp_path / "notebooks"))


def test_a_paid_call_no_provider_object_knows_of_reaches_the_tracker_and_the_footer(ledger, tmp_path):
    from backend.core.ouroboros.battle_test.status_line import StatusLineBuilder
    harness = _harness(tmp_path)
    harness._governed_loop_service = None                                  # no provider objects at all

    async def go():
        hold = await sl.reserve("claude", "claude-haiku-5-5", job="t:docstring", usd=0.60)
        await sl.settle(hold, 0.1785)
        await harness._observe_ledger_spend()
    run(go())
    assert harness._cost_tracker.total_spent == pytest.approx(0.1785)
    assert harness._cost_tracker.breakdown == {"claude": pytest.approx(0.1785)}
    snap = StatusLineBuilder(cost_tracker=harness._cost_tracker).snapshot()
    assert snap.cost_spent_usd == pytest.approx(0.1785)


def test_looking_twice_counts_once(ledger, tmp_path):
    harness = _harness(tmp_path)

    async def go():
        hold = await sl.reserve("doubleword", "zai-org/GLM-5.3", job="t:plan", usd=0.30)
        await sl.settle(hold, 0.02)
        for _ in range(3):
            await harness._observe_ledger_spend()
    run(go())
    assert harness._cost_tracker.total_spent == pytest.approx(0.02)


def test_a_ledger_that_cannot_be_read_leaves_the_tracker_and_never_raises(ledger, tmp_path, monkeypatch):
    harness = _harness(tmp_path)
    harness._cost_tracker.observe({"claude": 0.10})

    async def broken():
        raise sqlite3.OperationalError("locked")
    monkeypatch.setattr(sl, "owner_spend", broken)
    run(harness._observe_ledger_spend())
    assert harness._cost_tracker.total_spent == pytest.approx(0.10)


def test_the_poller_looks_at_the_ledger_each_interval_and_scrapes_no_provider(tmp_path, monkeypatch):
    import inspect
    from backend.core.ouroboros.battle_test import harness as module
    harness = _harness(tmp_path)
    looks, sleeps = [], []

    async def look():
        looks.append(len(sleeps))

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 3:
            raise asyncio.CancelledError
    monkeypatch.setattr(harness, "_observe_ledger_spend", look)
    monkeypatch.setattr(module.asyncio, "sleep", sleep)
    run(harness._monitor_provider_costs())
    assert looks == [1, 2, 3]                                              # after each wait, never before the first
    source = inspect.getsource(module.BattleTestHarness._monitor_provider_costs) + inspect.getsource(
        module.BattleTestHarness._observe_ledger_spend)
    code = "\n".join(line for line in source.splitlines() if "``" not in line)
    assert "get_stats" not in code and "_daily_spend" not in code and "owner_spend" in code
