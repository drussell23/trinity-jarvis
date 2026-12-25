"""Tests for Exercise 117.1: the braking horizon and its inverse."""
from __future__ import annotations

import math
import random

import pytest

from _exlib import load

m = load("ex_117_1_braking_reach")

HOVER = m.MASS_KG * m.G


def worked() -> "m.Approach":
    """§117.5: sinking at 10 m/s from a steady descent at hover thrust."""
    return m.floor_approach(height_m=50.0, sink_m_s=10.0, output_up_n=HOVER)


def test_floor_approach_matches_the_worked_stop():
    a = worked()
    assert a.decel == pytest.approx(8.15468, abs=1e-5)
    assert a.reaction_s == pytest.approx(0.213867, abs=1e-6)
    assert a.accel_now == pytest.approx(0.4, abs=1e-9)
    assert a.distance == pytest.approx(49.9)
    assert a.end_speed == 0.5


def test_ramp_position_constant_jerk():
    assert m.ramp_position(0.4, 40.0, 10.004, 0.213867) == pytest.approx(2.0835, abs=1e-3)
    assert m.ramp_position(1.0, 0.0, 2.0, 3.0) == pytest.approx(2.0 * 3.0 + 0.5 * 9.0)


def test_reach_is_the_section_117_5_total():
    assert m.reach(worked(), 10.0) == pytest.approx(7.3294, abs=1e-3)


def test_reach_zero_when_already_slow_enough():
    a = m.Approach(distance=5.0, decel=8.0, hold_s=0.01, reaction_s=0.1, accel_now=-1.0, end_speed=0.5)
    assert m.reach(a, 0.4) == 0.0


def test_reach_slows_during_the_hold():
    a = m.Approach(distance=5.0, decel=8.0, hold_s=0.01, reaction_s=0.2, accel_now=-30.0, end_speed=0.5)
    tau = (0.6 - 0.5) / 30.0
    assert m.reach(a, 0.6) == pytest.approx(0.6 * tau - 15.0 * tau * tau)


def test_reach_stops_inside_the_ramp():
    a = m.Approach(distance=5.0, decel=8.155, hold_s=0.01, reaction_s=0.214, accel_now=0.4, end_speed=0.5)
    d = m.reach(a, 1.0)
    assert 0.0 < d < 1.0 * (0.01 + 0.214) + 0.05


def test_stoppable_speed_inverts_the_worked_stop():
    a = worked()
    a = m.Approach(7.3294, a.decel, a.hold_s, a.reaction_s, a.accel_now, a.end_speed)
    assert m.stoppable_speed(a) == pytest.approx(10.0, abs=2e-3)


def test_stoppable_speed_at_or_past_the_boundary():
    a = worked()
    at = m.Approach(0.0, a.decel, a.hold_s, a.reaction_s, a.accel_now, 0.5)
    assert m.stoppable_speed(at) == 0.5
    past = m.Approach(-2.0, 8.0, 0.01, 0.2, 0.4, 0.0)
    assert m.stoppable_speed(past) == pytest.approx(-math.sqrt(2.0 * 8.0 * 2.0))


def test_stoppable_speed_near_the_floor_uses_the_bisection():
    a = worked()
    near = m.Approach(0.05, a.decel, a.hold_s, a.reaction_s, a.accel_now, a.end_speed)
    v_b = near.end_speed - m.gain_to_braking(near)
    assert m.reach(near, v_b) > near.distance  # so the answer lies below v_b, in the ramp
    v = m.stoppable_speed(near)
    assert 0.0 < v < v_b
    assert m.reach(near, v) <= 0.05 + 1e-9 < m.reach(near, v + 1e-3)


def _random_approach(rng: random.Random) -> "m.Approach":
    return m.Approach(
        distance=rng.uniform(0.01, 60.0), decel=rng.uniform(2.0, 10.0), hold_s=0.01,
        reaction_s=rng.uniform(0.0, 0.4), accel_now=rng.uniform(-2.0, 9.8), end_speed=rng.choice([0.0, 0.5]),
    )


def test_property_reach_grows_with_speed_and_the_inverse_fits():
    rng = random.Random(117)
    for _ in range(400):
        a = _random_approach(rng)
        speeds = sorted(rng.uniform(0.0, 20.0) for _ in range(6))
        reaches = [m.reach(a, v) for v in speeds]
        assert all(r2 >= r1 - 1e-9 for r1, r2 in zip(reaches, reaches[1:]))
        v = m.stoppable_speed(a)
        assert m.reach(a, max(v, 0.0)) <= a.distance + 1e-6
        if v > 0.0:
            assert m.reach(a, v + 0.01) > a.distance - 1e-6
