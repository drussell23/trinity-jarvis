"""Tests for Exercise 121.2: fusing a branch and checking its wire."""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_121_2_branch_fusing")

PALM_PEAK_W = (2 + 6 + 40 + 50) / 0.92 + 30     # node converter at 92 %, the pump on the main bus
BOOT_PEAK_W = (2 + 6 + 40 + 80) / 0.92 + 60
TOTAL_PEAK_W = 723.756                          # budget()["total"]["peak_w"], snapshot 723.76


def test_the_arm_branch_is_the_tightest():
    r = m.circuit("arm_l", PALM_PEAK_W, m.MAIN_MIN_V, "awg_18", 2, 1.6535)
    assert r["peak_a"] == pytest.approx(7.5845, abs=1e-4)
    assert (r["fuse_a"], r["ampacity_a"]) == (10.0, 10.0)        # 9.48 A needed; the fuse equals the wire
    assert r["drop_v"] == pytest.approx(0.5242, abs=1e-4)
    assert r["drop_fraction"] == pytest.approx(0.0291, abs=1e-4)
    assert m.problems([r]) == []


def test_the_leg_branch():
    r = m.circuit("leg_l", BOOT_PEAK_W, m.MAIN_MIN_V, "awg_14", 2, 1.3599)
    assert r["peak_a"] == pytest.approx(11.0628, abs=1e-4)
    assert (r["fuse_a"], r["ampacity_a"]) == (15.0, 17.0)
    assert r["drop_fraction"] == pytest.approx(0.0138, abs=1e-4)
    assert m.problems([r]) == []


def test_pack_feed_needs_two_pairs():
    two = m.circuit("pack_feed", TOTAL_PEAK_W, m.MAIN_MIN_V, "awg_10", 4, 0.3102)
    assert two["peak_a"] == pytest.approx(40.2087, abs=1e-3)
    assert (two["fuse_a"], two["ampacity_a"]) == (60.0, 66.0)
    assert two["drop_v"] == pytest.approx(0.0409, abs=1e-4)
    one = m.circuit("pack_feed", TOTAL_PEAK_W, m.MAIN_MIN_V, "awg_10", 2, 0.3102)
    assert one["ampacity_a"] == 33.0 and one["drop_v"] == pytest.approx(2 * two["drop_v"])
    assert m.problems([one]) == ["pack_feed: no fuse of 1.25 x 40.2 A within the wire's 33.0 A"]


def test_earlier_leg_on_awg_16_is_caught():
    r = m.circuit("leg_l", BOOT_PEAK_W, m.MAIN_MIN_V, "awg_16", 2, 1.3599)
    assert (r["fuse_a"], r["ampacity_a"]) == (15.0, 13.0)
    assert m.problems([r]) == ["leg_l: no fuse of 1.25 x 11.1 A within the wire's 13.0 A"]


def test_arm_on_awg_20_fails_both_checks_in_order():
    r = m.circuit("arm_l", PALM_PEAK_W, m.MAIN_MIN_V, "awg_20", 2, 1.6535)
    assert r["drop_fraction"] == pytest.approx(0.0464, abs=1e-4)
    assert m.problems([r]) == ["arm_l: no fuse of 1.25 x 7.6 A within the wire's 7.5 A", "arm_l: drops 4.6 % at peak"]


def test_edges_of_fuse_and_pairs():
    assert m.pick_fuse(8.0) == 10.0                              # exactly 1.25 x 8 = 10
    assert m.pick_fuse(48.1) is None                             # 60.1 A needed, 60 A is the largest
    assert m.pick_fuse(1.0, ratings=[5.0, 2.0, 1.0]) == 2.0      # unsorted ratings
    assert [m.pairs(c) for c in (1, 2, 3, 4, 5)] == [1, 1, 1, 2, 2]
    big = m.circuit("x", 50.0 * 18.0, 18.0, "awg_8", 2, 0.1)
    assert big["fuse_a"] is None and m.problems([big])[0].startswith("x: no fuse of 1.25 x 50.0 A")


def test_backup_feed_at_the_backup_voltage():
    r = m.circuit("backup_feed", 4.5455, m.BACKUP_MIN_V, "awg_20", 2, 0.3201)
    assert r["peak_a"] == pytest.approx(0.7576, abs=1e-4) and r["fuse_a"] == 1.0
    assert r["drop_fraction"] == pytest.approx(0.0027, abs=1e-4)


def test_property_against_simple_models():
    rng = random.Random(1212)
    for _ in range(300):
        awg = rng.choice(sorted(m.WIRE))
        cond, length = rng.randint(1, 8), rng.uniform(0.05, 3.0)
        peak_w, volts = rng.uniform(0.1, 900.0), rng.choice([m.MAIN_MIN_V, m.BACKUP_MIN_V])
        r = m.circuit("c", peak_w, volts, awg, cond, length)
        fits = [f for f in m.FUSE_RATINGS_A if f >= 1.25 * r["peak_a"]]
        assert r["fuse_a"] == (min(fits) if fits else None)
        if cond % 2 == 0:   # doubling the pairs halves the drop and doubles the ampacity
            wider = m.circuit("c", peak_w, volts, awg, 2 * cond, length)
            assert wider["drop_v"] == pytest.approx(r["drop_v"] / 2)
            assert wider["ampacity_a"] == pytest.approx(2 * r["ampacity_a"])
        assert r["drop_v"] == pytest.approx(r["peak_a"] * 2 * length * m.WIRE[awg][0] / 1000 / max(1, cond // 2))
        bad = m.problems([r])
        assert any("no fuse" in p for p in bad) == (r["fuse_a"] is None or r["fuse_a"] > r["ampacity_a"])
        assert any("drops" in p for p in bad) == (r["drop_fraction"] > 0.03)
