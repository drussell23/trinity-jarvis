# [Ouroboros] Modified by Ouroboros (op=op-01a127ad-) at 2026-10-10 21:18 UTC
# Reason: `backend/voice_unlock/core/bayesian_fusion.py` has no corresponding test module. CREATE `tests/test_bayesian_fusion.py` 

from __future__ import annotations
import dataclasses
import math
from typing import List, Dict, Any, Optional
import pytest
from unittest.mock import patch, MagicMock

# Import the module under test
from backend.voice_unlock.core.bayesian_fusion import (
    BayesianFusionConfig,
    DecisionType,
    EvidenceScore,
    ExcludedEvidence,
    FusionResult,
    BayesianConfidenceFusion,
    get_bayesian_fusion,
)

class TestBayesianFusionConfig:
    def test_config_defaults(self):
        # Test that default values are set correctly
        assert BayesianFusionConfig.PRIOR_AUTHENTIC == 0.85
        assert BayesianFusionConfig.PRIOR_SPOOF == 0.15
        assert BayesianFusionConfig.ML_WEIGHT == 0.40
        assert BayesianFusionConfig.PHYSICS_WEIGHT == 0.30
        assert BayesianFusionConfig.BEHAVIORAL_WEIGHT == 0.20
        assert BayesianFusionConfig.CONTEXT_WEIGHT == 0.10
        assert BayesianFusionConfig.AUTHENTICATE_THRESHOLD == 0.85
        assert BayesianFusionConfig.REJECT_THRESHOLD == 0.70
        assert BayesianFusionConfig.CHALLENGE_RANGE == (0.70, 0.85)
        assert BayesianFusionConfig.LEARNING_ENABLED is True
        assert BayesianFusionConfig.MIN_VALID_CONFIDENCE == 0.10
        assert BayesianFusionConfig.ADAPTIVE_EXCLUSION_ENABLED is True
        assert BayesianFusionConfig.ML_UNAVAILABLE_THRESHOLD_REDUCTION == 0.10
        assert BayesianFusionConfig.PHYSICS_ONLY_THRESHOLD == 0.88
        assert BayesianFusionConfig.MIN_SOURCES_FOR_AUTH == 1
        assert BayesianFusionConfig.WEIGHT_REDISTRIBUTION == "proportional"


class TestDecisionType:
    def test_all_decision_types_exist(self):
        decision_types = {d.value for d in DecisionType}
        assert decision_types == {
            "authenticate",
            "reject",
            "challenge",
            "escalate",
        }

    def test_is_str_enum(self):
        assert isinstance(DecisionType.AUTHENTICATE, str)


class TestEvidenceScore:
    def test_creation(self):
        score = EvidenceScore(
            source="ml",
            confidence=0.95,
            weight=0.40,
            reliability=0.9,
            details={"model": "voiceprint_v2"},
        )
        assert score.source == "ml"
        assert score.confidence == 0.95
        assert score.weight == 0.40
        assert score.reliability == 0.9
        assert score.details == {"model": "voiceprint_v2"}



class TestExcludedEvidence:
    def test_creation(self):
        excluded = ExcludedEvidence(
            source="ml",
            original_confidence=0.05,
            original_weight=0.40,
            reason="confidence below minimum threshold",
        )
        assert excluded.source == "ml"
        assert excluded.original_confidence == 0.05
        assert excluded.original_weight == 0.40
        assert excluded.reason == "confidence below minimum threshold"



class TestFusionResult:
    def test_creation(self):
        result = FusionResult(
            posterior_authentic=0.92,
            posterior_spoof=0.08,
            decision=DecisionType.AUTHENTICATE,
            confidence=0.92,
            evidence_scores=[],
            excluded_evidence=[],
            reasoning=["Test reason"],
        )
        assert result.posterior_authentic == 0.92
        assert result.decision == DecisionType.AUTHENTICATE
        assert result.confidence == 0.92
        assert result.reasoning == ["Test reason"]



class TestBayesianConfidenceFusion:
    def test_get_bayesian_fusion_singleton(self):
        fusion1 = get_bayesian_fusion()
        fusion2 = get_bayesian_fusion()
        assert fusion1 is fusion2

    def test_initialization(self):
        fusion = BayesianConfidenceFusion()
        assert fusion._prior_authentic == 0.85
        assert fusion._prior_spoof == 0.15
        assert fusion.ml_weight == 0.40
        assert fusion.physics_weight == 0.30
        assert fusion.behavioral_weight == 0.20
        assert fusion.context_weight == 0.10

    def test_fuse_all_valid_sources(self):
        fusion = BayesianConfidenceFusion()
        result = fusion.fuse(
            ml_confidence=0.95,
            physics_confidence=0.90,
            behavioral_confidence=0.85,
            context_confidence=0.80,
        )
        assert isinstance(result, FusionResult)
        assert result.decision in [DecisionType.AUTHENTICATE, DecisionType.CHALLENGE, DecisionType.REJECT]
        assert len(result.evidence_scores) == 4
        assert len(result.excluded_evidence) == 0

    def test_fuse_with_excluded_sources(self):
        fusion = BayesianConfidenceFusion()
        # Test with one source below minimum confidence threshold
        result = fusion.fuse(
            ml_confidence=0.05,  # Below MIN_VALID_CONFIDENCE (0.10)
            physics_confidence=0.90,
            behavioral_confidence=0.85,
            context_confidence=0.80,
        )
        assert isinstance(result, FusionResult)
        assert result.decision in [DecisionType.AUTHENTICATE, DecisionType.CHALLENGE, DecisionType.REJECT]
        # ML should be excluded
        assert len(result.excluded_evidence) == 1
        assert result.excluded_evidence[0].source == "ml"

    def test_fuse_with_all_sources_excluded(self):
        fusion = BayesianConfidenceFusion()
        # Test with all sources below minimum confidence threshold
        result = fusion.fuse(
            ml_confidence=0.05,
            physics_confidence=0.05,
            behavioral_confidence=0.05,
            context_confidence=0.05,
        )
        assert isinstance(result, FusionResult)
        # All sources should be excluded
        assert len(result.excluded_evidence) == 4
        assert result.degradation_mode is True



    def test_update_priors(self):
        fusion = BayesianConfidenceFusion()
        # Test that update_priors doesn't crash with learning disabled
        fusion.update_priors(was_authentic=True, posterior=0.9)
        # Should not raise an exception
        assert True

    def test_get_statistics(self):
        fusion = BayesianConfidenceFusion()
        stats = fusion.get_statistics()
        assert isinstance(stats, dict)
        assert "fusion_count" in stats

    def test_reset_history(self):
        fusion = BayesianConfidenceFusion()
        # Test that reset_history doesn't crash
        fusion.reset_history()
        assert True


class TestEdgeCases:
    def test_compute_posteriors_edge_cases(self):
        fusion = BayesianConfidenceFusion()
        
        # Test with empty evidence list
        posterior_authentic, posterior_spoof = fusion._compute_posteriors([])
        assert posterior_authentic == 0.85  # Should be prior
        assert posterior_spoof == 0.15  # Should be prior




    def test_compute_uncertainty_edge_cases(self):
        fusion = BayesianConfidenceFusion()
        
        # Test with extreme values
        uncertainty = fusion._compute_uncertainty(0.0, 0.0)
        assert uncertainty == 0.0
        
        uncertainty = fusion._compute_uncertainty(1.0, 0.0)
        assert uncertainty == 0.0
        
        uncertainty = fusion._compute_uncertainty(0.5, 0.5)
        assert uncertainty > 0.0
