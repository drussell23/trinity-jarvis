"""Named pools over the one spend ledger (``backend.core.spend_pools``,
enforced in ``spend_ledger.reserve``'s own transaction): the self-development
engine and a benchmark each spend from a share of the day, leave the runway
live use needs, and wait while the user is being served."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.core import spend_ledger as sl  # noqa: E402
from backend.core import spend_pools as sp  # noqa: E402
from backend.core.ouroboros.governance import paid_lanes  # noqa: E402
from backend.core.spend_allowance import Allowance

UNLIMITED = Allowance(*[float("inf")] * 5, 0.0)

LIVE, OV, BENCH = "voice_fast:turn", "ouroboros:generation", "voice_fast:benchmark"


def declared(**over):
    pools = {"live_interactive": {},
             "benchmark": {"jobs": ["voice_fast:benchmark"], "daily_cap_usd": 0.50, "keeps_for_live_usd": 1.00},
             "ouroboros_autonomous": {"jobs": ["ouroboros"], "daily_cap_usd": 2.00, "keeps_for_live_usd": 2.00,
                                      "yields_to_live_s": 120, "task_profile": "ouroboros_goal"}}
    for name, change in over.items():
        pools[name] = {**pools.get(name, {}), **change}
    return {"default": "live_interactive", "pools": pools}


@pytest.fixture
def ledger(tmp_path, monkeypatch):
    path = tmp_path / "spend" / "ledger.db"
    monkeypatch.setattr(sl, "ledger_path", lambda: path)
    monkeypatch.setattr("backend.core.spend_allowance.current", lambda: UNLIMITED)    # test_spend_allowance's subject
    for env in ("JARVIS_CLAUDE_DAILY_CAP_USD", "JARVIS_DW_DAILY_CAP_USD", sl.BUDGET_TZ_ENV, "JARVIS_SPEND_HOLD_TTL_S",
                "JARVIS_CLAUDE_ENABLED", "JARVIS_DW_ENABLED", paid_lanes.MASTER_ENV,
                "JARVIS_PROVIDER_CLAUDE_DISABLED", "JARVIS_PROVIDER_DOUBLEWORD_DISABLED"):
        monkeypatch.delenv(env, raising=False)
    sp.reset_for_tests()
    yield path
    asyncio.run(sl.close_ledger())
    sp.reset_for_tests()


@pytest.fixture
def policy(monkeypatch):
    from backend.core import policy_file
    state = {"spend_pools": declared()}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: state[name] if name in state else real(name))
    return state


def run(coro):
    return asyncio.run(coro)


async def spend(job, usd, provider="claude", settle=True):
    hold = await sl.reserve(provider, "m", job=job, usd=usd)
    if settle:
        await sl.settle(hold, usd, {"job": job})
    return hold


# ================================================================== which pool a job is
def test_a_job_is_the_pool_that_claims_the_most_of_its_name_else_the_default(policy):
    names = {job: sp.pool_of(job).name for job in (LIVE, "voice_fast:hands", "voice_deep:plan", BENCH, OV, "ouroboros",
                                                   "ouroboros:adversarial review", "ouroborosx:y", "")}
    assert names == {LIVE: "live_interactive", "voice_fast:hands": "live_interactive", "voice_deep:plan": "live_interactive",
                     BENCH: "benchmark", OV: "ouroboros_autonomous", "ouroboros": "ouroboros_autonomous",
                     "ouroboros:adversarial review": "ouroboros_autonomous", "ouroborosx:y": "live_interactive",
                     "": "live_interactive"}
    policy["spend_pools"] = declared(vfast={"jobs": ["voice_fast"], "daily_cap_usd": 9})
    assert sp.pool_of(BENCH).name == "benchmark" and sp.pool_of(LIVE).name == "vfast"      # the longest claim wins


def test_the_shipped_policy_declares_the_three_pools_and_the_engines_goal_profile():
    """Read from the real policy file: the operator's numbers (2026-11-23)."""
    from backend.core import task_budget

    pools = sp.pools()
    assert set(pools) == {"live_interactive", "benchmark", "ouroboros_autonomous", "diagnostics",
                          "sight_benchmark", "sight_understand"} and pools["live_interactive"].default
    # sight's understand stage: the operator's $1.00 a day (2026-12-14), never the live runway
    understand = pools["sight_understand"]
    assert (understand.daily_cap_usd, tuple(understand.jobs)) == (1.00, ("sight_understand",))
    assert understand.keeps_for_live_usd > 0
    # the sight benchmark's paid calls: the operator's $5.00 baseline (2026-12-11), never the live runway
    sight = pools["sight_benchmark"]
    assert (sight.daily_cap_usd, tuple(sight.jobs)) == (5.00, ("sight_bench",)) and sight.keeps_for_live_usd > 0
    # the key check's probe: its own small share, never taken for the user being served
    probe = pools["diagnostics"]
    assert probe.daily_cap_usd and probe.keeps_for_live_usd > 0 and probe.yields_to_live_s == 0
    engine = pools["ouroboros_autonomous"]
    assert (engine.daily_cap_usd, engine.task_profile) == (2.00, "ouroboros_goal")
    assert engine.keeps_for_live_usd > 0 and engine.yields_to_live_s > 0
    assert pools["live_interactive"].daily_cap_usd is None and pools["live_interactive"].yields_to_live_s == 0
    soft, hard, calls = task_budget.limits("ouroboros_goal")
    assert hard == 0.75 and soft < hard and calls > 0


def test_with_no_pools_declared_or_an_unread_policy_every_job_has_only_its_providers_cap(policy, monkeypatch, ledger):
    policy["spend_pools"] = {}
    assert sp.pools() == {} and sp.pool_of(OV) is None and sp.caps_for(OV) is None
    run(spend(OV, 4.0))                                         # the provider's cap ($5) alone
    from backend.core import policy_file

    def unread(name):
        raise OSError("no file")
    monkeypatch.setattr(policy_file, "section", unread)
    assert sp.pools() == {} and sp.caps_for(OV) is None


def test_a_number_that_is_not_one_declares_no_limit_of_that_kind(policy):
    policy["spend_pools"] = declared(ouroboros_autonomous={"daily_cap_usd": "two", "yields_to_live_s": None})
    engine = sp.pools()["ouroboros_autonomous"]
    assert engine.daily_cap_usd is None and engine.yields_to_live_s == 0.0 and engine.keeps_for_live_usd == 2.0


# ================================================================== a pool's own share
def test_a_pool_spends_up_to_its_share_of_the_day_and_no_further(ledger, policy):
    async def scenario():
        await spend(OV, 1.20)
        await spend("ouroboros:review", 0.70, settle=False)          # held counts as spent until it settles
        with pytest.raises(sl.PoolExhausted) as refused:
            await spend(OV, 0.20)
        await spend(OV, 0.10)                                        # what still fits, fits
        return refused.value
    refused = run(scenario())
    assert refused.pool == "ouroboros_autonomous" and "its share is $2.00" in str(refused)
    assert isinstance(refused, sl.BudgetExhausted)                   # the seam reads it as a spending limit


def test_one_pools_share_is_over_every_provider(ledger, policy):
    async def scenario():
        await spend(OV, 1.50, provider="claude")
        with pytest.raises(sl.PoolExhausted):
            await spend(OV, 0.60, provider="doubleword")
    run(scenario())


def test_a_pool_that_is_spent_does_not_stop_the_users_own_turns(ledger, policy):
    async def scenario():
        await spend(OV, 2.00)
        with pytest.raises(sl.PoolExhausted):
            await spend(OV, 0.01)
        await spend(LIVE, 2.50)                                      # live: only the provider's cap
        return await sl.pool_use()
    use = run(scenario())
    assert use["ouroboros_autonomous"] == {"spent_usd": 2.0, "held_usd": 0.0, "calls": 1, "daily_cap_usd": 2.0}
    assert use["live_interactive"] == {"spent_usd": 2.5, "held_usd": 0.0, "calls": 1, "daily_cap_usd": None}
    assert use["benchmark"]["calls"] == 0


# ================================================================== the protected runway
def test_spending_that_can_wait_never_takes_the_last_of_what_live_use_needs(ledger, policy):
    """The provider's cap is $5 and the engine must leave $2 of it: with
    $2.60 gone to live turns, $0.50 more would leave $1.90."""
    policy["spend_pools"] = declared(ouroboros_autonomous={"yields_to_live_s": 0})

    async def scenario():
        await spend(LIVE, 2.60)
        with pytest.raises(sl.PoolExhausted) as refused:
            await spend(OV, 0.50)
        await spend(OV, 0.40)                                        # leaves exactly $2.00
        await spend(LIVE, 2.00)                                      # and live use may take it
        return str(refused.value)
    assert "would leave $1.90 of today's $5.00 for live use; it must leave $2.00" in run(scenario())


def test_the_runway_is_each_providers_own(ledger, policy):
    policy["spend_pools"] = declared(ouroboros_autonomous={"yields_to_live_s": 0})

    async def scenario():
        await spend(LIVE, 3.50, provider="doubleword")               # that provider's day is nearly gone
        await spend(OV, 0.50, provider="claude")                     # this one's is untouched
        with pytest.raises(sl.PoolExhausted):
            await spend(OV, 0.50, provider="doubleword")
    run(scenario())


# ================================================================== yielding to live use
def test_the_engine_waits_while_the_user_was_served_a_moment_ago(ledger, policy, monkeypatch):
    clock = {"at": 1_800_000_000.0}
    monkeypatch.setattr(sl.time, "time", lambda: clock["at"])

    async def scenario():
        await spend(OV, 0.10)                                        # nobody is being served: it spends
        await spend(LIVE, 0.01)
        clock["at"] += 30
        with pytest.raises(sl.PoolExhausted) as refused:
            await spend(OV, 0.10)
        clock["at"] += 100                                           # 130 s since the live call
        await spend(OV, 0.10)
        await spend(BENCH, 0.01)                                     # a benchmark's call is not the user being served
        clock["at"] += 5
        await spend(OV, 0.10)
        return str(refused.value)
    assert "waits: the user was served 30s ago (it yields for 120s)" in run(scenario())


def test_a_live_call_that_was_never_sent_is_not_the_user_being_served(ledger, policy):
    async def scenario():
        hold = await sl.reserve("claude", "m", job=LIVE, usd=0.01)
        await sl.release(hold, "not sent")
        await spend(OV, 0.10)
    run(scenario())


def test_the_engine_does_not_start_while_a_live_session_says_it_is_under_way(ledger, policy):
    state = {"why": "hearing the user"}
    sp.live_signal(lambda: state["why"])

    async def scenario():
        with pytest.raises(sl.PoolExhausted) as refused:
            await spend(OV, 0.10)
        await spend(LIVE, 0.01, provider="doubleword")               # the session's own calls are not held up
        await spend(BENCH, 0.01)                                     # nor a pool that does not yield
        state["why"] = ""
        return str(refused.value)
    assert "waits: hearing the user" in run(scenario())
    assert sp.live_now() == ""


def test_a_live_signal_that_cannot_be_read_is_taken_to_be_live(ledger, policy):
    def broken():
        raise RuntimeError("the loop is gone")
    sp.live_signal(broken)
    assert "could not be ruled out" in sp.live_now()
    with pytest.raises(sl.PoolExhausted):
        run(spend(OV, 0.10))


def test_the_voice_loop_registers_what_says_a_session_is_under_way():
    source = (REPO / "backend/audio/mac_voice_loop.py").read_text(encoding="utf-8")
    install = source[source.index("def install("):]
    assert "spend_pools.live_signal(loop.session_active)" in install


# ================================================================== the provider's cap still stands
def test_the_providers_cap_for_the_day_stands_over_every_pool(ledger, policy, monkeypatch):
    monkeypatch.setenv("JARVIS_CLAUDE_DAILY_CAP_USD", "0.30")

    async def scenario():
        with pytest.raises(sl.BudgetExhausted) as refused:
            await spend(LIVE, 0.40)
        return refused.value
    refused = run(scenario())
    assert not isinstance(refused, sl.PoolExhausted) and refused.cap == 0.30


# ================================================================== edges the first tests did not reach
def test_the_default_pool_may_name_its_jobs_and_they_are_still_the_user_being_served(ledger, policy):
    policy["spend_pools"] = declared(live_interactive={"jobs": ["voice_fast", "voice_deep"]})

    async def scenario():
        await spend(LIVE, 0.01)
        with pytest.raises(sl.PoolExhausted) as refused:
            await spend(OV, 0.10)
        return str(refused.value)
    assert "waits: the user was served" in run(scenario())


def test_the_default_pool_can_have_a_share_of_its_own_counted_over_every_job_nobody_else_claims(ledger, policy):
    policy["spend_pools"] = declared(live_interactive={"daily_cap_usd": 1.00}, ouroboros_autonomous={"yields_to_live_s": 0})

    async def scenario():
        await spend(OV, 0.90)                                        # another pool's: not the default's
        await spend(LIVE, 0.50)
        await spend("voice_deep:plan", 0.30)
        with pytest.raises(sl.PoolExhausted) as refused:
            await spend("voice_fast:hands", 0.30)
        return refused.value
    refused = run(scenario())
    assert refused.pool == "live_interactive" and "has $0.8000 spent or held today" in str(refused)


def test_a_pools_share_is_of_one_day(ledger, policy, monkeypatch):
    policy["spend_pools"] = declared(ouroboros_autonomous={"yields_to_live_s": 0})
    clock = {"at": 1_800_000_000.0}
    monkeypatch.setattr(sl.time, "time", lambda: clock["at"])

    async def scenario():
        await spend(OV, 1.80)
        with pytest.raises(sl.PoolExhausted):
            await spend(OV, 0.50)
        clock["at"] += 2 * 86400
        await spend(OV, 1.50)                                        # a new day: a new share
    run(scenario())


def test_a_job_that_only_begins_like_a_pools_is_not_that_pools_in_the_ledger_either(ledger, policy):
    """``ouroborosx:y`` is not ``ouroboros``'s: by the pool's own rule, and by
    the ledger's reading of its rows."""
    policy["spend_pools"] = declared(ouroboros_autonomous={"yields_to_live_s": 0})

    async def scenario():
        await spend("ouroborosx:y", 1.90)
        await spend(OV, 0.50)                                        # the engine's share is untouched by it
        return await sl.pool_use()
    use = run(scenario())
    assert use["ouroboros_autonomous"]["spent_usd"] == 0.5 and use["live_interactive"]["spent_usd"] == 1.9


def test_what_each_pool_has_spent_holds_and_how_many_calls_it_made(ledger, policy):
    policy["spend_pools"] = declared(ouroboros_autonomous={"yields_to_live_s": 0})

    async def scenario():
        await spend(OV, 0.40)
        await spend(OV, 0.25, settle=False)                          # still held
        gone = await sl.reserve("claude", "m", job=OV, usd=0.30)
        await sl.release(gone, "not sent")                           # never left: neither money nor a call
        return await sl.pool_use(), await sl.pool_use("1999-01-01")
    use, another_day = run(scenario())
    assert use["ouroboros_autonomous"] == {"spent_usd": 0.4, "held_usd": 0.25, "calls": 2, "daily_cap_usd": 2.0}
    assert another_day["ouroboros_autonomous"]["calls"] == 0


def test_every_live_signal_is_asked():
    sp.reset_for_tests()
    sp.live_signal(lambda: "")
    sp.live_signal(lambda: "hearing the user")
    try:
        assert sp.live_now() == "hearing the user"
    finally:
        sp.reset_for_tests()


# ================================================================== a scheduler asks before it starts work
def test_a_scheduler_is_told_to_wait_while_the_user_is_served_and_for_how_long(ledger, policy, monkeypatch):
    clock = {"at": 1_800_000_000.0}
    monkeypatch.setattr(sl.time, "time", lambda: clock["at"])

    async def scenario():
        quiet = await sp.waiting("ouroboros_autonomous", now=clock["at"])
        await spend(LIVE, 0.01)
        clock["at"] += 30
        served = await sp.waiting("ouroboros_autonomous", now=clock["at"])
        clock["at"] += 100
        later = await sp.waiting("ouroboros_autonomous", now=clock["at"])
        return quiet, served, later, await sp.waiting("benchmark", now=clock["at"] - 100)
    quiet, served, later, bench = run(scenario())
    assert quiet == ("", 0.0) and later == ("", 0.0) and bench == ("", 0.0)
    assert served[0] == "the user was served 30s ago" and served[1] == pytest.approx(90.0)


def test_a_live_session_or_an_unreadable_ledger_says_wait(ledger, policy, monkeypatch):
    sp.live_signal(lambda: "hearing the user")
    assert run(sp.waiting("ouroboros_autonomous")) == ("hearing the user", 120.0)
    sp.reset_for_tests()

    async def broken(claimed):
        raise sqlite3.OperationalError("locked")
    import sqlite3
    monkeypatch.setattr(sl, "last_served", broken)
    why, _for = run(sp.waiting("ouroboros_autonomous"))
    assert why.startswith("the ledger could not be read") and run(sp.waiting("nobody")) == ("", 0.0)


def test_who_asked_for_the_work_is_the_policys_list():
    assert sp.asked_by_a_person("voice_human") and sp.asked_by_a_person("operator_chat")
    assert not sp.asked_by_a_person("ai_miner") and not sp.asked_by_a_person("")


def test_the_dream_engine_and_the_workers_ask_before_they_start():
    pool = (REPO / "backend/core/ouroboros/governance/background_agent_pool.py").read_text(encoding="utf-8")
    loop = pool[pool.index("    async def _worker_loop"):]
    assert loop.index("await self._yield_to_live(op)") < loop.index('op.status = "running"')


def test_the_dream_engine_does_not_dream_while_the_user_is_served(ledger, policy, tmp_path):
    """Asked before every other gate: the user just came back too, and the
    answer is still "yielding to the user", with nothing else consulted."""
    import time
    from unittest.mock import AsyncMock, MagicMock
    from backend.core.ouroboros.consciousness.dream_engine import DreamEngine

    monitor, governor = MagicMock(), MagicMock(should_yield=AsyncMock(return_value=False))
    engine = DreamEngine(health_cortex=MagicMock(), memory_engine=MagicMock(), activity_monitor=monitor,
                         resource_governor=governor, metrics_tracker=MagicMock(), config=MagicMock(),
                         jprime_url="http://localhost:8000", persistence_dir=tmp_path)
    engine._last_user_return = time.monotonic()
    sp.live_signal(lambda: "hearing the user")
    try:
        can, why = run(engine._can_dream())
    finally:
        sp.reset_for_tests()
    assert can is False and why == "Yielding to the user: hearing the user"
    monitor.last_activity_s.assert_not_called()
    governor.should_yield.assert_not_called()
