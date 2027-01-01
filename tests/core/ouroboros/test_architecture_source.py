"""Tests for 'architecture' source support across intake and risk.

Covers:
- test_architecture_is_valid_source: "architecture" accepted by IntentEnvelope
- test_architecture_priority: _PRIORITY_MAP["architecture"] == 3
- Additional architecture risk-engine rules (A1/A2/A3)
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.core.ouroboros.governance.intake.intent_envelope import (
    _VALID_SOURCES,
    make_envelope,
)
from backend.core.ouroboros.governance.intake.unified_intake_router import (
    _PRIORITY_MAP,
)
from backend.core.ouroboros.governance.risk_engine import (
    ChangeType,
    OperationProfile,
    RiskEngine,
    RiskTier,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _arch_profile(**overrides) -> OperationProfile:
    """Minimal architecture profile that should be SAFE_AUTO under all rules."""
    kwargs = dict(
        files_affected=[Path("backend/core/some_module.py")],
        change_type=ChangeType.MODIFY,
        blast_radius=1,
        crosses_repo_boundary=False,
        touches_security_surface=False,
        touches_supervisor=False,
        test_scope_confidence=0.9,
        source="architecture",
    )
    kwargs.update(overrides)
    return OperationProfile(**kwargs)


@pytest.fixture
def engine() -> RiskEngine:
    return RiskEngine()


# ---------------------------------------------------------------------------
# Source validity
# ---------------------------------------------------------------------------


def test_architecture_is_valid_source() -> None:
    """'architecture' must be in the canonical _VALID_SOURCES frozenset."""
    assert "architecture" in _VALID_SOURCES


def test_architecture_envelope_accepted() -> None:
    """make_envelope() must not raise when source='architecture'."""
    env = make_envelope(
        source="architecture",
        description="Refactor module layout",
        target_files=("backend/core/some_module.py",),
        repo="jarvis",
        confidence=0.8,
        urgency="normal",
        evidence={},
        requires_human_ack=False,
    )
    assert env.source == "architecture"


# ---------------------------------------------------------------------------
# Priority
# ---------------------------------------------------------------------------


def test_architecture_priority() -> None:
    """'architecture' must have priority 3 in _PRIORITY_MAP (same as ai_miner,
    higher than exploration at 4)."""
    assert _PRIORITY_MAP["architecture"] == 3


def test_architecture_priority_higher_than_exploration() -> None:
    assert _PRIORITY_MAP["architecture"] < _PRIORITY_MAP["exploration"]


def test_the_operators_signed_roadmap_goes_before_architecture() -> None:
    assert _PRIORITY_MAP["roadmap"] < _PRIORITY_MAP["architecture"]


# ---------------------------------------------------------------------------
# Architecture risk-engine rules
# ---------------------------------------------------------------------------


@pytest.fixture
def kernel_closed(monkeypatch):
    """The policy opens none of the files JARVIS starts with (self_landing.startup_open)."""
    from backend.core.ouroboros.governance import self_landing
    monkeypatch.setattr(self_landing, "startup_open", lambda _paths: False)


class TestArchitectureRiskRules:
    # A1a: BLOCK kernel
    @pytest.mark.usefixtures("kernel_closed")
    def test_a1_kernel_sentinel_is_blocked(self, engine: RiskEngine) -> None:
        profile = _arch_profile(files_affected=[Path("unified_supervisor.py")])
        result = engine.classify(profile)
        assert result.tier is RiskTier.BLOCKED
        assert result.reason_code == "architecture_touches_kernel"

    def test_a1_kernel_nested_path_blocked(self, engine: RiskEngine) -> None:
        profile = _arch_profile(files_affected=[Path("backend/unified_supervisor_boot.py")])
        result = engine.classify(profile)
        assert result.tier is RiskTier.BLOCKED
        assert result.reason_code == "architecture_touches_kernel"

    # A1b: BLOCK security
    def test_a1_security_sentinel_is_blocked(self, engine: RiskEngine) -> None:
        profile = _arch_profile(files_affected=[Path("backend/core/auth/verifier.py")])
        result = engine.classify(profile)
        assert result.tier is RiskTier.BLOCKED
        assert result.reason_code == "architecture_touches_security"

    def test_a1_env_file_blocked(self, engine: RiskEngine) -> None:
        profile = _arch_profile(files_affected=[Path(".env")])
        result = engine.classify(profile)
        assert result.tier is RiskTier.BLOCKED
        assert result.reason_code == "architecture_touches_security"

    # A2: APPROVAL_REQUIRED for self-modification
    def test_a2_self_mod_requires_approval(self, engine: RiskEngine) -> None:
        profile = _arch_profile(
            files_affected=[Path("backend/core/ouroboros/governance/orchestrator.py")]
        )
        result = engine.classify(profile)
        assert result.tier is RiskTier.APPROVAL_REQUIRED
        assert result.reason_code == "architecture_self_modification"

    def test_a2_daemon_path_requires_approval(self, engine: RiskEngine) -> None:
        profile = _arch_profile(
            files_affected=[Path("backend/core/ouroboros/daemon/controller.py")]
        )
        result = engine.classify(profile)
        assert result.tier is RiskTier.APPROVAL_REQUIRED
        assert result.reason_code == "architecture_self_modification"

    # A3: APPROVAL_REQUIRED for cross-repo
    def test_a3_cross_repo_requires_approval(self, engine: RiskEngine) -> None:
        profile = _arch_profile(crosses_repo_boundary=True)
        result = engine.classify(profile)
        assert result.tier is RiskTier.APPROVAL_REQUIRED
        assert result.reason_code == "architecture_cross_repo"

    # Safe path — falls through to standard rules
    def test_architecture_safe_profile_is_safe_auto(self, engine: RiskEngine) -> None:
        result = engine.classify(_arch_profile())
        assert result.tier is RiskTier.SAFE_AUTO
        assert result.reason_code == "all_checks_passed"

    # Rule ordering: kernel before security
    def test_a1_kernel_beats_security(self, engine: RiskEngine) -> None:
        profile = _arch_profile(
            files_affected=[Path("unified_supervisor_auth_token.py")]
        )
        result = engine.classify(profile)
        assert result.reason_code == "architecture_touches_kernel"

    # Architecture rules don't leak into other sources
    def test_non_architecture_source_unaffected(self, engine: RiskEngine) -> None:
        profile = OperationProfile(
            files_affected=[Path("backend/core/some_module.py")],
            change_type=ChangeType.MODIFY,
            blast_radius=1,
            crosses_repo_boundary=False,
            touches_security_surface=False,
            touches_supervisor=False,
            test_scope_confidence=0.9,
            source="backlog",
        )
        result = engine.classify(profile)
        assert result.tier is RiskTier.SAFE_AUTO
