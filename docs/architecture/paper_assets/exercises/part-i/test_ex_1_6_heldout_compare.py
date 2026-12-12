"""Tests for Exercise 1.6. Run: pytest docs/architecture/paper_assets/exercises/part-i -k ex_1_6"""
from __future__ import annotations

import math
import random
from fractions import Fraction

import pytest

from _exlib import load

m = load("ex_1_6_heldout_compare")


def run(gains, fp="fp1", rewards=None, prefix="t"):
    rewards = rewards or [None] * len(gains)
    return {"fingerprint": fp, "results": [{"task_id": f"{prefix}{i}", "gain": g, "reward": r}
                                           for i, (g, r) in enumerate(zip(gains, rewards))]}


def test_gain():
    assert m.gain(0.75, 0.5) == 0.5
    assert m.gain(0.25, 0.5) == 0.0            # worse than leaving the code alone clips to 0
    assert m.gain(1.0, 0.0) == 1.0 and m.gain(1.0, 1.0) == 0.0 and m.gain(0.9, 1.2) == 0.0
    assert m.gain(1.5, 0.0) == 1.0


def test_sign_test_p():
    assert m.sign_test_p(0, 0) is None
    assert m.sign_test_p(5, 0) == 1 / 32
    assert m.sign_test_p(0, 5) == 1.0
    assert m.sign_test_p(4, 1) == 6 / 32
    for w in range(0, 12):
        for l in range(0, 12 - w):
            if w + l:
                exact = Fraction(sum(math.comb(w + l, k) for k in range(w, w + l + 1)), 2 ** (w + l))
                assert m.sign_test_p(w, l) == float(min(exact, 1))


def test_min_differing_tasks():
    # §4.1: "can reach alpha = 0.05 only when n >= 5 (0.5**5 ~ 0.031)".
    assert m.min_differing_tasks(0.05) == 5
    assert m.min_differing_tasks(0.0625) == 5      # strict: 2**-4 == 0.0625 is not below it
    assert m.min_differing_tasks(0.01) == 7 and m.min_differing_tasks(0.5) == 2


def test_incomparable():
    assert m.compare(run([1.0]), run([0.0], fp="fp2")) == {"verdict": "incomparable"}


def test_verdicts():
    assert m.compare(run([1] * 4 + [0] * 26), run([0] * 30))["verdict"] == "undecidable"   # 4 wins, 26 ties
    better = m.compare(run([1] * 5 + [0.5] * 25), run([0] * 5 + [0.5] * 25))
    assert (better["verdict"], better["wins"], better["losses"], better["ties"], better["tasks"]) == \
        ("better", 5, 0, 25, 30)
    assert m.compare(run([0] * 6), run([0.2] * 6))["verdict"] == "worse"
    nd = m.compare(run([1, 1, 1, 0, 0, 0]), run([0, 0, 0, 1, 1, 1]))
    assert nd["verdict"] == "no_detectable_difference" and nd["p_better"] == nd["p_worse"] == 21 / 32


def test_a_tie_is_not_a_win_and_mean_is_not_the_test():
    # One huge win, five small losses: the mean improves, the sign test does not say better.
    new = run([1.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    old = run([0.0, 0.1, 0.1, 0.1, 0.1, 0.1])
    r = m.compare(new, old)
    assert r["mean_gain_delta"] == round((1.0 - 0.5) / 6, 4) > 0
    assert r["verdict"] == "no_detectable_difference" and r["p_worse"] == 7 / 64


def test_exclusion_pairing_and_rewards():
    new = run([1, 1, 1, 1, 1, 1, 1], rewards=[0.9, 0.9, None, 0.9, 0.9, 0.9, 0.9])
    old = run([0, 0, 0, 0, 0, 0], rewards=[0.5, 0.5, 0.5, None, 0.5, 0.5])   # t6 missing from old
    r = m.compare(new, old, exclude=["t0", "t1", "nope"])
    assert r["tasks"] == 4 and r["excluded"] == 2 and r["wins"] == 4
    assert r["verdict"] == "undecidable"
    assert r["mean_reward_delta"] == 0.4 and r["reward_without_capability"] is True
    r2 = m.compare(new, old)
    assert r2["verdict"] == "better" and r2["reward_without_capability"] is False
    assert m.compare(run([]), run([]))["mean_gain_delta"] is None


def test_randomised_against_a_fraction_model():
    rng = random.Random(31)
    for _ in range(300):
        n = rng.randint(0, 35)
        old = [rng.choice([0.0, 0.25, 0.5, 1.0]) for _ in range(n)]
        new = [rng.choice([o, o, 0.0, 0.5, 1.0]) for o in old]
        r = m.compare(run(new), run(old))
        w = sum(a > b for a, b in zip(new, old))
        l = sum(a < b for a, b in zip(new, old))
        assert (r["wins"], r["losses"], r["ties"]) == (w, l, n - w - l)
        p = lambda a, b: Fraction(sum(math.comb(a + b, k) for k in range(a, a + b + 1)), 2 ** (a + b))
        if w + l == 0 or Fraction(1, 2 ** (w + l)) >= Fraction(1, 20):
            want = "undecidable"
        elif p(w, l) < Fraction(1, 20):
            want = "better"
        elif p(l, w) < Fraction(1, 20):
            want = "worse"
        else:
            want = "no_detectable_difference"
        assert r["verdict"] == want


KEYS = ("verdict", "tasks", "excluded", "wins", "losses", "ties", "p_better", "p_worse", "alpha",
        "mean_gain_delta", "mean_reward_delta", "reward_without_capability")


@pytest.mark.oracle
def test_agrees_with_the_real_benchmark():
    hb = pytest.importorskip("backend.core.ouroboros.governance.observability.heldout_benchmark")
    rng = random.Random(77)
    for trial in range(300):
        n = rng.randint(0, 32)
        old_g = [rng.random() if rng.random() < 0.5 else rng.choice([0.0, 1.0]) for _ in range(n)]
        new_g = [g if rng.random() < 0.4 else rng.random() for g in old_g]
        rew = lambda: [rng.choice([None, round(rng.random(), 3)]) for _ in range(n)]
        new, old = run(new_g, rewards=rew()), run(old_g, rewards=rew())
        excl = [f"t{i}" for i in range(n) if rng.random() < 0.1] + (["zz"] if trial % 7 == 0 else [])
        alpha = rng.choice([0.05, 0.01, 0.1])
        real = hb.compare(new, old, alpha=alpha, exclude=excl)
        mine = m.compare(new, old, alpha=alpha, exclude=excl)
        assert {k: mine[k] for k in KEYS} == {k: real[k] for k in KEYS}
    assert m.compare(run([1]), run([1], fp="x")) == {"verdict": hb.compare(run([1]), run([1], fp="x"))["verdict"]}
    for w, l in [(0, 0), (3, 2), (10, 0), (0, 7), (13, 17)]:
        assert m.sign_test_p(w, l) == hb._sign_test_p(w, l)
    for _ in range(200):
        a, b = rng.uniform(-0.2, 1.2), rng.uniform(-0.2, 1.2)
        assert m.gain(a, b) == hb.gain(a, b)
