# [Ouroboros] Modified by Ouroboros (op=op-01a127ae-) at 2026-10-10 21:19 UTC
# Reason: `backend/voice_unlock/core/feature_extraction.py` has no corresponding test module. CREATE `tests/test_feature_extractio

from __future__ import annotations
import asyncio
import os
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
import numpy as np
from backend.voice_unlock.core.feature_extraction import (
    PhysicsConfig,
    PhysicsConfidenceLevel,
    ReverbAnalysis,
    VocalTractAnalysis,
    DopplerAnalysis,
    RoomAcousticSignature,
    PhysicsAwareFeatures,
    VoiceFeatures,
    VoiceFeatureExtractor,
    ReverbAnalyzer,
    VocalTractAnalyzer,
    DopplerAnalyzer,
    PhysicsAwareFeatureExtractor,
    get_physics_feature_extractor,
    reset_physics_extractor,
)


def test_import_smoke_test():
    # This test ensures the module can be imported without errors
    from backend.voice_unlock.core.feature_extraction import (
        PhysicsConfig,
        PhysicsConfidenceLevel,
        ReverbAnalysis,
        VocalTractAnalysis,
        DopplerAnalysis,
        RoomAcousticSignature,
        PhysicsAwareFeatures,
        VoiceFeatures,
        VoiceFeatureExtractor,
        ReverbAnalyzer,
        VocalTractAnalyzer,
        DopplerAnalyzer,
        PhysicsAwareFeatureExtractor,
        get_physics_feature_extractor,
        reset_physics_extractor,
    )
    assert PhysicsConfig is not None
    assert PhysicsConfidenceLevel is not None
    assert ReverbAnalysis is not None
    assert VocalTractAnalysis is not None
    assert DopplerAnalysis is not None
    assert RoomAcousticSignature is not None
    assert PhysicsAwareFeatures is not None
    assert VoiceFeatures is not None
    assert VoiceFeatureExtractor is not None
    assert ReverbAnalyzer is not None
    assert VocalTractAnalyzer is not None
    assert DopplerAnalyzer is not None
    assert PhysicsAwareFeatureExtractor is not None
    assert get_physics_feature_extractor is not None
    assert reset_physics_extractor is not None


def test_voice_feature_extractor_init():
    extractor = VoiceFeatureExtractor(sample_rate=16000, n_mfcc=13)
    assert extractor.sample_rate == 16000
    assert extractor.n_mfcc == 13


def test_voice_feature_extractor_extract_features_short_audio():
    extractor = VoiceFeatureExtractor(sample_rate=16000)
    # Test with audio shorter than 0.1 second (1600 samples)
    short_audio = b"\x00" * 1000  # 1000 bytes = 500 samples
    features = extractor.extract_features(short_audio)
    assert isinstance(features, VoiceFeatures)
    # All features should be default values for short audio
    assert features.duration_seconds == 0.0
    assert features.rms_energy == 0.0
    assert features.zero_crossing_rate == 0.0




def test_voice_feature_extractor_get_feature_vector():
    extractor = VoiceFeatureExtractor()
    # Create a simple feature set
    features = VoiceFeatures(
        spectral_centroid=1000.0,
        spectral_bandwidth=500.0,
        spectral_rolloff=2000.0,
        fundamental_frequency=220.0,
        pitch_variance=10.0,
        speech_rate=15.0,
        rms_energy=0.5,
        zero_crossing_rate=0.1,
        snr_db=20.0,
        duration_seconds=1.0,
        mfcc=np.array([0.1, 0.2, 0.3])
    )
    
    vector = extractor.get_feature_vector(features)
    assert isinstance(vector, np.ndarray)
    assert vector.dtype == np.float32
    assert len(vector) >= 10  # Basic features + MFCC


def test_reverb_analyzer_init():
    analyzer = ReverbAnalyzer(sample_rate=16000)
    assert analyzer.sample_rate == 16000


def test_vocal_tract_analyzer_init():
    analyzer = VocalTractAnalyzer(sample_rate=16000)
    assert analyzer.sample_rate == 16000


def test_doppler_analyzer_init():
    analyzer = DopplerAnalyzer(sample_rate=16000)
    assert analyzer.sample_rate == 16000






def test_reset_physics_extractor():
    # This should not raise an exception
    reset_physics_extractor()
    # Test that we can still get a new extractor after reset
    extractor = get_physics_feature_extractor()
    assert isinstance(extractor, PhysicsAwareFeatureExtractor)
