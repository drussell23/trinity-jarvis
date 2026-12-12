# [Ouroboros] Modified by Ouroboros (op=op-01a127b8-) at 2026-10-10 21:30 UTC
# Reason: `backend/voice_unlock/reasoning/voice_health_analyzer.py` has no corresponding test module. CREATE `tests/test_voice_hea

from __future__ import annotations
import asyncio
import logging
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.voice_unlock.reasoning.voice_health_analyzer import (
    VoiceHealthAnalyzer,
    VoiceHealthIndicator,
    VoiceConfidenceImpact,
    VoiceHealthResult,
    VoiceBaseline,
    analyze_voice_health,
    get_voice_health_analyzer,
)


def test_import_smoke_test():
    """Verify that all public classes and functions can be imported."""
    assert VoiceHealthAnalyzer
    assert VoiceHealthIndicator
    assert VoiceConfidenceImpact
    assert VoiceHealthResult
    assert VoiceBaseline
    assert analyze_voice_health
    assert get_voice_health_analyzer


@pytest.mark.asyncio
async def test_analyze_voice_health_returns_result():
    """Test that analyze_voice_health returns a VoiceHealthResult."""
    # Mock the analyzer to avoid actual audio processing
    with patch('backend.voice_unlock.reasoning.voice_health_analyzer.get_voice_health_analyzer') as mock_get_analyzer:
        mock_analyzer = AsyncMock()
        mock_result = VoiceHealthResult(health_state=VoiceHealthIndicator.HEALTHY)
        mock_analyzer.analyze.return_value = mock_result
        mock_get_analyzer.return_value = mock_analyzer

        result = await analyze_voice_health(b"fake_audio", "test_user")
        assert isinstance(result, VoiceHealthResult)
        assert result.health_state == VoiceHealthIndicator.HEALTHY


@pytest.mark.asyncio
async def test_get_voice_health_analyzer_singleton():
    """Test that get_voice_health_analyzer returns the same instance."""
    analyzer1 = await get_voice_health_analyzer()
    analyzer2 = await get_voice_health_analyzer()
    assert analyzer1 is analyzer2




@pytest.mark.asyncio
async def test_analyze_handles_invalid_audio():
    """Test that analyze handles invalid audio gracefully."""
    analyzer = VoiceHealthAnalyzer()
    # Mock feature extraction to raise an exception
    with patch.object(analyzer, '_extract_features', side_effect=Exception("Audio processing error")):
        result = await analyzer.analyze(b"fake_audio", "test_user")
        assert isinstance(result, VoiceHealthResult)
        assert result.health_state == VoiceHealthIndicator.UNKNOWN


@pytest.mark.asyncio
async def test_analyze_with_baseline_comparison():
    """Test analyze with baseline comparison enabled."""
    analyzer = VoiceHealthAnalyzer(enable_baseline_comparison=True)
    
    # Mock baseline
    mock_baseline = VoiceBaseline(user_id="test_user", avg_fundamental_frequency=100.0)
    
    with patch.object(analyzer, '_get_baseline', return_value=mock_baseline):
        result = await analyzer.analyze(b"fake_audio", "test_user", baseline=mock_baseline)
        assert isinstance(result, VoiceHealthResult)


@pytest.mark.asyncio
async def test_analyze_without_baseline_comparison():
    """Test analyze with baseline comparison disabled."""
    analyzer = VoiceHealthAnalyzer(enable_baseline_comparison=False)
    
    # Mock _get_baseline to not be called
    with patch.object(analyzer, '_get_baseline') as mock_get_baseline:
        result = await analyzer.analyze(b"fake_audio", "test_user")
        assert isinstance(result, VoiceHealthResult)
        mock_get_baseline.assert_not_called()


def test_determine_health_state_healthy():
    """Test that determine_health_state returns HEALTHY when all scores are low."""
    analyzer = VoiceHealthAnalyzer()
    result = VoiceHealthResult(
        hoarseness_score=0.1,
        congestion_score=0.1,
        fatigue_score=0.1,
        stress_score=0.1,
        emotion_score=0.1
    )
    state = analyzer._determine_health_state(result)
    assert state == VoiceHealthIndicator.HEALTHY


def test_determine_health_state_hoarse():
    """Test that determine_health_state returns HOARSE when hoarseness score is high."""
    analyzer = VoiceHealthAnalyzer()
    result = VoiceHealthResult(hoarseness_score=0.6)
    state = analyzer._determine_health_state(result)
    assert state == VoiceHealthIndicator.HOARSE


def test_determine_health_state_congested():
    """Test that determine_health_state returns CONGESTED when congestion score is high."""
    analyzer = VoiceHealthAnalyzer()
    result = VoiceHealthResult(congestion_score=0.6)
    state = analyzer._determine_health_state(result)
    assert state == VoiceHealthIndicator.CONGESTED


def test_determine_health_state_fatigued():
    """Test that determine_health_state returns FATIGUED when fatigue score is high."""
    analyzer = VoiceHealthAnalyzer()
    result = VoiceHealthResult(fatigue_score=0.6)
    state = analyzer._determine_health_state(result)
    assert state == VoiceHealthIndicator.FATIGUED


def test_determine_health_state_stressed():
    """Test that determine_health_state returns STRESSED when stress score is high."""
    analyzer = VoiceHealthAnalyzer()
    result = VoiceHealthResult(stress_score=0.6)
    state = analyzer._determine_health_state(result)
    assert state == VoiceHealthIndicator.STRESSED




def test_calculate_confidence_impact_no_impact():
    """Test that calculate_confidence_impact returns NO_IMPACT when health score is high."""
    analyzer = VoiceHealthAnalyzer()
    result = VoiceHealthResult(health_score=0.9)
    impact = analyzer._calculate_confidence_impact(result)
    assert impact == VoiceConfidenceImpact.NO_IMPACT










def test_calculate_health_score_healthy():
    """Test that calculate_health_score returns high score for healthy state."""
    analyzer = VoiceHealthAnalyzer()
    result = VoiceHealthResult(
        hoarseness_score=0.1,
        congestion_score=0.1,
        fatigue_score=0.1,
        stress_score=0.1
    )
    score = analyzer._calculate_health_score(result)
    assert 0.8 <= score <= 1.0






@pytest.mark.asyncio
async def test_update_baseline_empty_features():
    """Test that update_baseline handles empty features gracefully."""
    analyzer = VoiceHealthAnalyzer()
    await analyzer.update_baseline("test_user", {})
    assert "test_user" in analyzer._baselines


@pytest.mark.asyncio
async def test_get_baseline_with_cache():
    """Test that get_baseline uses cached baseline when available."""
    analyzer = VoiceHealthAnalyzer()
    baseline = VoiceBaseline(user_id="test_user", avg_fundamental_frequency=100.0)
    analyzer._baselines["test_user"] = baseline
    
    result = await analyzer._get_baseline("test_user")
    assert result is baseline


