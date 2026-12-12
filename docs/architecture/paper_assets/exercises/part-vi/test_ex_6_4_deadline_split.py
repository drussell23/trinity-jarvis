"""Tests for Exercise 6.4. Run: pytest docs/architecture/paper_assets/exercises/part-vi -k ex_6_4"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_6_4_deadline_split")


@pytest.mark.parametrize("args, want", [
    ((243.8, "trivial", "standard"), 49.1257),     # §42.7 worked example A
    ((399.0, "moderate", "standard"), 90.0),       # example B: max_wait / RT cap
    ((120.0, "moderate", "standard"), 84.006),     # the Challenge 1 comparison
    ((399.0, "trivial", "standard"), 80.3985),
    ((120.0, "architectural", "standard"), 78.0),  # not in the table: base 0.65
    ((120.0, "", "standard"), 78.0),
    ((50.0, "trivial", "standard"), 10.075),
    ((50.0, "trivial", "complex"), 40.0075),       # COMPLEX: f >= 0.80, reserve only 10 s
    ((243.8, "trivial", "complex"), 90.0),         # the 120 s max_wait never binds
    ((120.0, "trivial", "informational"), 24.18),  # unknown route: standard profile ...
    ((120.0, "moderate", "informational"), 30.0),  # ... with the 30 s reflex RT cap
    ((100.0, "complex", "immediate"), 0.0),
    ((500.0, "complex", "background"), 180.0),
    ((100.0, "complex", "background"), 100.0),
    ((500.0, "complex", "speculative"), 300.0),
    ((0.0, "moderate", "standard"), 0.0),
    ((-3.0, "moderate", "standard"), 0.0),
])
def test_tier0_budget(args, want):
    assert m.tier0_budget(*args) == pytest.approx(want, abs=1e-3)


@pytest.mark.parametrize("T, kw, want", [
    (10, {}, 6.5), (46, {}, 29.9), (46.2, {}, 30.0), (100, {}, 30.0), (2000, {}, 30.0),
    (100, {"heavy": True}, 65.0), (220, {"heavy": True}, 75.0),
    (360, {"force_batch": True}, 300.0), (120, {"force_batch": True, "fallback_dead": True}, 120.0),
    (220, {"fallback_dead": True}, 180.0), (2000, {"fallback_dead": True, "local_seat": True}, 1200.0),
    (90, {"local_seat": True}, 30.0),              # local_seat alone changes nothing
    (0, {}, 0.0), (-1, {"force_batch": True}, 0.0),
])
def test_primary_budget(T, kw, want):
    assert m.primary_budget(T, **kw) == pytest.approx(want)


@pytest.mark.parametrize("route, cx, ro, want", [
    ("standard", "moderate", False, 360.0), ("standard", "trivial", False, 120.0),
    ("standard", "", False, 120.0), ("complex", "trivial", False, 180.0),
    ("complex", "simple", False, 360.0), ("background", "trivial", True, 570.0),
    ("background", "moderate", True, 570.0), ("background", "moderate", False, 360.0),
    ("immediate", "complex", False, 120.0), ("IMMEDIATE ", "complex", False, 120.0),
])
def test_fallback_cap(route, cx, ro, want):
    assert m.fallback_cap(route, cx, ro) == want


def test_fallback_budget_is_a_max_before_a_min():
    assert m.fallback_budget(194.674, "standard", "trivial") == pytest.approx(120.0)
    assert m.fallback_budget(309.0, "standard", "moderate") == pytest.approx(360.0)
    assert m.fallback_budget(12.6, "standard", "moderate") == pytest.approx(360.0)   # >> 12.6 left
    assert m.fallback_budget(60.0, "standard", "trivial") == pytest.approx(90.0)
    assert m.fallback_budget(5.0, "standard", "moderate") is None
    assert m.fallback_budget(5.01, "standard", "trivial") == pytest.approx(90.0)


def test_worked_example_a():
    dw = m.paid_cascade(243.8, "trivial", dw_primary=True)
    assert dw["tier0_end"] == pytest.approx(49.126, abs=1e-3) and dw["primary_start"] is None
    assert dw["fallback_end"] == pytest.approx(169.126, abs=1e-3)
    assert dw["gate"] == pytest.approx(258.8)
    jp = m.paid_cascade(243.8, "trivial", dw_primary=False)
    assert jp["primary_end"] - jp["primary_start"] == pytest.approx(30.0)
    assert jp["fallback_end"] == pytest.approx(199.126, abs=1e-3)
    assert jp["fallback_granted"] == pytest.approx(120.0)


def test_worked_example_b_the_gate_wins():
    plain = m.paid_cascade(399.0, "moderate", dw_primary=True)
    assert plain["fallback_requested_end"] == pytest.approx(450.0)
    assert plain["fallback_end"] == pytest.approx(414.0) and plain["fallback_granted"] == pytest.approx(324.0)
    ext = m.paid_cascade(399.0, "moderate", dw_primary=True, dw_streaming_at_budget=True)
    assert ext["tier0_end"] == pytest.approx(120.0)
    assert ext["fallback_granted"] == pytest.approx(294.0)
    jp = m.paid_cascade(399.0, "moderate", dw_primary=False)
    assert jp["fallback_start"] == pytest.approx(120.0) and jp["fallback_granted"] == pytest.approx(294.0)


def test_extension_is_refused_when_it_would_eat_the_reserve():
    r = m.paid_cascade(50.0, "trivial", dw_primary=True, dw_streaming_at_budget=True)
    assert r["tier0_end"] == pytest.approx(10.075 + 14.925)    # min(30, 39.925 - 25) = 14.925 > 5
    r = m.paid_cascade(40.0, "moderate", dw_primary=True, dw_streaming_at_budget=True)
    assert r["tier0_end"] == pytest.approx(m.tier0_budget(40.0, "moderate"))   # 15 - 25 < 5


def test_invariants_on_random_ops():
    rng = random.Random(64)
    cxs = list(m.COMPLEXITY_MULTIPLIER) + ["architectural", ""]
    for _ in range(2000):
        T = rng.uniform(1, 1200)
        cx, route = rng.choice(cxs), rng.choice(["standard", "complex"])
        b0 = m.tier0_budget(T, cx, route)
        assert 0 <= b0 <= min(0.9 * T, 90.0) + 1e-9
        reserve = 20.0 if route == "complex" else 25.0
        assert T - b0 >= min(reserve, 0.1 * T) - 1e-9      # Tier 1 always keeps something
        p = m.primary_budget(T)
        assert p <= 30.0 + 1e-9 and (T < 600 / 13 or p == pytest.approx(30.0))
        r = m.paid_cascade(T, cx, route, dw_primary=rng.random() < 0.5,
                           dw_streaming_at_budget=rng.random() < 0.5)
        if r["fallback_end"] is not None:
            assert r["fallback_end"] <= r["gate"] + 1e-9
            assert r["fallback_granted"] <= m.fallback_budget(T - r["fallback_start"], route, cx) + 1e-9


@pytest.mark.oracle
def test_agrees_with_the_real_budget_functions(monkeypatch):
    cg = pytest.importorskip("backend.core.ouroboros.governance.candidate_generator")
    for env in ("JARVIS_DW_BATCH_TIMEOUT_S", "JARVIS_DW_AUTARKY_MAX_BUDGET_S",
                "JARVIS_LOCAL_INFERENCE_ABSOLUTE_CEILING_MS", "JARVIS_PRIMARY_HEAVY_TTFT_SCALAR",
                "JARVIS_PRIMARY_HEAVY_TTFT_CAP_S", "JARVIS_FALLBACK_MAX_TIMEOUT_THINKING_S",
                "JARVIS_LANE_ESCALATION_ENABLED"):
        monkeypatch.delenv(env, raising=False)
    assert (cg._TIER0_BUDGET_FRACTION, cg._TIER0_MAX_WAIT_S, cg._TIER1_MIN_RESERVE_S) == (0.65, 90.0, 25.0)
    assert cg._TIER0_COMPLEXITY_MULTIPLIER == m.COMPLEXITY_MULTIPLIER
    assert (cg._PRIMARY_BUDGET_FRACTION, cg._FALLBACK_MIN_RESERVE_S, cg._PRIMARY_MAX_TIMEOUT_S) == (0.65, 30.0, 30.0)
    assert cg._FALLBACK_MIN_GUARANTEED_S == m.FALLBACK_MIN_GUARANTEED_S
    assert cg.CandidateGenerator._FALLBACK_MAX_TIMEOUT_S == m.FALLBACK_MAX_TIMEOUT_S
    assert cg.CandidateGenerator._FALLBACK_MAX_TIMEOUT_COMPLEX_S == m.FALLBACK_MAX_TIMEOUT_COMPLEX_S
    assert cg.CandidateGenerator._BG_READONLY_SYNTHESIS_RESERVE_S == m.BG_READONLY_SYNTHESIS_RESERVE_S
    assert cg.fallback_thinking_cap_s() == m.FALLBACK_THINKING_CAP_S
    CG = cg.CandidateGenerator
    rng = random.Random(4064)
    cxs = list(m.COMPLEXITY_MULTIPLIER) + ["architectural", "", "light"]
    routes = ["standard", "complex", "immediate", "background", "speculative", "informational"]
    for _ in range(1500):
        T = rng.choice([rng.uniform(-5, 60), rng.uniform(0, 2500)])
        cx, route = rng.choice(cxs), rng.choice(routes)
        assert CG._compute_tier0_budget(T, cx, route) == pytest.approx(m.tier0_budget(T, cx, route))
        assert cg.gen_call_likely_thinking(route, cx) == m.likely_thinking(route, cx)
        kw = {"force_batch": rng.random() < 0.2, "fallback_dead": rng.random() < 0.3,
              "local_seat": rng.random() < 0.5}
        heavy = rng.random() < 0.3
        mid = "Qwen/Qwen3.5-397B-A17B-FP8" if heavy else ""
        assert CG._compute_primary_budget(T, model_id=mid, **kw) == pytest.approx(
            m.primary_budget(T, heavy=heavy, **kw))
