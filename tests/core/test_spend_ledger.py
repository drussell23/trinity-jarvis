"""A paid call is priced from one table, held against one shared daily cap,
and settled to what it really cost; nothing unpriced or over the cap leaves.

Nothing here reaches a provider: the DoubleWord stream is a stand-in, and the
ledger lives in ``tmp_path``.
"""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import paid_prices as pp
from backend.core import spend_ledger as sl
from backend.core import voice_brain_lane as lane
from backend.core.ouroboros.governance import paid_lanes
from tests.support import fake_credentials as fake

REPO = Path(__file__).resolve().parents[2]
M = 1_000_000


@pytest.fixture
def policy_caps(monkeypatch):
    """The provider caps the policy declares, as a test says (by lane name):
    none unless it sets one. The ledger's behaviour is tested against these,
    never against the shipped policy, whose figures the operator tunes. The
    allowance over every provider is test_spend_allowance's."""
    from backend.core import spend_allowance, spend_pools
    monkeypatch.setattr(spend_allowance, "current", lambda: spend_allowance.Allowance(*[float("inf")] * 5, 0.0))
    caps: dict = {}
    monkeypatch.setattr(spend_pools, "policy_provider_cap_usd", lambda provider: caps.get(provider))
    return caps


@pytest.fixture
def ledger(tmp_path, monkeypatch, policy_caps):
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


# ------------------------------------------------------------------ the one price table
def test_the_table_prices_the_models_in_use_and_refuses_the_rest():
    assert pp.table_version()
    assert {"claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2"} <= set(
        pp.priced_models("claude"))
    assert {"deepseek-ai/DeepSeek-V4.1-Flash", "zai-org/GLM-5.3"} <= set(pp.priced_models("doubleword"))
    for provider, model in (("claude", "claude-sonnet-4-20250514"), ("claude", "claude-3-5-sonnet-20241022"),
                            ("doubleword", "Qwen/Qwen3.5-397B-A17B-FP8"), ("claude", "")):
        assert pp.price_of(provider, model) is None, model
    assert pp.price_of("anthropic", "claude-haiku-5-5") is pp.price_of("claude", "claude-haiku-5-5")   # aliases


def test_four_buckets_each_at_its_own_rate():
    opus = pp.price_of("claude", "claude-opus-5-5")
    usage = pp.Usage(input=1000, output=500, cache_read=10_000, cache_write=(("5m", 2000), ("1h", 3000)))
    expected = (1000 * 4 + 500 * 20 + 10_000 * 0.20 + 2000 * 4 * 1.25 + 3000 * 4 * 2.0) / M
    assert opus.cost(usage) == pytest.approx(expected)
    assert opus.cost(usage, pp.BATCH) == pytest.approx(expected * 0.5)          # batch: half of every bucket


def test_haiku_is_billed_at_the_tier_its_whole_prompt_is_in():
    haiku = pp.price_of("claude", "claude-haiku-5-5")
    small = pp.Usage(input=60_000, cache_read=40_000, output=1000)               # 100,000: the cheap tier
    large = pp.Usage(input=60_000, cache_read=40_001, output=1000)               # one token over: all of it dear
    assert haiku.cost(small) == pytest.approx((60_000 * 0.10 + 40_000 * 0.01 + 1000 * 0.50) / M)
    assert haiku.cost(large) == pytest.approx((60_000 * 0.50 + 40_001 * 0.05 + 1000 * 2.50) / M)
    assert haiku.upper_bound(100_001, 0) == pytest.approx(100_001 * 0.50 / M)


def test_doubleword_is_priced_per_mode_as_it_publishes():
    flash = pp.price_of("doubleword", "deepseek-ai/DeepSeek-V4.1-Flash")
    usage = pp.Usage(input=1000, cache_read=4000, output=200)
    assert flash.cost(usage, pp.REALTIME) == pytest.approx((1000 * 0.15 + 4000 * 0.01 + 200 * 0.60) / M)
    assert flash.cost(usage, pp.ASYNC) == pytest.approx((1000 * 0.12 + 4000 * 0.01 + 200 * 0.48) / M)
    assert flash.cost(usage, pp.BATCH) == pytest.approx((1000 * 0.08 + 4000 * 0.01 + 200 * 0.30) / M)
    assert flash.cost(usage, "priority") is None                                # an unpriced mode is not guessed


@pytest.mark.parametrize("provider, model", [("claude", "claude-haiku-5-5"), ("claude", "claude-fable-5-2"),
                                             ("doubleword", "zai-org/GLM-5.3")])
def test_the_upper_bound_is_never_below_what_the_call_can_cost(provider, model):
    price = pp.price_of(provider, model)
    prompt, out = 5000, 800
    bound = price.upper_bound(prompt, out, cache_write_ttl="1h")
    for usage in (pp.Usage(input=prompt, output=out), pp.Usage(cache_read=prompt, output=out),
                  pp.Usage(cache_write=(("1h", prompt),), output=out),
                  pp.Usage(input=2000, cache_write=(("5m", 3000),), output=out)):
        assert price.cost(usage) <= bound + 1e-12
    assert price.upper_bound(prompt, out) < bound                                # no cache write asked: input rate


def test_a_malformed_row_is_that_model_refused_never_guessed():
    version, table = pp._parse({"paid_model_prices": {"version": "t", "providers": {"claude": {
        "models": {"good": {"input": 1, "output": 2, "cache_read": 0.1},
                   "bad": {"input": 1, "output": "lots"},
                   "negative": {"input": -1, "output": 2, "cache_read": 0}}}}}})
    assert version == "t" and set(m for _p, m in table) == {"good"}


def test_usage_reports_in_both_dialects():
    anthropic = pp.usage_from_anthropic({"input_tokens": 120, "output_tokens": 40, "cache_read_input_tokens": 900,
                                          "cache_creation_input_tokens": 300,
                                          "cache_creation": {"ephemeral_5m_input_tokens": 100,
                                                             "ephemeral_1h_input_tokens": 200}})
    assert anthropic == pp.Usage(input=120, output=40, cache_read=900, cache_write=(("5m", 100), ("1h", 200)))
    assert pp.usage_from_anthropic({"input_tokens": 5, "output_tokens": 1, "cache_creation_input_tokens": 50}
                                   ).cache_write == (("5m", 50),)               # no breakdown: the default TTL
    openai = pp.usage_from_openai({"prompt_tokens": 1000, "completion_tokens": 50,
                                   "prompt_tokens_details": {"cached_tokens": 700}})
    assert openai == pp.Usage(input=300, output=50, cache_read=700) and openai.prompt == 1000


# ------------------------------------------------------------------ switches
def test_each_provider_has_its_own_switch_and_the_master_still_rules(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", fake.ANTHROPIC_KEY)
    monkeypatch.setenv("DOUBLEWORD_API_KEY", fake.assemble("dw", "-", "x" * 24))
    for env in ("JARVIS_CLAUDE_ENABLED", "JARVIS_DW_ENABLED", paid_lanes.MASTER_ENV,
                "JARVIS_PROVIDER_CLAUDE_DISABLED", "JARVIS_PROVIDER_DOUBLEWORD_DISABLED"):
        monkeypatch.delenv(env, raising=False)
    on = lambda name: paid_lanes.switch_verdict(name).allowed      # noqa: E731
    assert on("claude") and on("doubleword")
    monkeypatch.setenv("JARVIS_CLAUDE_ENABLED", "false")
    assert not on("claude") and on("doubleword")                    # Claude off never turns DW off
    assert paid_lanes.switch_verdict("claude").reason == "JARVIS_CLAUDE_ENABLED=false"
    monkeypatch.setenv("JARVIS_CLAUDE_ENABLED", "true")
    monkeypatch.setenv("JARVIS_DW_ENABLED", "0")
    assert on("claude") and not on("doubleword") and not on("dw")   # ...and the other way round
    monkeypatch.setenv("JARVIS_DW_ENABLED", "1")
    monkeypatch.setenv("JARVIS_PROVIDER_DOUBLEWORD_DISABLED", "true")
    assert not on("doubleword")                                     # the older spelling still turns it off
    monkeypatch.delenv("JARVIS_PROVIDER_DOUBLEWORD_DISABLED")
    monkeypatch.setenv(paid_lanes.MASTER_ENV, "false")
    assert not on("claude") and not on("doubleword")


# ------------------------------------------------------------------ the ledger
def test_a_reservation_is_held_and_one_that_would_pass_the_cap_is_refused(ledger, monkeypatch):
    monkeypatch.setenv("JARVIS_CLAUDE_DAILY_CAP_USD", "1.00")

    async def go():
        first = await sl.reserve("claude", "claude-haiku-5-5", job="t", usd=0.60)
        with pytest.raises(sl.BudgetExhausted) as refused:
            await sl.reserve("claude", "claude-haiku-5-5", job="t", usd=0.50)
        standing = await sl.standing("claude")
        await sl.settle(first, 0.10)
        second = await sl.reserve("claude", "claude-haiku-5-5", job="t", usd=0.85)  # the settled cost frees the rest
        return refused.value, standing, second, await sl.standing("claude"), await sl.standing("doubleword")
    refused, before, _second, after, other = run(go())
    assert refused.reason == sl.EXHAUSTED and "cap is $1.00" in str(refused)
    assert (before.spent_usd, before.held_usd) == (0.0, pytest.approx(0.60))
    assert (after.spent_usd, after.held_usd) == (pytest.approx(0.10), pytest.approx(0.85))
    assert after.fraction == pytest.approx(0.95)
    assert (other.spent_usd, other.held_usd, other.cap_usd) == (0.0, 0.0, sl.DEFAULT_CAP_USD)   # its own cap


def test_released_costs_nothing_and_a_hold_closes_once(ledger):
    async def go():
        hold = await sl.reserve("doubleword", "zai-org/GLM-5.3", job="t", usd=2.0)
        released = await sl.release(hold, "never sent")
        again = await sl.settle(hold, 1.0)                  # a hold already closed is not reopened
        return released, again, await sl.standing("doubleword")
    released, again, standing = run(go())
    assert released and not again and (standing.spent_usd, standing.held_usd) == (0.0, 0.0)


def test_with_no_cap_declared_anywhere_the_default_applies(ledger):
    assert sl.daily_cap_usd("claude") == sl.daily_cap_usd("dw") == sl.DEFAULT_CAP_USD


def test_the_environment_beats_the_policy_and_a_bad_value_falls_back_to_the_policy(ledger, monkeypatch, policy_caps):
    lane = paid_lanes.lane_for("dw")
    policy_caps[lane.name] = sl.DEFAULT_CAP_USD + 2.5                    # any figure but the default
    assert sl.daily_cap_usd("doubleword") == policy_caps[lane.name]
    monkeypatch.setenv(lane.daily_cap_env, "1.25")
    assert sl.daily_cap_usd("doubleword") == 1.25
    monkeypatch.setenv(lane.daily_cap_env, "-3")
    assert sl.daily_cap_usd("doubleword") == 0.0                         # never below nothing
    monkeypatch.setenv(lane.daily_cap_env, "lots")
    assert sl.daily_cap_usd("doubleword") == policy_caps[lane.name]      # ignored: what applies without it
    del policy_caps[lane.name]
    assert sl.daily_cap_usd("doubleword") == sl.DEFAULT_CAP_USD
    assert sl.daily_cap_usd("claude") == sl.DEFAULT_CAP_USD              # one provider's figures are its own


def test_only_a_value_that_is_not_a_number_is_warned_about(ledger, monkeypatch, caplog):
    """An unset or blank cap is the normal case and says nothing; a value that
    is not a number is said once, so the operator sees why it was ignored."""
    lane = paid_lanes.lane_for("dw")
    monkeypatch.setattr(sl, "_warned", set())
    caplog.set_level("WARNING")
    for unset in (None, "", "   "):
        if unset is None:
            monkeypatch.delenv(lane.daily_cap_env, raising=False)
        else:
            monkeypatch.setenv(lane.daily_cap_env, unset)
        sl.daily_cap_usd("doubleword")
    assert not [r for r in caplog.records if lane.daily_cap_env in r.getMessage()]
    monkeypatch.setenv(lane.daily_cap_env, "lots")
    sl.daily_cap_usd("doubleword"); sl.daily_cap_usd("doubleword")
    assert len([r for r in caplog.records if lane.daily_cap_env in r.getMessage()]) == 1


def test_a_zero_cap_lets_nothing_be_spent(ledger, monkeypatch):
    monkeypatch.setenv("JARVIS_DW_DAILY_CAP_USD", "0")
    with pytest.raises(sl.BudgetExhausted):                  # a zero cap: nothing may be spent
        run(sl.reserve("doubleword", "zai-org/GLM-5.3", job="t", usd=0.0001))


def _insert_hold(path: Path, **fields):
    import sqlite3
    run(sl.standing("claude"))                               # the schema exists
    row = {"id": "orphan", "provider": "claude", "model": "claude-haiku-5-5", "job": "t", "mode": "realtime",
           "day": sl.budget_day(), "reserved_usd": 1.5, "state": "held", "owner_pid": os.getpid(),
           "owner_started_at": None, "created_at": time.time(), "expires_at": time.time() + 900, **fields}
    db = sqlite3.connect(str(path))
    db.execute(f"INSERT INTO holds ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))
    db.commit()
    db.close()


def test_a_hold_whose_process_died_lapses_and_is_counted_at_what_it_reserved(ledger):
    dead = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True,
                          text=True, timeout=30)
    _insert_hold(ledger, owner_pid=int(dead.stdout), owner_started_at=123.0)
    standing = run(sl.standing("claude"))
    assert (standing.spent_usd, standing.held_usd) == (pytest.approx(1.5), 0.0)   # no longer held; not forgotten

    async def late():
        hold = sl.Hold("orphan", "claude", "claude-haiku-5-5", sl.budget_day(), 1.5)
        return await sl.settle(hold, 0.2), await sl.standing("claude")
    settled, after = run(late())
    assert settled and after.spent_usd == pytest.approx(0.2)                      # its real cost, when it comes


def test_a_hold_past_its_ttl_lapses_even_when_its_process_lives(ledger):
    from backend.core.process_identity import process_started_at
    _insert_hold(ledger, owner_started_at=process_started_at(os.getpid()), expires_at=time.time() - 1)
    standing = run(sl.standing("claude"))
    assert (standing.spent_usd, standing.held_usd) == (pytest.approx(1.5), 0.0)


def test_a_live_hold_stays_held(ledger):
    from backend.core.process_identity import process_started_at
    _insert_hold(ledger, owner_started_at=process_started_at(os.getpid()))
    assert run(sl.standing("claude")).held_usd == pytest.approx(1.5)


def test_many_processes_racing_for_one_cap_never_pass_it(ledger, tmp_path):
    """Eight processes each try to hold ten cents of a cap of fifty at the same
    instant (set for them, not read from the shipped policy): exactly five
    get it, whatever the order."""
    script = tmp_path / "racer.py"
    script.write_text(textwrap.dedent(f"""
        import asyncio, sys, time
        from pathlib import Path
        sys.path.insert(0, {str(REPO)!r})
        from backend.core import spend_ledger as sl
        sl.ledger_path = lambda: Path({str(ledger)!r})
        start = float(sys.argv[1])
        while time.time() < start:
            time.sleep(0.001)
        async def go():
            try:
                await sl.reserve("claude", "claude-haiku-5-5", job="race", usd=0.1)
                print("held")
            except sl.BudgetExhausted:
                print("refused")
            await sl.close_ledger()
        asyncio.run(go())
    """), encoding="utf-8")
    run(sl.standing("claude"))                               # created before the race, as in life
    start = time.time() + 2.0
    cap, racing = 5, 8                                       # in tens of cents, under the shipped hourly allowance
    env = {**os.environ, "JARVIS_CLAUDE_DAILY_CAP_USD": f"{cap / 10 + 0.001:.3f}"}
    racers = [subprocess.Popen([sys.executable, str(script), str(start)], stdout=subprocess.PIPE, text=True, env=env)
              for _ in range(racing)]
    said = sorted(p.communicate(timeout=120)[0].strip() for p in racers)
    assert said.count("held") == cap and said.count("refused") == racing - cap, said
    standing = run(sl.standing("claude"))
    # The racers have exited, so their holds lapsed: no longer held, all counted.
    assert (standing.spent_usd, standing.held_usd) == (pytest.approx(0.5), 0.0)


def test_the_day_ends_where_the_operator_says_not_where_the_mac_is(ledger, monkeypatch):
    at = 1795392000.0 + 3 * 3600                             # 2026-11-23 03:00 UTC
    monkeypatch.delenv(sl.BUDGET_TZ_ENV, raising=False)
    monkeypatch.setattr(sl, "_policy_zone", lambda: "")
    assert sl.budget_day(at) == "2026-11-23"                 # nobody says: UTC
    monkeypatch.setenv(sl.BUDGET_TZ_ENV, "America/Los_Angeles")
    assert sl.budget_day(at) == "2026-11-22"                 # still the 22nd at home
    monkeypatch.setenv("TZ", "Asia/Tokyo")                   # travelling does not move it
    time.tzset()
    try:
        assert sl.budget_day(at) == "2026-11-22"
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
    monkeypatch.setenv(sl.BUDGET_TZ_ENV, "Not/AZone")
    assert sl.budget_day(at) == "2026-11-23"                 # unknown: UTC, said once


def test_free_answers_are_counted_apart_from_any_cap(ledger):
    async def go():
        await sl.note_local("local_jprime", "voice_fast:memory-extract", avoided_usd=0.002)
        await sl.note_local("local_jprime", "voice_fast:memory-extract")
        await sl.note_local("local_tool", "weather")
        await sl.note_local("made_up", "x")                  # not a kind: ignored
        return await sl.local_counts(), await sl.standing("doubleword")
    counts, standing = run(go())
    assert counts == {"local_jprime": {"count": 2, "avoided_usd": pytest.approx(0.002)},
                      "local_tool": {"count": 1, "avoided_usd": 0.0}}
    assert (standing.spent_usd, standing.held_usd) == (0.0, 0.0)


# ------------------------------------------------------------------ the seam
def _ledger_rows(path: Path):
    import sqlite3
    if not path.exists():                                    # never opened: nothing was reserved
        return []
    db = sqlite3.connect(str(path))
    rows = db.execute("SELECT model, state, reserved_usd, actual_usd, detail FROM holds").fetchall()
    db.close()
    return rows


def test_nothing_unpriced_leaves_and_nothing_is_held_for_it(ledger):
    async def go():
        with pytest.raises(lane.BrainFault) as refused:
            async with lane.paid_call("claude", "claude-sonnet-4-20250514", job="t", payload=[{"role": "user", "content": "x"}],
                                      max_output_tokens=10, decision=lane.LaneDecision(True, "test")):
                pytest.fail("an unpriced call must not run")
        return refused.value
    fault = run(go())
    assert fault.kind == "unpriced" and fault.kind in lane.STANDING_FAULTS and "paid_model_prices" in fault.detail
    assert _ledger_rows(ledger) == []


def test_a_switched_off_lane_is_refused_before_anything_is_priced(ledger, monkeypatch):
    monkeypatch.setenv("JARVIS_CLAUDE_ENABLED", "false")

    async def go():
        async with lane.paid_call("claude", "claude-haiku-5-5", job="t", payload=[{"role": "user", "content": "x" * 10}], max_output_tokens=10):
            pytest.fail("a switched-off call must not run")
    with pytest.raises(lane.BrainFault) as refused:
        run(go())
    assert refused.value.kind == "lane_off" and _ledger_rows(ledger) == []


def test_a_lane_decision_that_says_no_is_obeyed(ledger):
    async def go():
        async with lane.paid_call("doubleword", "zai-org/GLM-5.3", job="t", payload=[{"role": "user", "content": "x" * 10}], max_output_tokens=10,
                                  decision=lane.LaneDecision(False, "standby: not in scope")):
            pytest.fail("a refused lane must not run")
    with pytest.raises(lane.BrainFault) as refused:
        run(go())
    assert (refused.value.kind, refused.value.detail) == ("lane_off", "standby: not in scope")
    assert _ledger_rows(ledger) == []


def test_a_call_over_the_cap_is_refused_and_said_honestly(ledger, monkeypatch):
    monkeypatch.setenv("JARVIS_CLAUDE_DAILY_CAP_USD", "0.001")

    async def go():
        async with lane.paid_call("claude", "claude-haiku-5-5", job="t", payload=[{"role": "user", "content": "x" * 50_000}], max_output_tokens=400,
                                  decision=lane.LaneDecision(True, "test")):
            pytest.fail("over the cap: must not run")
    with pytest.raises(lane.BrainFault) as refused:
        run(go())
    assert refused.value.kind == "spend_cap" and "spending limit" in refused.value.spoken
    assert _ledger_rows(ledger) == []


def test_a_ledger_that_cannot_be_read_spends_nothing(ledger, monkeypatch):
    async def broken(*_a, **_k):
        raise OSError("disk gone")
    monkeypatch.setattr(sl, "reserve", broken)

    async def go():
        async with lane.paid_call("claude", "claude-haiku-5-5", job="t", payload=[{"role": "user", "content": "x" * 10}], max_output_tokens=10,
                                  decision=lane.LaneDecision(True, "test")):
            pytest.fail("unchecked spend must not run")
    with pytest.raises(lane.BrainFault) as refused:
        run(go())
    assert refused.value.kind == "ledger"


def _settled_by(ledger, body):
    async def go():
        decision = lane.LaneDecision(True, "test")
        async with lane.paid_call("doubleword", "zai-org/GLM-5.3", job="t", payload=[{"role": "user", "content": "x" * 2000}], max_output_tokens=500,
                                  decision=decision) as call:
            await body(call)
    return go


def test_an_answered_call_is_settled_to_its_usage(ledger):
    async def body(call):
        call.sent()
        call.report(pp.Usage(input=300, cache_read=700, output=120))
    run(_settled_by(ledger, body)())
    [(model, state, reserved, actual, detail)] = _ledger_rows(ledger)
    assert (model, state) == ("zai-org/GLM-5.3", "settled")
    assert actual == pytest.approx((300 * 1.40 + 700 * 0.28 + 120 * 4.40) / M)
    ceiling = lane.prompt_ceiling_tokens([{"role": "user", "content": "x" * 2000}])
    assert reserved == pytest.approx((ceiling * 1.40 + 500 * 4.40) / M) and actual < reserved
    assert json.loads(detail)["usage"]["cache_read"] == 700


def test_the_days_cache_use_is_counted_for_each_job_from_what_each_call_reported(ledger):
    """How much of what was sent was read from the providers' prompt caches:
    spend telemetry, from each settled call's own usage."""
    async def scenario():
        async def spend(job, usage):
            hold = await sl.reserve("doubleword", "m", job=job, usd=0.01)
            await sl.settle(hold, 0.001, {"job": job, "usage": usage.__dict__})
        await spend("voice_fast:turn", pp.Usage(input=1000, cache_read=3000, output=10))
        await spend("voice_fast:turn", pp.Usage(input=400, cache_read=3600, output=10))
        await spend("voice_fast:hands", pp.Usage(input=100, output=5, cache_write=(("5m", 1500),)))
        cut = await sl.reserve("doubleword", "m", job="voice_fast:turn", usd=0.01)
        await sl.settle(cut, 0.001, {"job": "voice_fast:turn", "settled_at": "cut short: prompt + what it wrote",
                                     "usage": pp.Usage(input=5000, output=1).__dict__})
        left = await sl.reserve("doubleword", "m", job="voice_fast:turn", usd=0.01)
        await sl.release(left, "not sent")
        return await sl.cache_use(), await sl.cache_use("1999-01-01")
    use, another_day = run(scenario())
    assert use["voice_fast:turn"] == {"calls": 2, "prompt_tokens": 8000, "cache_read_tokens": 6600,
                                      "cache_written_tokens": 0, "cache_read_ratio": 0.825}
    assert use["voice_fast:hands"] == {"calls": 1, "prompt_tokens": 1600, "cache_read_tokens": 0,
                                       "cache_written_tokens": 1500, "cache_read_ratio": 0.0}
    assert use[sl.ALL_JOBS]["calls"] == 3 and use[sl.ALL_JOBS]["prompt_tokens"] == 9600
    assert use[sl.ALL_JOBS]["cache_read_ratio"] == round(6600 / 9600, 4)
    assert another_day == {}


@pytest.mark.parametrize("failure, state", [
    (lane.BrainFault("rate_limited", "429", 429), "released"),     # refused by the provider: not billed
    (lane.BrainFault("server", "500", 500), "released"),
    (lane.BrainFault("stall", "no bytes"), "settled"),            # it left and went quiet: may be billed
    (lane.BrainFault("unreachable", "reset mid-answer"), "settled"),
])
def test_a_failed_call_is_released_or_settled_by_what_the_provider_did(ledger, failure, state):
    async def body(call):
        if failure.kind != "stall":
            call.sent()
        raise failure
    with pytest.raises(lane.BrainFault):
        run(_settled_by(ledger, body)())
    [(_m, got, reserved, actual, _d)] = _ledger_rows(ledger)
    ceiling = lane.prompt_ceiling_tokens([{"role": "user", "content": "x" * 2000}])
    # Cut before any usage report: the prompt and nothing written -- not the whole hold.
    expected = 0.0 if state == "released" else pytest.approx(ceiling * 1.40 / M)
    assert got == state and actual == expected and (state == "released" or actual < reserved)


def test_a_call_never_sent_is_released(ledger):
    async def body(call):
        raise lane.BrainFault("unreachable", "no route")
    with pytest.raises(lane.BrainFault):
        run(_settled_by(ledger, body)())
    assert [(s, a) for _m, s, _r, a, _d in _ledger_rows(ledger)] == [("released", 0.0)]


def test_the_lane_streams_through_the_seam_with_its_words_redacted(ledger, monkeypatch):
    """The real ``stream()`` with a stand-in DoubleWord: what is sent has no
    key in it, and the call is settled to the usage DoubleWord reported."""
    sent = []

    class StandIn:
        async def stream_completion(self, body, **_kw):
            sent.append(json.dumps(body))
            yield SimpleNamespace(content="Done.", reasoning="", final=False)
            yield SimpleNamespace(content="", reasoning="", final=True, finish_reason="stop", tool_calls=(),
                                  usage={"prompt_tokens": 900, "completion_tokens": 20,
                                         "prompt_tokens_details": {"cached_tokens": 600}})
    monkeypatch.setattr(lane, "provider_for", lambda _d: StandIn())
    monkeypatch.setattr(lane, "brain_config", lambda role: lane.BrainConfig(role, "zai-org/GLM-5.3", "", 300))
    messages = [{"role": "system", "content": "You are JARVIS."},
                {"role": "user", "content": f"use this key {fake.ANTHROPIC_KEY} to check the account"}]

    async def go():
        events = []
        async for event in lane.stream(lane.DEEP, messages, decision=lane.LaneDecision(True, "test"),
                                       caller_id="hands-3"):
            events.append(event)
        return events
    events = run(go())
    assert [e.content for e in events] == ["Done.", ""]
    assert fake.ANTHROPIC_KEY not in sent[0] and "check the account" in sent[0]
    assert fake.ANTHROPIC_KEY in messages[1]["content"]                         # the caller's own copy untouched
    [(model, state, _reserved, actual, detail)] = _ledger_rows(ledger)
    assert (model, state, json.loads(detail)["job"]) == ("zai-org/GLM-5.3", "settled", "voice_deep:hands")
    assert actual == pytest.approx((300 * 1.40 + 600 * 0.28 + 20 * 4.40) / M)


def test_a_stand_in_that_refuses_spends_nothing(ledger, monkeypatch):
    from backend.core.ouroboros.governance.doubleword_provider import DoublewordInfraError

    class Refusing:
        async def stream_completion(self, body, **_kw):
            exc = DoublewordInfraError("rate limited")
            exc.status_code = 429
            raise exc
            yield  # pragma: no cover
    monkeypatch.setattr(lane, "provider_for", lambda _d: Refusing())
    monkeypatch.setattr(lane, "brain_config", lambda role: lane.BrainConfig(role, "zai-org/GLM-5.3", "", 300))

    async def go():
        async for _event in lane.stream(lane.DEEP, [{"role": "user", "content": "hi"}],
                                        decision=lane.LaneDecision(True, "test"), caller_id="t"):
            pass
    with pytest.raises(lane.BrainFault) as fault:
        run(go())
    assert fault.value.kind == "rate_limited"
    assert [(s, a) for _m, s, _r, a, _d in _ledger_rows(ledger)] == [("released", 0.0)]


def test_a_jobs_spend_counts_every_hold_whatever_became_of_it(ledger):
    """What sight's spend controller reads: settled at cost, still held at its hold (a call in
    flight), released at nothing; other jobs and older holds are not in it."""
    async def scenario():
        since = time.time()
        won = await sl.reserve("claude", "claude-haiku-5-5", job="sight_understand", usd=0.010)
        await sl.settle(won, 0.004)
        lost = await sl.reserve("doubleword", "zai-org/GLM-5.3", job="sight_understand:hedge", usd=0.003)
        unsent = await sl.reserve("claude", "claude-haiku-5-5", job="sight_understand", usd=0.020)
        await sl.release(unsent, "not sent")
        await sl.reserve("claude", "claude-haiku-5-5", job="voice", usd=0.500)
        await sl.reserve("claude", "claude-haiku-5-5", job="sight_understander", usd=0.500)
        total = await sl.job_spend("sight_understand", since)
        later = await sl.job_spend("sight_understand", time.time() + 60)
        await sl.release(lost, "cancelled")
        return total, later
    total, later = run(scenario())
    assert total == pytest.approx(0.004 + 0.003) and later == 0.0


def test_the_shipped_policy_caps_are_sound_whatever_their_figures(monkeypatch):
    """The live policy, checked for its shape only: each paid provider's cap
    is a positive number, the ledger applies exactly that cap, and no pool is
    locked out under it (its keeps_for_live below the cap). No figure here:
    the operator tunes them in brain_selection_policy.yaml."""
    from backend.core import spend_pools
    spend_pools.reset_for_tests()
    for provider in ("claude", "doubleword"):
        lane = paid_lanes.lane_for(provider)
        monkeypatch.delenv(lane.daily_cap_env, raising=False)
        declared = spend_pools.policy_provider_cap_usd(lane.name)
        assert declared is not None and declared > 0, provider
        assert sl.daily_cap_usd(provider) == declared
    assert spend_pools.diagnose_pool_headroom() == []
