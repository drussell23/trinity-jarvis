"""
Voice Unlock Core Module

Physics-aware feature extraction and Bayesian fusion. Liveness -- is this a
live voice or a recording? -- is NOT decided here: it has one authority, the
liveness evaluator (``backend.voice_unlock.liveness_evaluator``, asked through
``VoiceIdentity.judge_liveness``).

Usage:
    from backend.voice_unlock.core import get_physics_feature_extractor, get_bayesian_fusion
"""

# Feature extraction
from .feature_extraction import (
    VoiceFeatureExtractor,
    VoiceFeatures,
    PhysicsAwareFeatureExtractor,
    PhysicsAwareFeatures,
    PhysicsConfidenceLevel,
    get_physics_feature_extractor
)

# Bayesian fusion
from .bayesian_fusion import (
    BayesianConfidenceFusion,
    BayesianFusionConfig,
    FusionResult,
    DecisionType,
    EvidenceScore,
    get_bayesian_fusion
)

__all__ = [
    # Feature extraction
    'VoiceFeatureExtractor',
    'VoiceFeatures',
    'PhysicsAwareFeatureExtractor',
    'PhysicsAwareFeatures',
    'PhysicsConfidenceLevel',
    'get_physics_feature_extractor',
    # Bayesian fusion
    'BayesianConfidenceFusion',
    'BayesianFusionConfig',
    'FusionResult',
    'DecisionType',
    'EvidenceScore',
    'get_bayesian_fusion'
]

__version__ = "2.5.0"
