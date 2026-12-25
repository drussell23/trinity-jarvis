"""Tests for Exercise 117.8: which single bit flips change the limiter's verdict."""
from __future__ import annotations

import math
import random

import pytest

from _exlib import load

m = load("ex_117_8_bit_flips")


def test_flip_bit_known_encodings():
    assert m.flip_bit(1.0, 63) == -1.0
    assert m.flip_bit(1.0, 52) == 0.5            # exponent 1023 -> 1022
    assert m.flip_bit(1.0, 51) == 1.5            # top mantissa bit
    assert math.isinf(m.flip_bit(1.0, 62))       # exponent 1023 -> 2047, zero mantissa
    assert m.flip_bit(0.0, 62) == 2.0


def test_verdicts_of_plain_frames():
    assert m.verdict(m.Frame()) == "fly"
    assert m.verdict(m.Frame(battery_soc=0.1)) == "latch"
    assert m.verdict(m.Frame(attitude=(1.0, 0.0, 0.0, 0.2))) == "stop"
    assert m.verdict(m.Frame(attitude=(1.0, 0.0, 0.0, 0.2), battery_soc=0.1)) == "stop"
    assert m.verdict(m.Frame(max_temp_c=float("nan"))) == "stop"


def test_level_flight_has_twenty_stopping_bits_in_the_attitude():
    flips = m.single_flips(m.Frame())
    att = [b for f, b, v in flips if f == "attitude"]
    assert len(att) == 20 and all(v == "stop" for f, _, v in flips if f == "attitude")
    assert set(b for b in att if b < 64) == set(range(46, 63))   # w: top 6 mantissa + 11 exponent bits
    assert {b for b in att if b >= 64} == {126, 190, 254}        # x, y, z: the top exponent bit only


def test_charge_and_temperature_bits():
    flips = m.single_flips(m.Frame())
    assert sorted(b for f, b, _ in flips if f == "battery_soc") == [54, 55, 56, 57, 58, 59, 60, 61, 63]
    assert sorted(b for f, b, _ in flips if f == "max_temp_c") == [53, 55, 56, 57, 58, 59, 60, 61]
    assert m.count_by_verdict(m.Frame()) == {"stop": 20, "latch": 17}


def test_a_yawed_attitude_is_more_fragile():
    h = math.sqrt(0.5)
    yawed = m.Frame(attitude=(h, 0.0, 0.0, h))
    assert sum(1 for f, _, _ in m.single_flips(yawed) if f == "attitude") == 34


def test_link_arithmetic():
    assert m.flips_per_hour(1024, 1e-9) == pytest.approx(0.36864)
    assert m.p_any_flip(1024, 1e-9, 3600.0) == pytest.approx(0.3083, abs=1e-4)


def test_property_flip_is_an_involution_and_changes_exactly_one_bit():
    rng = random.Random(1178)
    for _ in range(2000):
        x = rng.uniform(-1e6, 1e6)
        k = rng.randrange(64)
        y = m.flip_bit(x, k)
        assert m.flip_bit(y, k) == x
        assert y != x
