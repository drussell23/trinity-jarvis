"""Tests for Exercise 3.5. Run: pytest docs/architecture/paper_assets/exercises/part-iii -k ex_3_5"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_3_5_timeout_ladder")


def test_shard_buckets():
    assert [m.shard_bucket(n) for n in (-3, 0, 1, 2, 3, 4, 5, 17, 32, 33)] == [
        "python:n0", "python:n0", "python:n1", "python:n2", "python:n4", "python:n4", "python:n8",
        "python:n32", "python:n32", "python:n32+"]
    assert m.shard_bucket(9, cap=8) == "python:n8+"


@pytest.mark.parametrize("budget, projected, kw, want", [
    (1530, 0.0, {}, (510.0, 127)),       # the bt-2026-09-08 op, cold: the ladder share, not 120
    (1530, 400.0, {}, (510.0, 127)),     # warm 800 s wanted, clamped to the share
    (1530, 30.0, {}, (120.0, 30)),       # a small projection is lifted to the legacy floor
    (300, 0.0, {}, (120.0, 30)),         # share 100 < floor: the floor wins (see Exercise 3.7)
    (90, 50.0, {}, (90.0, 22)),          # budget below the floor: the budget wins
    (3, 10.0, {}, (5.0, 1)),             # absolute floor
    (0, 999.0, {}, (5.0, 1)),            # exhausted: never a long wall
    (-7, 0.0, {}, (5.0, 1)),
    (1000, 0.0, {"depth": 1}, (900.0, 225)),   # retries disabled: max_frac guard
    (1530, 0.0, {"operator_ceiling_s": 200.0}, (200.0, 50)),
    (1530, 0.0, {"operator_ceiling_s": -1.0}, (510.0, 127)),
])
def test_derive_wall(budget, projected, kw, want):
    assert m.derive_wall(budget, projected, **kw) == pytest.approx(want)


def test_wall_invariants_random():
    rng = random.Random(35)
    for _ in range(2000):
        b = rng.choice([0.0, rng.uniform(0, 50), rng.uniform(50, 2000)])
        pr = rng.choice([0.0, rng.uniform(0.1, 1500)])
        wall, per = m.derive_wall(b, pr)
        assert wall >= 5.0 and 1 <= per <= wall
        if b > 5.0:
            assert wall <= b                         # never exceeds the budget
        if b >= 120.0:
            assert wall >= 120.0                     # never below the legacy floor when affordable
        if b >= 3 * 120.0:
            assert 3 * wall <= b + 1e-9              # the whole ladder fits (Exercise 3.7)
        # monotone in a warm projection
        w2, _ = m.derive_wall(b, pr + rng.uniform(0.1, 300)) if pr > 0 else (wall, 0)
        assert w2 >= wall - 1e-9


def test_iteration_cost_and_admit_examples():
    assert m.iteration_cost(100, 3) == pytest.approx(250.0)
    assert m.iteration_cost(100, 0) == 0.0 and m.iteration_cost(0, 3) == 0.0
    assert m.admit(1000, 3, 100) == 3          # 250 <= 1000: FULL
    assert m.admit(200, 3, 100) == 2           # 250 > 200, n=2 costs 187.5: PRUNED
    assert m.admit(187.5, 3, 100) == 2         # exact boundary fits
    assert m.admit(124.9, 3, 100) == 0         # one candidate needs 125: STOP
    assert m.admit(0, 3, 100) == 0 and m.admit(-5, 3, 0) == 0
    assert m.admit(10, 3, 0) == 3              # cold start admits all
    assert m.admit(10, 0, 100) == 0
    assert m.admit(130, 5, 100, k=0.0) == 5 and m.admit(120, 5, 100, k=0.0) == 0


def _admit_model(rem, offered, per, k, s):
    if offered <= 0:
        return offered
    if rem <= 0:
        return 0
    if per <= 0:
        return offered
    cost = lambda n: per * (1.0 + k * (n - 1)) * s
    if cost(offered) <= rem:
        return offered
    for n in range(offered - 1, 0, -1):
        if cost(n) <= rem:
            return n
    return 0


def test_admit_matches_the_scan_including_boundaries():
    rng = random.Random(350)
    for _ in range(4000):
        per = rng.choice([0.0, rng.uniform(1, 400), float(rng.randint(1, 400))])
        k = rng.choice([0.5, 0.0, 1.0, rng.uniform(0, 1), 0.1])
        s = rng.choice([1.25, 1.0, rng.uniform(1, 2)])
        offered = rng.randint(0, 2000)
        n0 = rng.randint(1, max(1, offered))
        rem = rng.choice([per * (1.0 + k * (n0 - 1)) * s, rng.uniform(-10, 5000), rng.uniform(0, 1e6)])
        assert m.admit(rem, offered, per, k, s) == _admit_model(rem, offered, per, k, s), (rem, offered, per, k, s)


def test_negotiate_depth():
    assert m.negotiate_depth(890, 2, 3, 228) == 0        # one iteration of 570 s: no retry
    assert m.negotiate_depth(2000, 2, 3, 228) == 2       # 3 affordable -> 2 retries
    assert m.negotiate_depth(1200, 2, 3, 228) == 1
    assert m.negotiate_depth(10_000, 2, 3, 228) == 2     # never raises the configured depth
    assert m.negotiate_depth(100, 2, 3, 0) == 2          # cold keeps it
    assert m.negotiate_depth(0, 2, 3, 228) == 0
    assert m.negotiate_depth(100, -1, 3, 0) == 0
    assert m.negotiate_depth(500, 2, 0, 100) == 2        # n_candidates floored at 1: cost 125, 4 affordable


@pytest.mark.oracle
def test_agrees_with_the_real_derivation_and_planner(monkeypatch):
    td = pytest.importorskip("backend.core.ouroboros.governance.test_timeout_derivation")
    lp = pytest.importorskip("backend.core.ouroboros.governance.validate_ladder_planner")
    for var in ("JARVIS_MAX_VALIDATE_RETRIES", "JARVIS_TEST_TIMEOUT_S", "JARVIS_TEST_PER_TEST_FRACTION",
                "JARVIS_TEST_TIMEOUT_SAFETY", "JARVIS_TEST_TIMEOUT_MAX_BUDGET_FRACTION",
                "JARVIS_TEST_SHARD_BUCKET_CAP", "JARVIS_VALIDATE_LADDER_PLANNER_ENABLED",
                "JARVIS_VALIDATION_RESERVE_CONCURRENCY_K", "JARVIS_VALIDATE_LADDER_SAFETY"):
        monkeypatch.delenv(var, raising=False)
    assert (td._DEFAULT_MAX_VALIDATE_RETRIES, td._DEFAULT_LEGACY_TIMEOUT_S, td._DEFAULT_PER_TEST_FRACTION,
            td._DEFAULT_SAFETY, td._DEFAULT_MAX_BUDGET_FRACTION, td._DEFAULT_BUCKET_CAP, td._ABSOLUTE_FLOOR_S) == (
        m.DEFAULT_MAX_VALIDATE_RETRIES, m.LEGACY_FLOOR_S, m.PER_TEST_FRACTION, m.TIMEOUT_SAFETY,
        m.MAX_BUDGET_FRACTION, m.BUCKET_CAP, m.ABSOLUTE_FLOOR_S)
    assert (lp._DEFAULT_CONCURRENCY_K, lp._DEFAULT_SAFETY) == (m.CONCURRENCY_K, m.LADDER_SAFETY)
    for n in range(-2, 70):
        assert m.shard_bucket(n) == td.shard_bucket(n)
    rng = random.Random(3500)
    proj = {"v": 0.0}
    # The learned cost is stubbed: no estimator state is read or written.
    monkeypatch.setattr(td, "_project_shard_cost",
                        lambda n: (proj["v"], "observed_bucket" if proj["v"] > 0 else "cold_start"))
    for _ in range(1500):
        proj["v"] = rng.choice([0.0, rng.uniform(0.5, 1200)])
        b = rng.choice([0.0, rng.uniform(0, 60), rng.uniform(60, 3000), -3.0])
        cap = rng.choice([None, None, rng.uniform(1, 600)])
        plan = td.derive_test_timeouts(budget_s=b, shard_size=4, operator_ceiling_s=cap)
        assert m.derive_wall(b, proj["v"], operator_ceiling_s=cap) == (pytest.approx(plan.invocation_s), plan.per_test_s)
    per = {"v": 0.0}
    monkeypatch.setattr(lp, "_per_candidate_cost_s", lambda n: (per["v"], "observed_bucket"))
    for _ in range(1500):
        per["v"] = rng.choice([0.0, rng.uniform(1, 500)])
        offered = rng.randint(0, 6)
        rem = rng.choice([rng.uniform(-50, 3000), m.iteration_cost(per["v"], rng.randint(1, 6))])
        plan = lp.plan_iteration(remaining_s=rem, candidates=list(range(offered)))
        assert m.admit(rem, offered, per["v"]) == plan.admit
        cfg = rng.randint(0, 3)
        nd = lp.negotiate_depth(remaining_s=rem, configured_depth=cfg, n_candidates=offered)
        assert m.negotiate_depth(rem, cfg, offered, per["v"]) == nd.depth
