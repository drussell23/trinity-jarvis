"""Tests for Exercise 11.1. Run: pytest docs/architecture/paper_assets/exercises/part-xi -k ex_11_1"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_11_1_sentinel")


def run(trace, budget=1000.0, stale=120.0, poll=1.0, thr=5.0):
    """trace[0] = (wall, mono) at arm; then (wall, mono, beat, parent_alive) per poll.
    Returns (reason, index of the poll that returned it) or (None, None)."""
    (w0, m0), polls = trace[0], trace[1:]
    s = m.Sentinel(armed_wall=w0, armed_mono=m0, budget_s=budget, stale_window_s=stale,
                   poll_s=poll, suspend_threshold_s=thr)
    for i, (w, mo, b, alive) in enumerate(polls):
        r = s.poll(w, mo, b, alive)
        if r is not None:
            return r, i
    return None, None


def test_suspend_and_kill_rules():
    assert m.suspend_detected(1.0, 6.5, 5.0) is True
    assert m.suspend_detected(1.0, 6.0, 5.0) is False          # equal gap is not a suspend
    kw = dict(armed_wall=0.0, budget_s=100.0, stale_window_s=20.0)
    assert m.evaluate_kill(now_wall=100.0, last_beat_wall=99.0, suspended=True, **kw) == (True, "wall_budget_exceeded")
    assert m.evaluate_kill(now_wall=50.0, last_beat_wall=30.0, suspended=False, **kw) == (True, "heartbeat_stale")
    assert m.evaluate_kill(now_wall=50.0, last_beat_wall=30.0, suspended=True, **kw) == (False, "")
    assert m.evaluate_kill(now_wall=50.0, last_beat_wall=30.5, suspended=False, **kw) == (False, "")
    # both hold: the budget is reported
    assert m.evaluate_kill(now_wall=200.0, last_beat_wall=0.0, suspended=False, **kw) == (True, "wall_budget_exceeded")


def test_knobs():
    assert m.sentinel_knobs(2400) == (2490.0, 120.0)
    assert m.sentinel_knobs(2400, " 10 ", "45") == (2430.0, 45.0)      # margin floored at 30
    assert m.sentinel_knobs(600, "abc", "") == (690.0, 120.0)          # unparsable / empty -> default
    assert m.sentinel_knobs(600, "300", "5") == (900.0, 30.0)


def test_healthy_parent_is_never_killed_before_budget():
    trace = [(0.0, 0.0)] + [(float(t), float(t), float(t - t % 5), True) for t in range(1, 1000)]
    assert run(trace, budget=1000.0) == (None, None)
    assert run(trace + [(1000.0, 1000.0, 995.0, True)], budget=1000.0) == ("wall_budget_exceeded", 999)


def test_never_beaten_parent_falls_back_to_arm_time():
    trace = [(0.0, 0.0)] + [(float(t), float(t), None, True) for t in range(1, 200)]
    assert run(trace, stale=120.0) == ("heartbeat_stale", 119)


def test_failed_read_keeps_last_good_beat():
    # beats until t=300, then one unreadable poll at t=301: the age is 1 s, not 301 s
    trace = [(0.0, 0.0)] + [(float(t), float(t), float(t), True) for t in range(1, 301)]
    trace.append((301.0, 301.0, None, True))
    s_reason = run(trace, stale=120.0)
    assert s_reason == (None, None)
    s = m.Sentinel(armed_wall=0.0, armed_mono=0.0, budget_s=1e9, stale_window_s=120.0)
    for w, mo, b, a in trace[1:]:
        s.poll(w, mo, b, a)
    assert s.last_known_good_beat == 300.0 and s.read_failures == 1


def test_parent_exit_wins_over_a_kill():
    trace = [(0.0, 0.0), (5000.0, 1.0, None, False)]
    assert run(trace, budget=100.0) == ("parent_exited", 0)


def test_suspend_suppresses_staleness_but_not_budget():
    s = m.Sentinel(armed_wall=0.0, armed_mono=0.0, budget_s=1000.0, stale_window_s=120.0)
    assert s.poll(1.0, 1.0, 1.0) is None
    assert s.poll(500.0, 2.0, 1.0) is None              # 499 s of wall, 1 s of mono: suspended
    assert s.suppressed_polls == 1 and s.last_suspended is True
    assert s.max_poll_drift_s == pytest.approx(498.0)
    s2 = m.Sentinel(armed_wall=0.0, armed_mono=0.0, budget_s=400.0, stale_window_s=120.0)
    assert s2.poll(500.0, 1.0, 0.0) == "wall_budget_exceeded"


def test_suppression_lasts_one_poll():
    # The same sleep as above; the next ordinary poll still sees the old beat and kills.
    s = m.Sentinel(armed_wall=0.0, armed_mono=0.0, budget_s=10_000.0, stale_window_s=120.0)
    assert s.poll(1.0, 1.0, 1.0) is None
    assert s.poll(601.0, 2.0, 1.0) is None
    assert s.poll(602.0, 3.0, 1.0) == "heartbeat_stale"


def random_trace(rng):
    w = mo = 0.0
    beat = None
    alive = True
    period = rng.choice([1, 5, 10])
    wedge_at = rng.choice([None, rng.randint(10, 300)])
    out = [(w, mo)]
    for k in range(1, rng.randint(50, 400)):
        r = rng.random()
        if r < 0.03:
            gap = rng.uniform(4.0, 900.0)
            w += 1.0 + gap
            mo += 1.0 + rng.uniform(0.0, 0.5)
        else:
            d = 1.0 + rng.choice([0.0, 0.0, 0.0, rng.uniform(0.0, 7.0)])
            w += d
            mo += d - rng.uniform(0.0, 0.01)
        if (wedge_at is None or k < wedge_at) and k % period == 0:
            beat = w
        b = None if rng.random() < 0.08 else beat
        if rng.random() < 0.004:
            alive = False
        out.append((w, mo, b, alive))
    return out


def test_random_traces_against_a_model():
    rng = random.Random(1101)
    for _ in range(300):
        tr = random_trace(rng)
        budget, stale = rng.choice([200.0, 600.0, 5000.0]), rng.choice([30.0, 120.0])
        reason, idx = run(tr, budget=budget, stale=stale)
        # model: replay with plain variables
        (pw, pm), last_good = tr[0], None
        want = (None, None)
        for i, (w, mo, b, a) in enumerate(tr[1:]):
            susp = (w - pw) - (mo - pm) > 5.0
            pw, pm = w, mo
            if not a:
                want = ("parent_exited", i)
                break
            if b is not None:
                last_good = b
            eff = b if b is not None else (last_good if last_good is not None else tr[0][0])
            if w - tr[0][0] >= budget:
                want = ("wall_budget_exceeded", i)
                break
            if not susp and w - eff >= stale:
                want = ("heartbeat_stale", i)
                break
        assert (reason, idx) == want


# ---- oracle: the real sentinel loop, with its clocks, os and heartbeat read replaced -------------

def drive_real(ew, monkeypatch, trace, budget, stale):
    (w0, m0), polls = trace[0], trace[1:]
    cur = {"w": w0, "m": m0, "b": None, "alive": True}
    idx = {"i": -1}

    class Done(Exception):
        pass

    class FakeTime:
        def time(self):
            return cur["w"]

        def monotonic(self):
            return cur["m"]

        def sleep(self, _s):
            idx["i"] += 1
            if idx["i"] >= len(polls):
                raise Done
            w, mo, b, a = polls[idx["i"]]
            cur.update(w=w, m=mo, b=b, alive=a)

    class FakeOS:
        def kill(self, pid, sig):
            if sig == 0 and not cur["alive"]:
                raise ProcessLookupError

        def write(self, fd, data):
            return len(data)

    monkeypatch.setattr(ew, "time", FakeTime())
    monkeypatch.setattr(ew, "os", FakeOS())
    monkeypatch.setattr(ew, "_read_beat_ex",
                        lambda p: (cur["b"], None) if cur["b"] is not None else (None, OSError("unreadable")))
    try:
        reason = ew.run_watchdog(4242, "/nonexistent/heartbeat.tick", budget, stale, poll_s=1.0,
                                 suspend_threshold_s=5.0)
    except Done:
        return None, None
    return reason, idx["i"]


@pytest.mark.oracle
def test_oracle_matches_run_watchdog(monkeypatch):
    ew = pytest.importorskip("backend.core.ouroboros.governance.external_watchdog")
    rng = random.Random(77)
    for _ in range(2000):
        a = dict(now_wall=rng.uniform(0, 500), armed_wall=rng.uniform(0, 100),
                 last_beat_wall=rng.uniform(0, 500), budget_s=rng.choice([100.0, 300.0, 1000.0]),
                 stale_window_s=rng.choice([30.0, 120.0]), suspended=rng.random() < 0.3)
        assert ew.evaluate_kill(**a) == m.evaluate_kill(**a)
        md, wd = rng.uniform(0, 3), rng.uniform(0, 12)
        assert ew._suspend_detected(md, wd, 5.0) == m.suspend_detected(md, wd, 5.0)
    # Exercise 11.2's trace: a healthy parent beating every 5 s, then a 600 s host sleep.
    sleep = [(0.0, 0.0)] + [(float(t), float(t), float(t - t % 5), True) for t in range(1, 101)]
    sleep += [(701.0, 101.0, 100.0, True), (702.0, 102.0, 100.0, True), (705.0, 105.0, 705.0, True)]
    assert drive_real(ew, monkeypatch, sleep, 10_000.0, 120.0) == run(sleep, budget=10_000.0) == ("heartbeat_stale", 101)
    for _ in range(200):
        tr = random_trace(rng)
        budget, stale = rng.choice([200.0, 600.0, 5000.0]), rng.choice([30.0, 120.0])
        assert drive_real(ew, monkeypatch, tr, budget, stale) == run(tr, budget=budget, stale=stale)
