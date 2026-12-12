"""Tests for Exercise 13.3. Run: pytest docs/architecture/paper_assets/exercises/part-xiii -k ex_13_3"""
from __future__ import annotations

import itertools
import random
from types import SimpleNamespace

import pytest

from _exlib import load

m = load("ex_13_3_capability_assurance")
DIFF = m.FULL_AND_DIFF


def gv(**kw):
    base = dict(n_files=1, flag_on=True, telemetry_present=True, capability=DIFF,
                diff_in_play=False, creation=False, sanctioned=True)
    base.update(kw)
    return m.generation_verdict(**base)


@pytest.mark.parametrize("kw, code, ok, severity", [
    (dict(n_files=2), "multi_file", True, m.RECOVERABLE),
    (dict(n_files=0), "multi_file", True, m.RECOVERABLE),
    (dict(flag_on=False), "flag_off", True, m.RECOVERABLE),
    (dict(capability="full_content_only", diff_in_play=True), "caller_resolved", True, m.RECOVERABLE),
    (dict(capability="full_content_only", telemetry_present=False), "admission_missing", False, m.RECOVERABLE),
    (dict(capability="", telemetry_present=False), "admission_missing", False, m.RECOVERABLE),
    (dict(capability="full_content_only"), "not_diff_capable", True, m.RECOVERABLE),
    (dict(creation=True), "creation", True, m.RECOVERABLE),
    (dict(diff_in_play=True), "diff_in_play", True, m.RECOVERABLE),
    (dict(), "execution_drift", False, m.FATAL),
    (dict(creation=None), "execution_drift", False, m.FATAL),          # unknown is not a creation
    (dict(telemetry_present=False), "execution_drift", False, m.FATAL),
])
def test_each_branch(kw, code, ok, severity):
    v = gv(**kw)
    assert (v.code, v.ok, v.severity) == (code, ok, severity)
    assert v.enforceable is True


def test_order_multi_file_beats_flag_off_beats_everything():
    assert gv(n_files=3, flag_on=False, telemetry_present=False, capability="").code == "multi_file"
    assert gv(flag_on=False, capability="", telemetry_present=False).code == "flag_off"


def test_checks_and_where_target_exists_appears():
    v = gv(n_files=2, flag_on=False, telemetry_present=False)
    assert v.checks == {"diff_schema_flag": False, "telemetry_present": False, "single_file_scope": False}
    assert "target_exists" not in gv(capability="full_content_only").checks
    assert gv(creation=None).checks["target_exists"] is False
    assert gv(creation=False).checks["target_exists"] is True
    assert gv(creation=True).checks["target_exists"] is False


def test_only_a_sanctioned_execution_drift_is_fatal():
    fatal = [kw for kw in (
        dict(zip(("n_files", "flag_on", "telemetry_present", "capability", "diff_in_play", "creation", "sanctioned"), t))
        for t in itertools.product((1, 2), (True, False), (True, False), (DIFF, "full_content_only"),
                                   (True, False), (True, False, None), (True, False)))
        if m.generation_verdict(**kw).is_fatal]
    assert fatal and all(kw["sanctioned"] and kw["n_files"] == 1 and kw["flag_on"] and kw["capability"] == DIFF
                         and not kw["diff_in_play"] and kw["creation"] is not True for kw in fatal)
    assert len(fatal) == 4          # telemetry either way, creation False or None
    v = gv(sanctioned=False)
    assert not v.ok and not v.is_fatal and not v.degraded_but_usable and not v.enforceable
    w = gv(capability="full_content_only", telemetry_present=False)
    assert w.degraded_but_usable and not w.is_fatal
    assert not gv(n_files=2).degraded_but_usable


def test_attestation_lifecycle():
    a = m.Attestation()
    a.declare("op1", "diff_schema", "lean builder emitted 2b.1-diff")
    a.declare("op1", "fanout")
    v = a.attest("op1")
    assert not v.ok and v.code == "attestation_drift" and v.pending == ("diff_schema", "fanout")
    assert v.severity == m.RECOVERABLE and not v.enforceable and not v.is_fatal
    a.redeem("op1", "diff_schema")
    a.revoke("op1", "fanout", "multi-file op cannot fan out")
    assert a.attest("op1").ok and a.attest("op1").code == "all_redeemed"
    assert a.state("op1", "diff_schema") == "redeemed" and a.state("op1", "fanout") == "revoked"
    a.declare("op2", "diff_schema")
    v = a.attest("op2", enforced=True)
    assert v.is_fatal and v.severity == m.FATAL


def test_state_transitions_that_do_not_go_back():
    a = m.Attestation()
    a.redeem("op", "x")                      # use before declaration
    assert a.state("op", "x") == "undeclared_use"
    a.declare("op", "x")                     # a late declaration does not reset it
    a.redeem("op", "x")
    assert a.state("op", "x") == "undeclared_use" and a.attest("op").ok
    a.declare("op", "y")
    a.redeem("op", "y")
    a.revoke("op", "y", "r")
    a.redeem("op", "y")
    assert a.state("op", "y") == "revoked"
    a.declare("op", "y")
    assert a.state("op", "y") == "revoked"
    a.declare(" op ", " z ")                 # normalised
    assert a.state("op", "z") == "declared"
    a.declare("", "q"); a.redeem("op", ""); a.revoke(None, "q", "r")
    assert len(a) == 1 and a.unredeemed("") == () and a.attest("never-seen").ok


def test_eviction_forgets_a_pending_capability():
    a = m.Attestation(max_ops=3)
    a.declare("long-op", "diff_schema")
    for i in range(3):
        a.declare(f"op{i}", "diff_schema")
    assert a.ops() == ["op0", "op1", "op2"] and a.state("long-op", "diff_schema") is None
    assert a.attest("long-op", enforced=True).ok             # the hole: it passes


def test_redeem_and_revoke_touch_but_never_trim():
    a = m.Attestation(max_ops=2)
    a.declare("a", "c"); a.declare("b", "c")
    a.redeem("a", "c")                       # a becomes most recent
    assert a.ops() == ["b", "a"]
    a.redeem("x", "c"); a.revoke("y", "c", "r")
    assert len(a) == 4 and a.ops() == ["b", "a", "x", "y"]
    a.declare("z", "c")                      # the next declaration trims back to 2
    assert a.ops() == ["y", "z"]


def test_registry_matches_a_model_on_random_traces():
    rng = random.Random(1303)
    a = m.Attestation(max_ops=5)
    model, order = {}, []
    for _ in range(2000):
        op, cap, act = rng.choice("abcdefgh"), rng.choice("xyz"), rng.choice(["d", "d", "r", "v"])
        caps = model.setdefault(op, {})
        if act == "d":
            caps.setdefault(cap, "declared")
        elif act == "r":
            s = caps.setdefault(cap, "undeclared_use")
            caps[cap] = "redeemed" if s == "declared" else s
        else:
            caps[cap] = "revoked"
        if op in order:
            order.remove(op)
        order.append(op)
        if act == "d":
            while len(order) > 5:
                model.pop(order.pop(0))
        getattr(a, {"d": "declare", "r": "redeem", "v": "revoke"}[act])(op, cap, "r")
        assert a.ops() == order
    for op in "abcdefgh":
        want = tuple(sorted(c for c, s in model.get(op, {}).items() if s == "declared"))
        assert a.unredeemed(op) == want and a.attest(op).ok == (not want)


# ---------------------------------------------------------------------------
# Oracles
# ---------------------------------------------------------------------------

def _code(reason: str) -> str:
    if reason.startswith("CapabilityExecutionDrift"):
        return "execution_drift"
    for needle, code in (("multi-file scope", "multi_file"), ("diff schema deliberately off", "flag_off"),
                         ("capability resolved by the caller", "caller_resolved"),
                         ("routing admission missing", "admission_missing"),
                         ("served model is", "not_diff_capable"), ("creation op", "creation")):
        if needle in reason:
            return code
    return "diff_in_play" if reason == "2b.1-diff in play" else "?" + reason


@pytest.mark.oracle
def test_generation_verdict_agrees_with_the_real_function(monkeypatch, tmp_path):
    CA = pytest.importorskip("backend.core.ouroboros.governance.capability_assurance")
    P = pytest.importorskip("backend.core.ouroboros.governance.providers")
    PI = pytest.importorskip("backend.core.ouroboros.governance.autonomy.parent_inheritance")
    combos = itertools.product((0, 1, 2), (True, False), (True, False), (DIFF, "full_content_only", ""),
                               (True, False), (True, False, None), (True, False))
    for n, flag, tel, cap, diff, creation, sanc in combos:
        monkeypatch.setattr(P, "single_file_diff_schema_enabled", lambda environ=None, _f=flag: _f)
        monkeypatch.setattr(P, "_ctx_schema_capability", lambda ctx, _c=cap: _c)
        monkeypatch.setattr(P, "single_file_diff_requested", lambda ctx, *, force_full_content, _d=diff: _d)
        monkeypatch.setattr(P, "target_is_creation", lambda files, root, _c=creation: _c)
        monkeypatch.setattr(PI, "goal_pointer_for", lambda ctx, _s=sanc: "goal:abc" if _s else "")
        telemetry = SimpleNamespace(routing_intent=SimpleNamespace(served_model="qwen3-coder")) if tel else None
        ctx = SimpleNamespace(op_id="op-x", target_files=tuple(f"backend/f{i}.py" for i in range(n)),
                              telemetry=telemetry, repo_root=str(tmp_path))
        real = CA.assert_generation_capability(ctx, force_full_content=False)
        mine = m.generation_verdict(n_files=n, flag_on=flag, telemetry_present=tel, capability=cap,
                                    diff_in_play=diff, creation=creation, sanctioned=sanc)
        where = (n, flag, tel, cap, diff, creation, sanc)
        assert (mine.ok, mine.code, mine.checks, mine.enforceable, mine.severity) == \
               (real.ok, _code(real.reason), real.checks, real.enforceable, real.severity), where
        assert (mine.is_fatal, mine.degraded_but_usable) == (real.is_fatal, real.degraded_but_usable), where


@pytest.mark.oracle
def test_attestation_agrees_with_the_real_registry(monkeypatch):
    CA = pytest.importorskip("backend.core.ouroboros.governance.capability_assurance")
    monkeypatch.setenv("JARVIS_CAPABILITY_DEGRADED_REGISTRY_MAX", "4")
    CA.clear_attestations_for_tests()
    try:
        rng = random.Random(99)
        mine = m.Attestation(max_ops=4)
        ops = ["a", "b", "c", "d", "e", "f", " a", ""]
        for _ in range(1500):
            op, cap = rng.choice(ops), rng.choice(["diff_schema", "fanout", " promotion", ""])
            act = rng.choice(["declare", "declare", "redeem", "revoke"])
            if act == "revoke":
                CA.revoke_capability(op, cap, "because")
                mine.revoke(op, cap, "because")
            else:
                getattr(CA, f"{act}_capability")(op, cap, "d")
                getattr(mine, act)(op, cap, "d")
            assert list(CA._attested.keys()) == mine.ops()
            for o in mine.ops():
                assert {c: e["state"] for c, e in CA.attestation_snapshot(o).items()} == \
                       {c: mine.state(o, c) for c in CA.attestation_snapshot(o)}
                assert CA.unredeemed_capabilities(o) == mine.unredeemed(o)
            for enforced in (True, False):
                r, w = CA.attest_execution(op, enforced=enforced), mine.attest(op, enforced=enforced)
                assert (r.ok, r.enforceable, r.severity) == (w.ok, w.enforceable, w.severity)
    finally:
        CA.clear_attestations_for_tests()
