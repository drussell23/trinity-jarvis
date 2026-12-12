# [Ouroboros] Modified by Ouroboros (op=op-01a127bb-) at 2026-10-10 21:33 UTC
# Reason: `backend/voice_unlock/orchestration/intelligent_retry_manager.py` has no corresponding test module. CREATE `tests/test_i

from __future__ import annotations
import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.voice_unlock.orchestration.intelligent_retry_manager import (
    FailureCause,
    RetryStrategy,
    RetryUrgency,
    FailureAnalysis,
    RetryDecision,
    MicrophoneProfile,
    IntelligentRetryManager,
    get_intelligent_retry_manager,
    analyze_and_decide_retry,
)




@pytest.mark.asyncio
async def test_analyze_failure_speech_too_quiet():
    """Test that analyze_failure correctly identifies speech too quiet."""
    manager = IntelligentRetryManager()
    
    # Mock audio metrics with low energy (indicating quiet speech)
    audio_metrics = {
        'snr_db': 20.0,
        'energy': 0.02,
        'duration_seconds': 1.0
    }
    
    analysis = await manager.analyze_failure(
        confidence=0.6,
        audio_metrics=audio_metrics,
        spoofing_flags=None,
        error_message=None
    )
    
    assert analysis.cause == FailureCause.SPEECH_TOO_QUIET
    assert 'Audio energy very low' in analysis.contributing_factors[0]


@pytest.mark.asyncio
async def test_analyze_failure_speech_too_short():
    """Test that analyze_failure correctly identifies speech too short."""
    manager = IntelligentRetryManager()
    
    # Mock audio metrics with short duration
    audio_metrics = {
        'snr_db': 20.0,
        'energy': 0.1,
        'duration_seconds': 0.3
    }
    
    analysis = await manager.analyze_failure(
        confidence=0.6,
        audio_metrics=audio_metrics,
        spoofing_flags=None,
        error_message=None
    )
    
    assert analysis.cause == FailureCause.SPEECH_TOO_SHORT
    assert 'Speech duration' in analysis.contributing_factors[0]


@pytest.mark.asyncio
async def test_analyze_failure_different_microphone():
    """Test that analyze_failure correctly identifies different microphone."""
    manager = IntelligentRetryManager()
    
    # Mock audio metrics indicating microphone mismatch
    audio_metrics = {
        'snr_db': 20.0,
        'energy': 0.1,
        'duration_seconds': 1.0,
        'mic_signature_mismatch': True
    }
    
    analysis = await manager.analyze_failure(
        confidence=0.6,
        audio_metrics=audio_metrics,
        spoofing_flags=None,
        error_message=None
    )
    
    assert analysis.cause == FailureCause.DIFFERENT_MICROPHONE
    assert 'Microphone characteristics different' in analysis.contributing_factors[0]


@pytest.mark.asyncio
async def test_analyze_failure_voice_different():
    """Test that analyze_failure correctly identifies voice different."""
    manager = IntelligentRetryManager()
    
    # Mock audio metrics with low confidence but good SNR
    audio_metrics = {
        'snr_db': 20.0,
        'energy': 0.1,
        'duration_seconds': 1.0
    }
    
    analysis = await manager.analyze_failure(
        confidence=0.2,
        audio_metrics=audio_metrics,
        spoofing_flags=None,
        error_message=None
    )
    
    assert analysis.cause == FailureCause.VOICE_DIFFERENT
    assert 'Voice match' in analysis.contributing_factors[0]


@pytest.mark.asyncio
async def test_determine_retry_strategy_background_noise():
    """Test that determine_retry_strategy returns correct decision for background noise."""
    manager = IntelligentRetryManager()
    
    analysis = FailureAnalysis(
        cause=FailureCause.BACKGROUND_NOISE,
        confidence=0.8
    )
    
    decision = await manager.determine_retry_strategy(analysis, attempt_number=1)
    
    assert decision.should_retry is True
    assert decision.strategy == RetryStrategy.GUIDED_RETRY
    assert decision.urgency == RetryUrgency.AFTER_ADJUSTMENT
    assert 'background noise' in decision.guidance_text.lower()
    assert 'reduce_noise' in decision.adjustments_needed


@pytest.mark.asyncio
async def test_determine_retry_strategy_security_failure():
    """Test that determine_retry_strategy returns no retry for security failures."""
    manager = IntelligentRetryManager()
    
    # Test replay detection
    analysis = FailureAnalysis(cause=FailureCause.REPLAY_DETECTED)
    decision = await manager.determine_retry_strategy(analysis)
    
    assert decision.should_retry is False
    assert decision.strategy == RetryStrategy.SECURITY_LOCKOUT
    assert decision.urgency == RetryUrgency.NOT_RECOMMENDED
    
    # Test spoofing detection
    analysis = FailureAnalysis(cause=FailureCause.SPOOFING_DETECTED)
    decision = await manager.determine_retry_strategy(analysis)
    
    assert decision.should_retry is False
    assert decision.strategy == RetryStrategy.SECURITY_LOCKOUT


@pytest.mark.asyncio
async def test_determine_retry_strategy_unknown_speaker():
    """Test that determine_retry_strategy escalates for unknown speaker."""
    manager = IntelligentRetryManager()
    
    analysis = FailureAnalysis(cause=FailureCause.UNKNOWN_SPEAKER)
    decision = await manager.determine_retry_strategy(analysis)
    
    assert decision.should_retry is False
    assert decision.strategy == RetryStrategy.ESCALATE_TO_MANUAL
    assert 'password' in decision.guidance_text.lower()


@pytest.mark.asyncio
async def test_determine_retry_strategy_max_attempts():
    """Test that determine_retry_strategy escalates after max attempts."""
    manager = IntelligentRetryManager()
    
    analysis = FailureAnalysis(cause=FailureCause.BACKGROUND_NOISE)
    decision = await manager.determine_retry_strategy(analysis, attempt_number=3, max_attempts=3)
    
    assert decision.should_retry is False
    assert decision.strategy == RetryStrategy.ALTERNATIVE_AUTH
    assert 'security question' in decision.guidance_text.lower()


@pytest.mark.asyncio
async def test_get_intelligent_retry_manager_singleton():
    """Test that get_intelligent_retry_manager returns the same instance."""
    manager1 = await get_intelligent_retry_manager()
    manager2 = await get_intelligent_retry_manager()
    assert manager1 is manager2


def test_import_smoke_test():
    """Verify that all public classes and functions can be imported."""
    assert FailureCause
    assert RetryStrategy
    assert RetryUrgency
    assert FailureAnalysis
    assert RetryDecision
    assert MicrophoneProfile
    assert IntelligentRetryManager
    assert get_intelligent_retry_manager
    assert analyze_and_decide_retry
