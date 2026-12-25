"""Tests for Exercise 117.2: the limiter's modes, latches and clock."""
from __future__ import annotations

import random

from _exlib import load

m = load("ex_117_2_limiter_modes")

MS = 1_000_000
OK = m.State()


def flying(lim=None, ticks=3):
    """A limiter after a few nominal ticks, brain speaking every 10 ms. Returns (limiter, next sequence, now)."""
    lim = lim or m.Limiter()
    seq, now = 1, 0
    for _ in range(ticks):
        r = lim.evaluate(OK, m.Command(seq), now)
        seq, now = seq + 1, now + 10 * MS
    assert r.mode == m.NOMINAL and r.follows == "brain"
    return lim, seq, now


def test_first_tick_has_no_clock_and_a_silent_brain():
    r = m.Limiter().evaluate(OK, None, 5 * MS)
    assert (r.mode, r.verdict, r.follows, r.dt_s) == (m.FAILSAFE, "failsafe", "failsafe", 0.0)


def test_clock_backwards_is_zero_and_a_gap_counts_one_watchdog_period():
    lim, seq, now = flying()
    assert lim.evaluate(OK, m.Command(seq), now - 20 * MS).dt_s == 0.0
    assert lim.evaluate(OK, m.Command(seq + 1), now + 5_000 * MS).dt_s == 0.25


def test_silence_is_a_failsafe_that_clears():
    lim, seq, now = flying()
    quiet = lim.evaluate(OK, None, now + 260 * MS)
    assert (quiet.mode, quiet.follows) == (m.FAILSAFE, "failsafe")
    back = lim.evaluate(OK, m.Command(seq), now + 270 * MS)
    assert (back.mode, back.verdict, back.follows) == (m.NOMINAL, "passed", "brain")


def test_exactly_the_watchdog_is_not_yet_silence():
    lim, _, now = flying()
    assert lim.evaluate(OK, None, now - 10 * MS + 250 * MS).mode == m.NOMINAL


def test_attitude_is_a_failsafe_that_clears_and_the_command_is_still_taken():
    lim, seq, now = flying()
    assert lim.evaluate(m.State(attitude_out=True), m.Command(seq), now).mode == m.FAILSAFE
    assert lim.evaluate(OK, m.Command(seq), now + 10 * MS).verdict == "rejected"  # seq was taken


def test_battery_latches_rejects_the_brain_and_stays_latched():
    lim, seq, now = flying()
    r = lim.evaluate(m.State(battery_soc=0.10), m.Command(seq), now)
    assert (r.mode, r.verdict, r.follows) == (m.LATCHED, "failsafe", "failsafe")
    r = lim.evaluate(OK, m.Command(seq + 1), now + 10 * MS)
    assert (r.mode, r.follows) == (m.LATCHED, "failsafe")


def test_temperature_latches_too():
    lim, seq, now = flying()
    assert lim.evaluate(m.State(max_temp_c=90.0), m.Command(seq), now).mode == m.LATCHED


def test_stop_reasons_and_stop_beats_a_latch():
    for state, cmd in ((m.State(telemetry_valid=False), None), (OK, m.Command(99, float("nan")))):
        lim, _, now = flying()
        r = lim.evaluate(state, cmd, now)
        assert (r.mode, r.verdict, r.follows) == (m.STOPPED, "stopped", "zero")
    lim, seq, now = flying()
    lim.request_estop()
    assert lim.evaluate(OK, m.Command(seq), now).mode == m.STOPPED
    assert lim.evaluate(m.State(battery_soc=0.0), None, now + 10 * MS).mode == m.STOPPED


def test_stale_sequence_is_rejected_but_the_last_command_flies():
    lim, seq, now = flying()
    r = lim.evaluate(OK, m.Command(seq - 1), now)
    assert (r.mode, r.verdict, r.follows) == (m.NOMINAL, "rejected", "brain")


def test_reset_needs_nominal_state_and_then_waits_for_the_brain():
    lim, seq, now = flying()
    lim.request_estop()
    lim.evaluate(OK, None, now)
    assert not lim.reset_estop(m.State(battery_soc=0.1))
    assert lim.reset_estop(OK)
    assert lim.evaluate(OK, None, now + 10 * MS).mode == m.FAILSAFE
    assert lim.evaluate(OK, m.Command(1), now + 20 * MS).verdict == "failsafe"   # restarted count: stale
    assert lim.evaluate(OK, m.Command(seq), now + 30 * MS).mode == m.NOMINAL


def test_property_stopped_and_latched_never_leave_without_a_reset():
    rng = random.Random(1170)
    for _ in range(200):
        lim, seq, now = m.Limiter(), 1, 0
        trapped = None
        for _ in range(60):
            state = m.State(telemetry_valid=rng.random() > 0.03, battery_soc=rng.choice([1.0, 1.0, 0.1]),
                            attitude_out=rng.random() < 0.1)
            cmd = m.Command(seq) if rng.random() < 0.8 else None
            seq, now = seq + rng.choice([1, 1, 0]), now + rng.choice([10, 10, 300]) * MS
            mode = lim.evaluate(state, cmd, now).mode
            if trapped == m.STOPPED:
                assert mode == m.STOPPED
            if trapped == m.LATCHED:
                assert mode in (m.LATCHED, m.STOPPED)
            if mode in (m.STOPPED, m.LATCHED) and trapped != m.STOPPED:
                trapped = mode
