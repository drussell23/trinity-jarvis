"""Tests for Exercise 117.7: the battery check as a noisy comparator."""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_117_7_battery_comparator")


def test_four_sigma_above_the_threshold():
    assert m.p_below(0.17, 0.005) == pytest.approx(3.1671e-5, rel=1e-3)
    assert m.p_below(0.15, 0.005) == pytest.approx(0.5)
    assert m.p_below(0.10, 0.0) == 1.0 and m.p_below(0.20, 0.0) == 0.0


def test_one_sample_comparator_latches_a_good_battery_one_minute_in_six():
    assert m.false_latch_probability(0.17, 0.005, 60.0) == pytest.approx(0.1731, abs=1e-3)


def test_run_probability_small_cases_by_hand():
    assert m.run_probability(0.5, 2, 2) == pytest.approx(0.25)
    assert m.run_probability(0.5, 3, 2) == pytest.approx(3 / 8)   # HHx, THH
    assert m.run_probability(0.3, 5, 1) == pytest.approx(1 - 0.7 ** 5)
    assert m.run_probability(0.9, 4, 5) == 0.0


def test_debounce_numbers():
    assert m.false_latch_probability(0.17, 0.005, 60.0, k=2) == pytest.approx(6.017e-6, rel=1e-3)
    assert m.false_latch_probability(0.17, 0.005, 60.0, k=3) == pytest.approx(1.905e-10, rel=1e-2)
    assert m.smallest_debounce(0.17, 0.005, 3600.0, 1e-6) == 3


def test_detection_delay():
    assert m.detection_delay_s(1) == 0.0
    assert m.detection_delay_s(3) == pytest.approx(0.02)


def _brute(p, n, k):
    total = 0.0
    for mask in range(1 << n):
        bits = [(mask >> i) & 1 for i in range(n)]
        run = best = 0
        for b in bits:
            run = run + 1 if b else 0
            best = max(best, run)
        if best >= k:
            ones = sum(bits)
            total += p ** ones * (1 - p) ** (n - ones)
    return total


def test_property_dp_matches_brute_force():
    rng = random.Random(1177)
    for _ in range(60):
        p, n, k = rng.uniform(0.05, 0.95), rng.randint(1, 11), rng.randint(1, 5)
        assert m.run_probability(p, n, k) == pytest.approx(_brute(p, n, k), abs=1e-12)


def test_property_debounce_never_hurts():
    rng = random.Random(11707)
    for _ in range(40):
        soc, sigma, secs = rng.uniform(0.151, 0.2), rng.uniform(0.001, 0.02), rng.uniform(1, 120)
        probs = [m.false_latch_probability(soc, sigma, secs, k) for k in (1, 2, 3, 4)]
        assert all(b <= a + 1e-15 for a, b in zip(probs, probs[1:]))
