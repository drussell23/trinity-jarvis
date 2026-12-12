"""Tests for Exercise 1.4. Run: pytest docs/architecture/paper_assets/exercises/part-i -k ex_1_4"""
from __future__ import annotations

import itertools
import random
import types

import pytest

from _exlib import load

m = load("ex_1_4_sentinel_verdict")

OK = {"validation_passed": True, "zero_regressions": True, "validation_non_vacuous": True,
      "guardian_clean": True, "capability_intact": True}


def v(**kw):
    base = dict(sentinel_raw="true", ceiling_raw=None, floor_reason="", risk_tier="SAFE_AUTO",
                has_gate_evidence=True, review_demands=(), compliance_checks=OK)
    base.update(kw)
    return m.auto_approval(**base)


def test_flags_and_tiers():
    assert [m.sentinel_enabled(x) for x in (None, "", "1", " TRUE ", "yes", "on", "0", "enabled")] == \
        [False, False, True, True, True, True, False, False]
    assert m.normalise_tier("RiskTier.SAFE_AUTO") == "SAFE_AUTO" == m.normalise_tier(" safe_auto ")
    assert m.normalise_tier(None) == "" and m.normalise_tier("a.b.notify_apply") == "NOTIFY_APPLY"
    assert [m.tier_index(t) for t in ("SAFE_AUTO", "notify_apply", "RiskTier.APPROVAL_REQUIRED",
                                      "BLOCKED", "GREEN", None)] == [0, 1, 2, -1, -1, -1]
    assert [m.tier_ceiling(x) for x in (None, "", "safe_auto", " NOTIFY_APPLY", "BLOCKED",
                                        "RiskTier.SAFE_AUTO", "yellow")] == \
        ["APPROVAL_REQUIRED", "APPROVAL_REQUIRED", "SAFE_AUTO", "NOTIFY_APPLY", "APPROVAL_REQUIRED",
         "APPROVAL_REQUIRED", "APPROVAL_REQUIRED"]


def test_compliance_needs_a_perfect_nonempty_score():
    assert m.compliance_ok(OK) and not m.compliance_ok({}) and not m.compliance_ok({**OK, "guardian_clean": False})


@pytest.mark.parametrize("kw, rule", [
    (dict(sentinel_raw=None), "sentinel_off"),
    (dict(sentinel_raw="off", floor_reason="governance"), "sentinel_off"),     # rule 1 before rule 2
    (dict(floor_reason="un-signable floor", risk_tier="BLOCKED"), "floor"),    # floor before red
    (dict(risk_tier="RiskTier.BLOCKED"), "red"),
    (dict(risk_tier=""), "red"),                                              # unreadable tier is red
    (dict(risk_tier=None, compliance_checks={}), "red"),
    (dict(risk_tier="GREEN"), "unknown_tier"),
    (dict(risk_tier="NOTIFY_APPLY", ceiling_raw="safe_auto"), "above_ceiling"),
    (dict(risk_tier="APPROVAL_REQUIRED", ceiling_raw="NOTIFY_APPLY", has_gate_evidence=False), "above_ceiling"),
    (dict(risk_tier="APPROVAL_REQUIRED", has_gate_evidence=False), "no_gate_evidence"),
    (dict(risk_tier="APPROVAL_REQUIRED", review_demands=("", "delete_operation")), "review_demand"),
    (dict(risk_tier="NOTIFY_APPLY", has_gate_evidence=False, review_demands=("x",)), "approved"),  # only orange asks
    (dict(risk_tier="APPROVAL_REQUIRED", review_demands=("",)), "approved"),  # empty demand strings ignored
    (dict(compliance_checks={**OK, "zero_regressions": False}), "compliance"),
    (dict(compliance_checks={}), "compliance"),
    (dict(risk_tier="APPROVAL_REQUIRED", ceiling_raw="BLOCKED"), "approved"),  # BLOCKED ceiling falls back to orange
])
def test_rule_order(kw, rule):
    got = v(**kw)
    assert got.rule == rule and got.approved == (rule == "approved")


def test_tier_is_reported_normalised():
    assert v(risk_tier="RiskTier.notify_apply").tier == "NOTIFY_APPLY"


def _model(sentinel_raw, ceiling_raw, floor_reason, risk_tier, has_gate_evidence, review_demands, compliance_checks):
    """Independent statement of WHEN approval happens (not of which rule fires)."""
    on = (sentinel_raw or "").strip().lower() in ("1", "true", "yes", "on")
    t = str(risk_tier or "").strip().upper().split(".")[-1]
    order = ["SAFE_AUTO", "NOTIFY_APPLY", "APPROVAL_REQUIRED"]
    c = (ceiling_raw or "").strip().upper()
    ceil = order.index(c) if c in order else 2
    if not (on and not floor_reason and t in order and order.index(t) <= ceil):
        return False
    if t == "APPROVAL_REQUIRED" and (not has_gate_evidence or any(review_demands)):
        return False
    return bool(compliance_checks) and all(compliance_checks.values())


def test_randomised_against_a_model_and_monotone_in_the_ceiling():
    rng = random.Random(2026)
    tiers = ["SAFE_AUTO", "notify_apply", "RiskTier.APPROVAL_REQUIRED", "BLOCKED", "", None, "RED"]
    ceilings = [None, "SAFE_AUTO", "NOTIFY_APPLY", "APPROVAL_REQUIRED", "BLOCKED", "junk"]
    for _ in range(3000):
        kw = dict(sentinel_raw=rng.choice([None, "true", "1", "0", "maybe"]),
                  ceiling_raw=rng.choice(ceilings),
                  floor_reason=rng.choice(["", "", "", "governance substrate"]),
                  risk_tier=rng.choice(tiers), has_gate_evidence=rng.random() < 0.7,
                  review_demands=tuple(rng.choice(["", "", "delete_operation"]) for _ in range(rng.randint(0, 2))),
                  compliance_checks=dict(rng.sample(sorted({**OK, "x": rng.random() < 0.8}.items()), rng.randint(0, 6))))
        got = m.auto_approval(**kw)
        assert got.approved == _model(**kw)
        assert got.rule in m.RULES
        # Widening the ceiling can only add approvals (False <= True along the order).
        ladder = [m.auto_approval(**{**kw, "ceiling_raw": c}).approved
                  for c in ("SAFE_AUTO", "NOTIFY_APPLY", "APPROVAL_REQUIRED")]
        assert ladder == sorted(ladder)


_REASON_TO_RULE = [
    ("sentinel mode is off", "sentinel_off"), ("red tier", "red"), ("unknown risk tier", "unknown_tier"),
    ("GATE recorded no evidence", "no_gate_evidence"), ("a check asked for a person", "review_demand"),
    ("compliance not perfect", "compliance"),
]


def _rule_of(real_verdict, floor_reason):
    if real_verdict.approved:
        return "approved"
    if floor_reason and real_verdict.reason == floor_reason:
        return "floor"
    if "exceeds the ceiling" in real_verdict.reason:
        return "above_ceiling"
    for prefix, rule in _REASON_TO_RULE:
        if real_verdict.reason.startswith(prefix):
            return rule
    return "?" + real_verdict.reason


@pytest.mark.oracle
def test_agrees_with_the_real_sentinel(monkeypatch):
    s = pytest.importorskip("backend.core.ouroboros.governance.autonomy.sentinel")
    assert s._TIER_ORDER == m.TIER_ORDER and s._RED == m.RED and s._ASKS_A_PERSON == m.ASKS_A_PERSON
    state = {}
    monkeypatch.setattr(s, "human_floor_reason", lambda ctx, **kw: state["floor"])
    monkeypatch.setattr(s, "spec_compliance_verdict", lambda ctx, **kw: s.ComplianceVerdict(
        ok=bool(state["checks"]) and all(state["checks"].values()), checks=dict(state["checks"])))
    grid = itertools.product(
        [None, "true", "0"], [None, "SAFE_AUTO", "notify_apply", "BLOCKED", "RiskTier.SAFE_AUTO"],
        ["", "governance substrate"], ["SAFE_AUTO", "RiskTier.NOTIFY_APPLY", "APPROVAL_REQUIRED", "BLOCKED", "", "X"],
        [True, False], [(), ("delete_operation",)], [OK, {}, {**OK, "guardian_clean": False}])
    n = 0
    for sraw, craw, floor, tier, ev, demands, checks in grid:
        for name, raw in (("JARVIS_SENTINEL_MODE_ENABLED", sraw), ("JARVIS_SENTINEL_AUTO_APPROVE_MAX_TIER", craw)):
            if raw is None:
                monkeypatch.delenv(name, raising=False)
            else:
                monkeypatch.setenv(name, raw)
        state.update(floor=floor, checks=checks)
        ctx = types.SimpleNamespace(gate_evidence=object() if ev else None, review_demands=demands)
        real = s.auto_approval_verdict(ctx, risk_tier=tier)
        mine = m.auto_approval(sentinel_raw=sraw, ceiling_raw=craw, floor_reason=floor, risk_tier=tier,
                               has_gate_evidence=ev, review_demands=demands, compliance_checks=checks)
        assert (mine.approved, mine.rule) == (real.approved, _rule_of(real, floor)), (sraw, craw, floor, tier, ev, demands)
        assert m.tier_ceiling(craw) == s.tier_ceiling() and m.sentinel_enabled(sraw) == s.sentinel_enabled()
        n += 1
    assert n == 3 * 5 * 2 * 6 * 2 * 2 * 3
