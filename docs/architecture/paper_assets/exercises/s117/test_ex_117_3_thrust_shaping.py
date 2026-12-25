"""Tests for Exercise 117.3: fitting a thrust vector to the envelope, then the slew."""
from __future__ import annotations

import math
import random

import pytest

from _exlib import load

m = load("ex_117_3_thrust_shaping")

HOVER = 980.665


def test_hover_side_force_is_the_tilt_cap():
    out, limits = m.fit_envelope((5000.0, 0.0, HOVER))
    assert out[0] == pytest.approx(HOVER * math.tan(0.6), abs=1e-6)  # 670.9 N, Eq. 117.13
    assert out[2] == HOVER and limits == {"tilt"}


def test_tilt_line_meets_the_magnitude_at_1651_newtons():
    up = 2000.0 * math.cos(0.6)
    assert up == pytest.approx(1650.67, abs=0.01)
    out, _ = m.fit_envelope((3000.0, 0.0, up))
    assert m.norm(out) == pytest.approx(2000.0, abs=1e-6)
    _, limits = m.fit_envelope((3000.0, 0.0, 1900.0))
    assert limits == {"max_thrust"}  # above 1,651 N the magnitude binds first


def test_vertical_part_is_kept_and_capped():
    out, limits = m.fit_envelope((0.0, 0.0, 2500.0))
    assert out == (0.0, 0.0, 2000.0) and limits == {"max_thrust"}


def test_downward_thrust_becomes_zero_and_side_goes_with_it():
    out, limits = m.fit_envelope((300.0, 0.0, -50.0))
    assert out == (0.0, 0.0, 0.0) and limits == {"tilt"}


def test_min_thrust_rescales_or_points_up():
    out, limits = m.fit_envelope((0.0, 3.0, 4.0), min_thrust=50.0)
    assert m.norm(out) == pytest.approx(50.0) and "min_thrust" in limits
    out, _ = m.fit_envelope((0.0, 0.0, 0.0), min_thrust=50.0)
    assert out == (0.0, 0.0, 50.0)


def test_slew_is_40_newtons_a_tick_along_the_step():
    out, hit = m.limit_slew((0.0, 0.0, 2000.0), (0.0, 0.0, HOVER), 0.01)
    assert hit and out[2] == pytest.approx(HOVER + 40.0)
    out, hit = m.limit_slew((30.0, 0.0, HOVER + 20.0), (0.0, 0.0, HOVER), 0.01)
    assert not hit and out == (30.0, 0.0, HOVER + 20.0)
    out, _ = m.limit_slew((300.0, 400.0, HOVER), (0.0, 0.0, HOVER), 0.01)
    assert out[0] == pytest.approx(24.0) and out[1] == pytest.approx(32.0)


def test_zero_dt_holds_the_output():
    out, hit = m.limit_slew((0.0, 0.0, 2000.0), (1.0, 2.0, 3.0), 0.0)
    assert hit and out == (1.0, 2.0, 3.0)


def test_property_shaping_keeps_the_envelope_and_the_slew():
    rng = random.Random(1173)
    prev = (0.0, 0.0, HOVER)
    for _ in range(3000):
        want = (rng.uniform(-3000, 3000), rng.uniform(-3000, 3000), rng.uniform(-500, 3000))
        fitted, _ = m.fit_envelope(want)
        assert m.in_envelope(fitted)
        out, _ = m.limit_slew(fitted, prev, 0.01)
        assert m.norm(tuple(a - b for a, b in zip(out, prev))) <= 40.0 + 1e-9
        assert m.in_envelope(out)          # Exercise 117.4: the envelope is convex
        assert out[2] >= prev[2] - 40.0 - 1e-9
        prev = out
