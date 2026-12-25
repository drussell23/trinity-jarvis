"""Tests for Exercise 119.2. Run: pytest docs/architecture/paper_assets/exercises/s119 -k ex_119_2"""
from __future__ import annotations

import math
import random

import pytest

from _exlib import load

m = load("ex_119_2_exact_interval")


def pmf(i, n, p):
    return math.comb(n, i) * p ** i * (1 - p) ** (n - i)


def test_binom_cdf_edges_and_values():
    assert m.binom_cdf(-1, 5, 0.3) == 0.0
    assert m.binom_cdf(5, 5, 0.3) == 1.0
    assert m.binom_cdf(0, 5, 0.5) == pytest.approx(1 / 32)
    assert m.binom_cdf(2, 4, 0.5) == pytest.approx(11 / 16)


def test_five_of_five():
    lo, hi = m.clopper_pearson(5, 5)
    assert hi == 1.0
    assert lo == pytest.approx(0.025 ** 0.2, abs=1e-9)
    assert round(lo, 3) == 0.478
    # Problem 3's one-sided bound, about 0.55.
    assert m.all_success_lower(5) == pytest.approx(0.05 ** 0.2)
    assert round(m.all_success_lower(5), 3) == 0.549


def test_paper_counts():
    lo, hi = m.clopper_pearson(6, 24)
    assert (round(lo, 3), round(hi, 3)) == (0.098, 0.467)
    lo, hi = m.clopper_pearson(29, 138)
    assert (round(lo, 3), round(hi, 3)) == (0.145, 0.288)
    lo, hi = m.clopper_pearson(0, 10)
    assert lo == 0.0 and hi == pytest.approx(1 - 0.025 ** 0.1, abs=1e-9)


def test_zero_event_and_rule_of_three():
    assert m.zero_event_upper(30) == pytest.approx(1 - 0.05 ** (1 / 30))
    for n in (5, 10, 30, 100, 300):
        assert m.zero_event_upper(n) < 3 / n          # the rule of three is a little generous
    assert m.zero_event_upper(300) == pytest.approx(3 / 300, rel=0.01)


def test_runs_needed():
    assert m.runs_needed(0.9) == 29
    assert m.runs_needed(0.8) == 14
    assert m.runs_needed(0.95) == 59
    assert m.runs_needed(0.5) == 5
    assert m.runs_needed(0.04) == 1
    assert m.runs_needed(0.9, conf=0.99) == 44


def test_invalid_inputs():
    for bad in ((6, 5), (-1, 5), (0, 0)):
        with pytest.raises(ValueError):
            m.clopper_pearson(*bad)
    for conf in (0.0, 1.0, 1.5):
        with pytest.raises(ValueError):
            m.clopper_pearson(1, 5, conf)
    with pytest.raises(ValueError):
        m.runs_needed(1.0)
    with pytest.raises(ValueError):
        m.all_success_lower(0)


def test_random_tail_equations_and_coverage():
    rng = random.Random(119)
    for _ in range(60):
        n = rng.randint(1, 25)
        k = rng.randint(0, n)
        conf = rng.choice((0.8, 0.9, 0.95, 0.99))
        lo, hi = m.clopper_pearson(k, n, conf)
        half = (1 - conf) / 2
        assert 0.0 <= lo <= k / n <= hi <= 1.0
        if k > 0:
            assert sum(pmf(i, n, lo) for i in range(k, n + 1)) == pytest.approx(half, abs=1e-8)
        if k < n:
            assert sum(pmf(i, n, hi) for i in range(k + 1)) == pytest.approx(half, abs=1e-8)
    # The exact interval never covers less than promised (a model: sum over every outcome).
    for _ in range(25):
        n, p = rng.randint(1, 15), rng.random()
        cover = sum(pmf(k, n, p) for k in range(n + 1)
                    if m.clopper_pearson(k, n, 0.9)[0] <= p <= m.clopper_pearson(k, n, 0.9)[1])
        assert cover >= 0.9 - 1e-9


def test_random_runs_needed_is_the_least():
    rng = random.Random(1190)
    for _ in range(200):
        target, conf = rng.uniform(0.01, 0.995), rng.uniform(0.5, 0.999)
        n = m.runs_needed(target, conf)
        assert m.all_success_lower(n, conf) >= target - 1e-12
        if n > 1:
            assert m.all_success_lower(n - 1, conf) < target + 1e-12
