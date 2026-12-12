"""Tests for Exercise 15.2. Run: pytest docs/architecture/paper_assets/exercises/part-xv -k ex_15_2"""
from __future__ import annotations

import importlib.util
import random
import subprocess
import sys
from pathlib import Path

import pytest

from _exlib import load

m = load("ex_15_2_sensor_policy")


class Clock:
    def __init__(self, t=1_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Day:
    def __init__(self, d="2026-11-06"):
        self.d = d

    def __call__(self):
        return self.d


def policy(**kw):
    clock, day = Clock(), Day()
    return m.SensorPolicy(clock=clock, today=day, **kw), clock, day


def feed(p, outcomes):
    for i, o in enumerate(outcomes):
        p.record_outcome(f"op{i}-{o}", o)


def test_rate_needs_a_full_window_and_the_budget_is_strict():
    p, _, _ = policy(chain_max=99)
    feed(p, ["uncertain"] * 19)
    assert p.fp_rate() is None
    p.record_outcome("u20", "uncertain")
    assert p.fp_rate() is None and not p.is_paused()       # full, but no FP or TP
    p2, _, _ = policy()
    feed(p2, ["applied_green"] * 8 + ["rejected", "applied_green"] * 6)
    assert p2.fp_rate() == pytest.approx(0.3) and not p2.is_paused()   # 0.3 is not > 0.3
    p2.record_outcome("x", "stale")
    assert p2.fp_rate() == pytest.approx(7 / 20)
    assert p2.is_paused() and p2.pause_reason == "fp_budget_exhausted"


def test_penalty_expires_and_uncertain_does_not_reset_the_streak():
    p, clock, _ = policy()
    feed(p, ["rejected", "uncertain", "stale"])
    assert not p.is_paused() and p.consecutive_failures == 2
    p.record_outcome("z", "rejected")
    assert p.is_paused() and p.pause_reason == "consecutive_failures"
    clock.t += 299
    assert p.is_paused()
    clock.t += 1
    assert not p.is_paused() and p.pause_reason == ""
    p.record_outcome("g", "applied_green")
    assert p.consecutive_failures == 0
    with pytest.raises(ValueError):
        p.record_outcome("q", "green")
    with pytest.raises(ValueError):
        p.record_outcome("", "rejected")


def test_chain_cap_is_idempotent_and_resume_clears_it():
    p, clock, _ = policy(chain_max=2)
    p.record_chain_start("a")
    p.record_chain_start("a")
    assert p.chain_budget_remaining == 1 and not p.is_paused()
    p.record_chain_start("b")
    assert p.is_paused() and p.pause_reason == "chain_cap_exhausted"
    clock.t += 10_000
    assert p.is_paused()                       # no deadline
    p.resume()
    assert not p.is_paused() and p.chain_budget_remaining == 2
    with pytest.raises(ValueError):
        p.record_chain_start("")


def test_a_carried_over_streak_turns_the_chain_cap_into_a_timer():
    # The behaviour of the real code (Exercise 15.3 asks why it is wrong).
    p, clock, _ = policy(consecutive_failures=2)
    p.record_chain_start("op-1")
    assert p.pause_reason == "chain_cap_exhausted"
    p.record_outcome("op-1", "rejected")
    assert p.pause_reason == "consecutive_failures"
    clock.t += 300
    assert not p.is_paused() and p.chain_budget_remaining == 0


def test_uncertain_outcomes_turn_the_budget_pause_into_a_timer():
    p, clock, _ = policy(chain_max=99)
    feed(p, ["rejected"] * 5 + ["applied_green"] * 13 + ["rejected"] * 2)
    assert p.pause_reason == "fp_budget_exhausted"
    feed(p, ["rejected", "uncertain", "uncertain"])
    assert p.fp_rate() == pytest.approx(5 / 18) and p.pause_reason == "consecutive_failures"
    clock.t += 300
    assert not p.is_paused()


def test_default_cost_cascade_downshifts_after_160_calls_and_never_pauses():
    p, _, _ = policy()
    calls = 0
    while p.tier2_allowed():
        p.record_tier2_spend()
        calls += 1
        assert calls < 10_000
    assert calls == 160 and not p.is_paused()
    assert p.spend_today_usd == pytest.approx(0.80)


def test_expensive_calls_pause_and_midnight_only_helps_via_tier2_allowed():
    p, _, day = policy(tier2_cost_usd=0.5)
    p.record_tier2_spend()
    assert not p.is_paused()
    p.record_tier2_spend()
    assert p.is_paused() and p.pause_reason == "cost_cap_exhausted"
    day.d = "2026-11-07"
    assert p.is_paused()                       # the date is not consulted here
    assert p.tier2_allowed() and not p.is_paused() and p.spend_today_usd == 0 and p.vlm_calls == 0


def test_boost_clamps_clears_the_cost_pause_and_suppresses_both_cascade_steps():
    p, clock, _ = policy(tier2_cost_usd=0.5)
    p.record_tier2_spend()
    p.record_tier2_spend()
    assert p.enable_boost(0) == 1.0
    assert not p.is_paused()
    assert p.enable_boost(10_000) == 300.0
    assert p.tier2_allowed()                   # fraction 1.0, but boosted
    p.record_tier2_spend()
    assert not p.is_paused() and p.cost_fraction() == pytest.approx(1.5)
    clock.t += 300
    assert not p.is_boost_active() and not p.tier2_allowed()
    zero, _, _ = policy(daily_cap_usd=0)
    zero.record_tier2_spend()
    assert zero.cost_fraction() == 0.0 and zero.tier2_allowed()


def test_rate_matches_a_brute_force_window():
    rng = random.Random(152)
    p, _, _ = policy(chain_max=10**9, fp_budget=2.0)      # budget never trips
    history = []
    for i in range(500):
        o = rng.choice(sorted(m.VALID_OUTCOMES))
        p.record_outcome(f"o{i}", o)
        history.append(o)
        last = history[-20:]
        fp = sum(x in ("rejected", "stale") for x in last)
        tp = sum(x == "applied_green" for x in last)
        want = None if len(last) < 20 or fp + tp == 0 else fp / (fp + tp)
        assert p.fp_rate() == want


# ----------------------------------------------------------------------------- oracle
#
# VisionSensor, and with it this policy layer, was retired on 2026-11-29 by 26eeb7499c. Its successor,
# intake/sensors/vision_sense.py, proposes nothing, so there is no op to budget, chain or pause. The
# replay oracle therefore runs against the module as it was at 9d0399add4, the commit this exercise
# cites, read from git history.

_PINNED = "9d0399add4"
_RETIRED_MODULE = "backend.core.ouroboros.governance.intake.sensors.vision_sensor"


def _retired_sensor(tmp_dir):
    """vision_sensor.py at the exercise's commit, loaded from git history as a fresh module."""
    governance = pytest.importorskip("backend.core.ouroboros.governance")
    repo = Path(governance.__file__).resolve().parents[4]
    rel = _RETIRED_MODULE.replace(".", "/") + ".py"
    try:
        src = subprocess.run(["git", "-C", str(repo), "show", f"{_PINNED}:{rel}"],
                             capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        pytest.skip(f"VisionSensor is retired (26eeb7499c) and {_PINNED} is not in this history: {exc}")
    path = Path(tmp_dir) / "vision_sensor_at_pinned_commit.py"
    path.write_text(src, encoding="utf-8")
    name = f"ovex_retired_vision_sensor_15_2_{id(path)}"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.oracle
def test_the_successor_sense_has_nothing_to_budget():
    sense = pytest.importorskip("backend.core.ouroboros.governance.intake.sensors.vision_sense")
    assert importlib.util.find_spec(_RETIRED_MODULE) is None, "VisionSensor is back: repoint these oracles"
    assert sense.VisionSense().proposal(None, {}) is None
    p, _, _ = policy()
    assert p.fp_rate() is None and not p.is_paused()


class _FakeTime:
    def __init__(self):
        self.t = 1.7e9

    def monotonic(self):
        return self.t - 1.7e9

    def time(self):
        return self.t


@pytest.mark.oracle
def test_random_operation_sequences_agree_with_the_real_sensor(tmp_path, monkeypatch):
    vs = _retired_sensor(tmp_path)
    assert (m.CONSECUTIVE_FAILURES_PAUSE_THRESHOLD, m.COST_DOWNSHIFT_THRESHOLD,
            m.COST_PAUSE_THRESHOLD, m.BOOST_MAX_DURATION_S) == (
        vs._CONSECUTIVE_FAILURES_PAUSE_THRESHOLD, vs._COST_DOWNSHIFT_THRESHOLD,
        vs._COST_PAUSE_THRESHOLD, vs._BOOST_MAX_DURATION_S)
    # The env-tunable defaults, as read at import (the test run sets none of the env vars).
    assert (m.DEFAULT_FP_BUDGET, m.DEFAULT_FP_WINDOW, m.DEFAULT_CHAIN_MAX, m.DEFAULT_PENALTY_S,
            m.DEFAULT_TIER2_COST_USD, m.DEFAULT_DAILY_COST_CAP_USD) == (
        vs._DEFAULT_FP_BUDGET, vs._DEFAULT_FP_WINDOW_SIZE, vs._DEFAULT_CHAIN_MAX, vs._DEFAULT_PENALTY_S,
        vs._DEFAULT_TIER2_COST_USD, vs._DEFAULT_DAILY_COST_CAP_USD)
    assert m.VALID_OUTCOMES == vs._VALID_OUTCOMES and m.FP_OUTCOMES == vs._FP_OUTCOMES
    assert m.AUTO_EXPIRING_PAUSE_REASONS == vs._AUTO_EXPIRING_PAUSE_REASONS
    ft = _FakeTime()
    day = {"d": "2026-11-06"}
    monkeypatch.setattr(vs, "time", ft)
    monkeypatch.setattr(vs, "_utc_date_iso", lambda: day["d"])
    for seed in range(12):
        rng = random.Random(seed)
        kw = dict(fp_budget=rng.choice([0.2, 0.3, 0.5]), fp_window_size=rng.choice([3, 5, 20]),
                  chain_max=rng.choice([1, 2, 4]), penalty_s=rng.choice([30.0, 300.0]),
                  tier2_cost_usd=rng.choice([0.005, 0.1, 0.2, 0.5]), daily_cost_cap_usd=1.0)
        d = tmp_path / f"s{seed}"
        real = vs.VisionSensor(router=None, register_shutdown_hooks=False, frame_ttl_s=0,
                               ledger_path=str(d / "fp.json"), cost_ledger_path=str(d / "cost.json"),
                               retention_root=str(d / "frames"), **kw)
        mine = m.SensorPolicy(clock=ft.time, today=lambda: day["d"], fp_budget=kw["fp_budget"],
                              window=kw["fp_window_size"], chain_max=kw["chain_max"],
                              penalty_s=kw["penalty_s"], tier2_cost_usd=kw["tier2_cost_usd"],
                              daily_cap_usd=1.0)
        for step in range(250):
            op = rng.choice(["outcome"] * 5 + ["chain", "resume", "boost", "spend", "spend", "gate",
                                               "tick", "tick", "midnight"])
            if op == "outcome":
                o, oid = rng.choice(sorted(m.VALID_OUTCOMES)), f"op{rng.randrange(8)}"
                real.record_outcome(op_id=oid, outcome=o)
                mine.record_outcome(oid, o)
            elif op == "chain":
                oid = f"op{rng.randrange(6)}"
                real.record_chain_start(oid)
                mine.record_chain_start(oid)
            elif op == "resume":
                real.resume()
                mine.resume()
            elif op == "boost":
                dur = rng.choice([-5, 0.5, 60, 299, 1000])
                assert real.enable_boost(dur) == mine.enable_boost(dur)
            elif op == "spend":
                real._record_tier2_spend()
                mine.record_tier2_spend()
            elif op == "gate":
                real._maybe_rollover_cost_ledger()
                assert mine.tier2_allowed() == (not real._cost_downshift_active())
            elif op == "tick":
                ft.t += rng.choice([1, 29, 31, 150, 301])
            else:
                day["d"] = "2026-11-%02d" % (int(day["d"][-2:]) + 1)
            ctx = (seed, step, op)
            assert mine.is_paused() == real.is_paused(), ctx
            assert mine.pause_reason == real.pause_reason, ctx
            assert mine.fp_rate() == real.fp_rate(), ctx
            assert mine.chain_budget_remaining == real.chain_budget_remaining, ctx
            assert mine.consecutive_failures == real._consecutive_failures, ctx
            assert mine.spend_today_usd == pytest.approx(real._cost_today_usd), ctx
            assert mine.is_boost_active() == real.is_boost_active(), ctx
