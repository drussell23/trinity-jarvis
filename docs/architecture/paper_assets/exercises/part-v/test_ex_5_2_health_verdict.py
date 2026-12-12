"""Tests for Exercise 5.2. Run: pytest docs/architecture/paper_assets/exercises/part-v -k ex_5_2"""
from __future__ import annotations

import asyncio
import random
import types

import pytest

from _exlib import load

m = load("ex_5_2_health_verdict")


@pytest.mark.parametrize("raw, want", [
    ({"state": "ACTIVE"}, ("healthy", 1.0)),                 # the GLS writes upper case
    ({"state": "Degrading"}, ("degraded", 0.5)),
    ({"state": "paused", "running": False}, ("healthy", 0.9)),   # the table beats the flag
    ({"state": "offline", "running": True}, ("unknown", 0.0)),
    ({"state": "INACTIVE", "running": False}, ("unknown", 0.0)),  # not in the table: falls to running
    ({"state": "INACTIVE"}, ("degraded", 0.5)),
    ({"state": 3, "running": True}, ("healthy", 1.0)),
    ({"running": 1}, ("degraded", 0.5)),                     # 1 is not True
    ({}, ("degraded", 0.5)),
    (TimeoutError("gls timed out after 5.0s"), ("unknown", 0.0)),
    ("not a dict", ("unknown", 0.0)),
    (None, ("unknown", 0.0)),
])
def test_adapt(raw, want):
    assert m.adapt(raw) == want


def test_verdict_rules_in_order():
    assert m.verdict([], {}) == "HEALTHY"
    two_zero = [("a", "unknown", 0.0), ("b", "unknown", 0.0), ("c", "healthy", 1.0)]
    assert m.verdict(two_zero, {"a": 5, "b": 5, "c": 0}) == "CRITICAL"
    assert m.verdict([("a", "healthy", 1.0)], {"a": 0, "ghost": 3}) == "DEGRADED"   # rule 2 reads the streak dict
    assert m.verdict([("a", "degraded", 0.5), ("b", "healthy", 0.9)], {}) == "DEGRADED"
    assert m.verdict([("a", "healthy", 0.9), ("b", "healthy", 1.0)], {"a": 2}) == "HEALTHY"


def test_ov_harness_and_supervisor_shapes():
    ov = m.Cortex([])                                       # the ov harness registers nothing
    assert m.Cortex([]).poll({}, 0.0)[:2] == ("HEALTHY", 1.0)
    for t in range(5):
        assert ov.poll({}, 10.0 * t) == ("HEALTHY", 1.0, None)
    sup = m.Cortex(["gls", "ils", "iteration"])             # §29.3 probe: DEGRADED, 0.667
    r = sup.poll({"gls": {"state": "ACTIVE"}, "ils": {"state": "active"},
                  "iteration": {"state": "INACTIVE", "running": False}}, 0.0)
    assert r.verdict == "DEGRADED" and r.score == pytest.approx(2 / 3) and r.heartbeat is None


def test_streaks_and_missing_names():
    c = m.Cortex(["x", "y"])
    for i in range(3):
        c.poll({"x": RuntimeError("boom"), "y": {"state": "active"}}, float(i))
    assert c.streak("x") == 3 and c.streak("y") == 0
    c.poll({"x": {"state": "idle"}}, 4.0)                   # y missing: counts as None -> unknown
    assert c.streak("x") == 0 and c.streak("y") == 1


def test_debounce_drops_the_second_edge_and_never_catches_up():
    c = m.Cortex(["s"])
    ok, bad = {"s": {"state": "active"}}, {"s": {"state": "degraded"}}
    assert c.poll(ok, 0.0).heartbeat is None                 # first round: never emits
    assert c.poll(bad, 10.0).heartbeat == "verdict_transition:HEALTHY->DEGRADED"
    assert c.poll(ok, 20.0).heartbeat is None                # within 60 s of the last send: dropped
    for t in (100.0, 200.0, 300.0):
        assert c.poll(ok, t).heartbeat is None               # unchanged verdict: still nothing
    assert c.poll(bad, 310.0).heartbeat == "verdict_transition:HEALTHY->DEGRADED"
    assert c.poll(ok, 370.0).heartbeat == "verdict_transition:DEGRADED->HEALTHY"   # exactly 60 s: sent
    quiet = m.Cortex(["s"], emit=False)
    quiet.poll(ok, 0.0)
    assert quiet.poll(bad, 1000.0).heartbeat is None


def test_trend_is_a_bounded_ring():
    c = m.Cortex(["s"], max_entries=4)
    states = ["active", "idle", "degraded", "failed", "active", "paused"]
    for i, st in enumerate(states):
        c.poll({"s": {"state": st}}, float(i))
    assert c.trend() == [("DEGRADED", 0.5), ("DEGRADED", 0.0), ("HEALTHY", 1.0), ("HEALTHY", 0.9)]
    assert len(m.Cortex(["s"]).trend()) == 0


def _random_raw(rng):
    return rng.choice([{"state": "active"}, {"state": "IDLE"}, {"state": "degraded"}, {"state": "failed"},
                       {"state": "weird"}, {"state": "weird", "running": True}, {"running": False},
                       ValueError("x"), None, {}])


def test_randomized_properties():
    rng = random.Random(29)
    for trial in range(40):
        names = [f"s{i}" for i in range(rng.randint(1, 4))]
        c = m.Cortex(names)
        now, prev, last_sent = 0.0, None, None
        for _ in range(60):
            now += rng.choice([1.0, 10.0, 30.0, 61.0])
            raws = {n: _random_raw(rng) for n in names}
            adapted = [m.adapt(raws[n]) for n in names]
            r = c.poll(raws, now)
            zeros = sum(1 for _, s in adapted if s == 0.0)
            # With a fixed subsystem set, the streak rule is implied by the status rule.
            want = ("CRITICAL" if zeros >= 2 else
                    "DEGRADED" if any(st != "healthy" for st, _ in adapted) else "HEALTHY")
            assert r.verdict == want
            assert r.score == pytest.approx(sum(s for _, s in adapted) / len(names))
            if r.heartbeat is not None:
                assert r.heartbeat == f"verdict_transition:{prev}->{r.verdict}" and prev != r.verdict
                assert last_sent is None or now - last_sent >= 60.0
                last_sent = now
            elif prev is not None and prev != r.verdict:
                assert last_sent is not None and now - last_sent < 60.0
            prev = r.verdict


# ---------------------------------------------------------------- oracle: the real HealthCortex

@pytest.mark.oracle
def test_rounds_agree_with_the_real_cortex(tmp_path, monkeypatch):
    hc = pytest.importorskip("backend.core.ouroboros.consciousness.health_cortex")
    from backend.core.ouroboros.consciousness.types import TrustHealth
    assert (hc._UNKNOWN_STREAK_THRESHOLD, hc._TRANSITION_DEBOUNCE_S) == (m.UNKNOWN_STREAK_THRESHOLD,
                                                                       m.TRANSITION_DEBOUNCE_S)
    clock = [0.0]
    monkeypatch.setattr(hc, "time", types.SimpleNamespace(monotonic=lambda: clock[0]))
    monkeypatch.setattr(hc.HealthCortex, "_poll_trust",
                        staticmethod(lambda: TrustHealth(current_tier="sandbox", graduation_progress=0.0)))
    rng = random.Random(3)
    for trial in range(12):
        names = [f"s{i}" for i in range(rng.randint(0, 3))]
        current = {}

        def make(n):
            def fn():
                raw = current[n]
                if isinstance(raw, Exception):
                    raise raw
                return raw
            return fn

        sent = []

        class Comm:
            async def emit_heartbeat(self, op_id, phase, progress_pct):
                sent.append(phase)

        real = hc.HealthCortex({n: make(n) for n in names}, comm=Comm(), trend_path=tmp_path / f"t{trial}.jsonl")
        mine = m.Cortex(names)
        clock[0] = 1000.0 * trial
        for _ in range(40):
            clock[0] += rng.choice([1.0, 10.0, 30.0, 61.0])
            for n in names:
                current[n] = _random_raw(rng)
            before = len(sent)
            asyncio.run(real._poll_once())
            r = mine.poll(dict(current), clock[0])
            snap = real.get_snapshot()
            assert snap.overall_verdict == r.verdict
            assert snap.overall_score == pytest.approx(r.score)
            assert (sent[before] if len(sent) > before else None) == r.heartbeat
        assert len(real.get_trend()) == len(mine.trend())
