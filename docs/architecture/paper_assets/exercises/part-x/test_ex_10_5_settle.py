"""Tests for Exercise 10.5. Run: pytest docs/architecture/paper_assets/exercises/part-x -k ex_10_5"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_10_5_settle")
T = m.Tier


def test_as_tier():
    assert m.as_tier(T.BLOCKED) is T.BLOCKED
    assert m.as_tier(" approval_required ") is T.APPROVAL_REQUIRED
    assert m.as_tier("Notify_Apply") is T.NOTIFY_APPLY
    for bad in (None, "", "critical_elevation", "notify_apply_hardened_x", 3):
        assert m.as_tier(bad) is None


def test_floor_raises_and_records_a_demand():
    s = m.Settler()
    got = s.settle(T.SAFE_AUTO, "approval_required", "semantic_guardian: function_body_collapsed", at_least=True)
    assert got is T.APPROVAL_REQUIRED
    assert s.steps == [("SAFE_AUTO", "APPROVAL_REQUIRED", "semantic_guardian: function_body_collapsed")]
    assert s.demands == ["semantic_guardian: function_body_collapsed"]


def test_orange_floor_on_an_orange_op_still_asked_for_a_person():
    s = m.Settler()
    assert s.settle(T.APPROVAL_REQUIRED, T.APPROVAL_REQUIRED, "operator_risk_floor: APPROVAL_REQUIRED",
                    at_least=True) is T.APPROVAL_REQUIRED
    assert s.steps == [] and s.demands == ["operator_risk_floor: APPROVAL_REQUIRED"]
    # A floor below the op's tier never lowers it; an orange floor under a red op still asked.
    assert s.settle(T.BLOCKED, "approval_required", "similarity_escalation: x", at_least=True) is T.BLOCKED
    assert s.demands[-1] == "similarity_escalation: x" and s.steps == []


def test_soft_floor_raises_without_a_demand():
    s = m.Settler()
    assert s.settle(T.SAFE_AUTO, "notify_apply", "min_risk_tier: JARVIS_PARANOIA_MODE=1", at_least=True) is T.NOTIFY_APPLY
    assert s.steps == [("SAFE_AUTO", "NOTIFY_APPLY", "min_risk_tier: JARVIS_PARANOIA_MODE=1")] and s.demands == []


def test_unspellable_floor_is_dropped_silently():
    s = m.Settler()
    assert s.settle(T.SAFE_AUTO, "critical_elevation", "min_risk_tier: x", at_least=True) is T.SAFE_AUTO
    assert s.steps == [] and s.demands == []


def test_without_at_least_a_step_can_lower_and_names_are_ignored():
    s = m.Settler()
    assert s.settle(T.APPROVAL_REQUIRED, T.NOTIFY_APPLY, "review_verdict") is T.NOTIFY_APPLY
    assert s.steps == [("APPROVAL_REQUIRED", "NOTIFY_APPLY", "review_verdict")] and s.demands == []
    assert s.settle(T.SAFE_AUTO, "blocked", "not a tier object") is T.SAFE_AUTO
    assert s.settle(T.SAFE_AUTO, None, "helper returned None") is T.SAFE_AUTO
    assert len(s.steps) == 1


def test_explicit_asks_human_and_empty_why():
    s = m.Settler()
    # attribution_scope: the helper says whether it asked, whatever the tier did.
    assert s.settle(T.APPROVAL_REQUIRED, T.APPROVAL_REQUIRED, "attribution_scope", asks_human=True) is T.APPROVAL_REQUIRED
    assert s.demands == ["attribution_scope"]
    assert s.settle(T.SAFE_AUTO, T.BLOCKED, "attribution_scope", asks_human=False) is T.BLOCKED
    assert s.demands == ["attribution_scope"]                       # no duplicate, and False means no
    s2 = m.Settler()
    assert s2.settle(T.SAFE_AUTO, T.BLOCKED, "") is T.BLOCKED
    assert s2.steps == [("SAFE_AUTO", "BLOCKED", "")] and s2.demands == []
    assert s2.settle(T.SAFE_AUTO, T.APPROVAL_REQUIRED, None) is T.APPROVAL_REQUIRED and s2.demands == []


def _random_steps(rng, n):
    names = [t.name for t in T]
    out = []
    for _ in range(n):
        at_least = rng.random() < 0.6
        if at_least:
            after = rng.choice(list(T) + [n.lower() for n in names] + ["critical_elevation", None])
        else:
            after = rng.choice(list(T) + ["notify_apply", None])
        why = rng.choice(["", "a", "b", "c", "semantic_guardian: x"])
        asks = rng.choice([None, None, True, False])
        out.append((after, why, asks, at_least))
    return out


def test_at_least_steps_never_lower_and_final_tier_is_the_max_spellable_floor():
    rng = random.Random(1005)
    for _ in range(400):
        start = rng.choice(list(T))
        floors = [rng.choice(list(T) + ["blocked", "critical_elevation", None]) for _ in range(rng.randint(0, 6))]
        s = m.Settler()
        tier = start
        for i, fl in enumerate(floors):
            nxt = s.settle(tier, fl, f"f{i}", at_least=True)
            assert nxt.value >= tier.value
            tier = nxt
        spelled = [m.as_tier(f) for f in floors]
        want = max([start] + [t for t in spelled if t is not None], key=lambda t: t.value)
        assert tier is want
        assert [d for d in s.demands] == [f"f{i}" for i, t in enumerate(spelled)
                                          if t is not None and t.value >= T.APPROVAL_REQUIRED.value]


# ---- oracle: the real GATERunner._settle on the same sequences ---------------------------------

@pytest.mark.oracle
def test_oracle_matches_gate_runner():
    gr = pytest.importorskip("backend.core.ouroboros.governance.phase_runners.gate_runner")
    re_ = pytest.importorskip("backend.core.ouroboros.governance.risk_engine")
    assert [t.name for t in m.Tier] == [t.name for t in re_.RiskTier]
    assert [t.value for t in m.Tier] == [t.value for t in re_.RiskTier]
    to_real = lambda x: re_.RiskTier[x.name] if isinstance(x, m.Tier) else x
    rng = random.Random(234)
    for _ in range(300):
        start = rng.choice(list(T))
        runner = gr.GATERunner(None, None, None, re_.RiskTier[start.name])
        mine = m.Settler()
        a, b = start, re_.RiskTier[start.name]
        for after, why, asks, at_least in _random_steps(rng, rng.randint(1, 8)):
            a = mine.settle(a, after, why, asks_human=asks, at_least=at_least)
            b = runner._settle(b, to_real(after), why, asks_human=asks, at_least=at_least)
            assert a.name == b.name
        assert mine.steps == runner._tier_steps and mine.demands == runner._review_demands
    for v in (None, "approval_required", "critical_elevation", " blocked", 3):
        got, want = m.as_tier(v), gr._as_tier(v)
        assert (got.name if got else None) == (want.name if want else None)
