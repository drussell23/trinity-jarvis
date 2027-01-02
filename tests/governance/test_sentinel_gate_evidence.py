"""The Sentinel judges an op on what GATE actually saw.

Pins the 2026-11-03 fix. In Sentinel mode (which a bare ``ov`` arms) the
Sentinel's default ceiling is APPROVAL_REQUIRED, the same tier every
"a person must look at this" check escalates to, and it was shown neither
the SemanticGuardian's findings nor whether a check had asked for a person.
So a hard guardian finding, a deletion or the operator's own floor reached
the gate as plain orange, and the Sentinel logged "AUTO-APPROVED ...
compliance 100%" for a guardian check that had never been run for it.

* every check that asks for a person is recorded on the op
  (``review_demands``), including one that fires while the op is already
  orange, and an orange op carrying any is never machine-approved;
* GATE stamps what it checked (``gate_evidence``); no evidence is unknown,
  never clean, and "guardian clean" is the guardian's own verdict;
* the live-human floor covers every path the op touches, not only its
  current targets;
* neither a standing approval nor the unattended opt-in answers for an op
  behind the floor, and a standing approval answers only its own kind.
"""
from __future__ import annotations

import asyncio
import dataclasses
from pathlib import Path

import pytest

from backend.core.ouroboros.battle_test import operator_prompt_bridge as opb
from backend.core.ouroboros.governance import standing_approvals as sa
from backend.core.ouroboros.governance.autonomy import sentinel
from backend.core.ouroboros.governance.autonomy.sentinel import (
    auto_approval_verdict,
    human_floor_reason,
    spec_compliance_verdict,
    standing_kind,
)
from backend.core.ouroboros.governance.op_context import (
    GateEvidence,
    OperationContext,
    merge_review_demands,
)
from backend.core.ouroboros.governance.phase_runners.gate_runner import GATERunner
from backend.core.ouroboros.governance.risk_engine import (
    ChangeType,
    OperationProfile,
    RiskEngine,
    RiskTier,
)
from tests.governance.phase_runner.test_gate_runner_parity import (
    _gate_ctx,
    _orch,
)
from tests.support.security_review import review_passes  # noqa: E402,F401 -- autouse: GATE's review answers "pass"

PROD = "backend/api/clean_vision_response.py"
CAGE = "backend/core/ouroboros/governance/risk_engine.py"
ORANGE = "APPROVAL_REQUIRED"


def _Validation():
    from backend.core.ouroboros.governance.op_context import ValidationResult
    return ValidationResult(passed=True, best_candidate=None, validation_duration_s=0.0,
                            error=None, test_total=12)


@pytest.fixture
def armed(monkeypatch):
    monkeypatch.setenv("JARVIS_SENTINEL_MODE_ENABLED", "true")
    monkeypatch.delenv("JARVIS_SENTINEL_AUTO_APPROVE_MAX_TIER", raising=False)
    monkeypatch.setenv("JARVIS_SINGLE_FILE_DIFF_SCHEMA_ENABLED", "false")


def _ctx(files=(PROD,), *, demands=(), status="ran", floor="", inspected=()):
    ctx = OperationContext.create(target_files=tuple(files), description="d")
    if status is None:
        return dataclasses.replace(ctx, review_demands=tuple(demands))
    return ctx.with_gate_evidence(
        GateEvidence(guardian_status=status, guardian_floor=floor,
                     inspected_paths=tuple(inspected)),
        demands=demands,
    )


def _verdict(ctx, tier=ORANGE):
    return auto_approval_verdict(ctx, risk_tier=tier, validation=_Validation())


# ---------------------------------------------------------------------------
# Size is not a mandate
# ---------------------------------------------------------------------------

def test_an_orange_op_no_check_asked_about_is_still_approved(armed):
    """The operator's ceiling still works for a change that is merely large."""
    v = _verdict(_ctx())
    assert v.approved is True, v.render()


@pytest.mark.parametrize("demand", [
    "delete_operation",
    "semantic_guardian: function_body_collapsed",
    "min_risk_tier: JARVIS_MIN_RISK_TIER=approval_required",
])
def test_an_orange_op_a_check_put_to_a_person_is_never_approved(armed, demand):
    v = _verdict(_ctx(demands=(demand,)))
    assert v.approved is False
    assert demand in v.reason


def test_orange_without_gate_evidence_is_refused(armed):
    """A demand never recorded cannot be told from one never made."""
    v = _verdict(_ctx(status=None))
    assert v.approved is False
    assert "no evidence" in v.reason


def test_a_demand_binds_only_while_the_op_is_orange(armed):
    """An opted-in authority (trust calibration, a clean REVIEW) that lowered
    the tier already answered for it; a yellow op auto-applies anyway when
    nobody is attached, and the Sentinel must not be stricter than that."""
    assert _verdict(_ctx(demands=("delete_operation",)), "NOTIFY_APPLY").approved is True


def test_the_risk_engine_says_which_orange_rules_are_mandates():
    engine = RiskEngine()

    def profile(**kw):
        base = dict(files_affected=[Path(PROD)], change_type=ChangeType.MODIFY,
                    blast_radius=1, crosses_repo_boundary=False,
                    touches_security_surface=False, touches_supervisor=False,
                    test_scope_confidence=0.9)
        base.update(kw)
        return OperationProfile(**base)

    deleted = engine.classify(profile(change_type=ChangeType.DELETE))
    assert deleted.tier is RiskTier.APPROVAL_REQUIRED
    assert deleted.review_demands == ("delete_operation",)
    large = engine.classify(profile(blast_radius=10_000))
    assert large.tier is RiskTier.APPROVAL_REQUIRED
    assert large.review_demands == ()


def test_review_demands_only_accumulate():
    assert merge_review_demands(("a",), ("b", "a", "")) == ("a", "b")
    ctx = _ctx(demands=("a",)).with_gate_evidence(GateEvidence("ran"), demands=("b",))
    assert ctx.review_demands == ("a", "b")


# ---------------------------------------------------------------------------
# "compliance 100%" means the guardian was actually consulted
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("status", ["crashed", "disabled", "no_candidate", ""])
def test_a_guardian_that_did_not_run_is_not_clean(armed, status):
    v = spec_compliance_verdict(_ctx(status=status), validation=_Validation())
    assert v.checks["guardian_clean"] is False


def test_no_evidence_is_not_clean(armed):
    v = spec_compliance_verdict(_ctx(status=None), validation=_Validation())
    assert v.checks["guardian_clean"] is False


def test_clean_is_the_guardians_own_verdict(armed):
    """Soft findings are the guardian's "apply with notice"; hard ones are its
    "a person must look". The Sentinel adds no third opinion."""
    soft = spec_compliance_verdict(_ctx(floor="notify_apply"), validation=_Validation())
    hard = spec_compliance_verdict(_ctx(floor="approval_required"), validation=_Validation())
    assert soft.checks["guardian_clean"] is True
    assert hard.checks["guardian_clean"] is False


def test_a_hard_finding_refuses_even_green(armed):
    v = _verdict(_ctx(floor="approval_required"), "SAFE_AUTO")
    assert v.approved is False
    assert "guardian_clean" in v.reason


# ---------------------------------------------------------------------------
# The floor covers every path the op touches
# ---------------------------------------------------------------------------

def test_a_cage_file_only_the_guardian_saw_is_the_floor(armed):
    """Venom can write files the op never declared."""
    v = _verdict(_ctx(inspected=(CAGE,)), "SAFE_AUTO")
    assert v.approved is False
    assert "floor" in v.reason


def test_a_cage_target_overwritten_at_generate_is_still_the_floor(armed):
    ctx = dataclasses.replace(_ctx(files=(CAGE,)), target_files=(PROD,))
    assert ctx.declared_targets == (CAGE,)
    assert _verdict(ctx, "SAFE_AUTO").approved is False


def test_order2_comes_from_the_manifest_not_the_caller(armed, monkeypatch):
    from backend.core.ouroboros.governance.meta import order2_classifier
    monkeypatch.setattr(order2_classifier, "classify_order2_match", lambda *a, **k: True)
    assert "floor" in _verdict(_ctx(), "SAFE_AUTO").reason


def test_an_unaskable_order2_classifier_is_the_floor(monkeypatch):
    from backend.core.ouroboros.governance.meta import order2_classifier

    def _boom(*a, **k):
        raise RuntimeError("manifest unreadable")
    monkeypatch.setattr(order2_classifier, "classify_order2_match", _boom)
    assert human_floor_reason(_ctx())


def test_an_ordinary_op_has_no_floor():
    assert human_floor_reason(_ctx()) == ""


# ---------------------------------------------------------------------------
# What may stand in for a person
# ---------------------------------------------------------------------------

def test_a_standing_kind_covers_only_its_own_kind():
    assert standing_kind(_ctx(), "blast_radius_exceeded") == "blast_radius_exceeded"
    assert standing_kind(_ctx(demands=("delete_operation",)), "delete_operation") == "delete_operation"
    assert standing_kind(
        _ctx(demands=("semantic_guardian: function_body_collapsed",)),
        "blast_radius_exceeded",
    ) == ""


def test_no_standing_kind_behind_the_floor():
    assert standing_kind(_ctx(files=(CAGE,)), "architecture_self_modification") == ""


@pytest.fixture
def _gate_env(monkeypatch):
    opb.reset_bridge_for_tests()
    sa.reset_for_tests()
    for name in (sa.ENABLED_ENV, sa.DENY_ENV, sa.TTL_ENV, sa.MAX_USES_ENV,
                 "JARVIS_APPROVAL_AUTO_APPROVE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sentinel, "sentinel_enabled", lambda: False)
    yield
    opb.reset_bridge_for_tests()
    sa.reset_for_tests()


def _flow(monkeypatch, *, cockpits, opted_in=False):
    import backend.core.ouroboros.battle_test.serpent_flow as sfm
    monkeypatch.setattr(sfm, "_headless_auto_approve_reason",
                        lambda: "env:JARVIS_APPROVAL_AUTO_APPROVE" if opted_in else "no-tty:stdin")
    monkeypatch.setattr(sfm, "_has_local_terminal", lambda: False)
    monkeypatch.setattr(opb, "remote_answerers", lambda: cockpits)
    flow = sfm.SerpentFlow(session_id="t", branch_name="b")
    flow._said = []
    flow.markup_mirror = flow._said.append
    return flow


def _ask(flow, op, ctx, reason):
    return flow.request_execution_permission(
        op_id=op, description="d", target_files=list(ctx.target_files),
        risk_reason=reason, ctx=ctx, risk_tier=ORANGE)


async def test_the_opt_in_does_not_answer_for_the_floor(monkeypatch, _gate_env):
    flow = _flow(monkeypatch, cockpits=0, opted_in=True)
    assert await _ask(flow, "op-cage", _ctx(files=(CAGE,)),
                      "architecture_self_modification") is False
    # ...while an ordinary op still proceeds on the same opt-in.
    assert await _ask(flow, "op-prod", _ctx(), "blast_radius_exceeded") is True


async def test_a_grant_does_not_answer_a_check_of_another_kind(monkeypatch, _gate_env):
    sa.get_standing_approvals().grant(ORANGE, "blast_radius_exceeded", op_id="op-0")
    flow = _flow(monkeypatch, cockpits=1)
    bridge = opb.get_operator_prompt_bridge()
    # Same kind, nothing else asked: the grant answers without a question.
    assert await asyncio.wait_for(
        _ask(flow, "op-1", _ctx(), "blast_radius_exceeded"), 5) is True
    # Same settled reason, but a guardian finding also put it to a person.
    asked = asyncio.ensure_future(_ask(
        flow, "op-2", _ctx(demands=("semantic_guardian: function_body_collapsed",)),
        "blast_radius_exceeded"))
    for _ in range(250):
        if bridge.pending_ids():
            break
        await asyncio.sleep(0.02)
    assert bridge.pending_ids(), "the op should have been put to the operator"
    bridge.resolve("n", prompt_id="iron-gate:op-2")
    assert await asyncio.wait_for(asked, 5) is False


# ---------------------------------------------------------------------------
# GATE records what it saw
# ---------------------------------------------------------------------------

@pytest.fixture
def _gate_clean_env(monkeypatch):
    for var in ("JARVIS_RISK_CEILING", "JARVIS_MIN_RISK_TIER", "JARVIS_PARANOIA_MODE",
                "JARVIS_AUTO_APPLY_QUIET_HOURS", "JARVIS_SEMANTIC_GUARD_ENABLED",
                "JARVIS_MUTATION_GATE_ENABLED", "JARVIS_DIFF_PREVIEW_ALL"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("JARVIS_NOTIFY_APPLY_DELAY_S", "0")
    monkeypatch.setenv("JARVIS_SAFE_AUTO_PREVIEW_DELAY_S", "0")


def _collapsing_candidate(tmp_path):
    (tmp_path / "a.py").write_text(
        "def f(a):\n    x = a * 2\n    y = x + 1\n    return y\n")
    return {"candidate_id": "c0", "file_path": "a.py",
            "full_content": "def f(a):\n    pass\n"}


async def test_gate_stamps_a_hard_finding_and_the_demand(tmp_path, _gate_clean_env):
    ctx = _gate_ctx(tmp_path)
    result = await GATERunner(_orch(tmp_path), None, _collapsing_candidate(tmp_path),
                              RiskTier.SAFE_AUTO).run(ctx)
    out = result.next_ctx
    assert result.artifacts["risk_tier"] is RiskTier.APPROVAL_REQUIRED
    assert out.gate_evidence is not None
    assert out.gate_evidence.guardian_status == "ran"
    assert out.gate_evidence.guardian_floor == "approval_required"
    assert "a.py" in out.gate_evidence.inspected_paths
    assert any(d.startswith("semantic_guardian:") for d in out.review_demands)


async def test_gate_records_a_demand_that_did_not_move_the_tier(
    tmp_path, _gate_clean_env, monkeypatch,
):
    """Already orange for size; the operator's floor asks for a person too."""
    monkeypatch.setenv("JARVIS_MIN_RISK_TIER", "approval_required")
    result = await GATERunner(
        _orch(tmp_path), None,
        {"candidate_id": "c0", "file_path": "a.py", "full_content": "x = 1\n"},
        RiskTier.APPROVAL_REQUIRED,
    ).run(_gate_ctx(tmp_path))
    assert result.artifacts["risk_tier"] is RiskTier.APPROVAL_REQUIRED
    assert any(d.startswith("min_risk_tier") for d in result.next_ctx.review_demands)


async def test_a_clean_gate_records_evidence_and_no_demand(tmp_path, _gate_clean_env):
    result = await GATERunner(
        _orch(tmp_path), None,
        {"candidate_id": "c0", "file_path": "a.py", "full_content": "x = 1\n"},
        RiskTier.SAFE_AUTO,
    ).run(_gate_ctx(tmp_path))
    out = result.next_ctx
    assert out.gate_evidence is not None and out.gate_evidence.guardian_status == "ran"
    assert out.review_demands == ()


def test_a_floor_never_weakens_a_stricter_tier():
    """The similarity gate used to set APPROVAL_REQUIRED on any tier that
    was not already orange -- which lowered BLOCKED."""
    runner = GATERunner(None, None, None, RiskTier.SAFE_AUTO)
    assert runner._settle(RiskTier.BLOCKED, RiskTier.APPROVAL_REQUIRED, "x", at_least=True) is RiskTier.BLOCKED


def test_a_notice_level_check_is_not_a_demand():
    runner = GATERunner(None, None, None, RiskTier.SAFE_AUTO)
    assert runner._settle(RiskTier.APPROVAL_REQUIRED, RiskTier.NOTIFY_APPLY,
                          "test_only_notify_floor", at_least=True) is RiskTier.APPROVAL_REQUIRED
    assert runner._review_demands == []


def test_lowering_the_tier_is_not_a_demand():
    runner = GATERunner(None, None, None, RiskTier.SAFE_AUTO)
    runner._settle(RiskTier.APPROVAL_REQUIRED, RiskTier.NOTIFY_APPLY, "trust_calibration")
    assert runner._review_demands == []
