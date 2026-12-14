# [Ouroboros] Modified by Ouroboros (op=op-01a12790-) at 2026-10-10 20:48 UTC
# Reason: `backend/voice_unlock/transparency/progressive_feedback_generator.py` has no corresponding test module. CREATE `tests/te

import asyncio
from unittest.mock import patch, MagicMock

import pytest

from backend.voice_unlock.transparency.progressive_feedback_generator import (
    ConfidenceLevel,
    FeedbackContext,
    FeedbackTone,
    ProgressiveFeedbackGenerator,
    TimeOfDay,
    generate_feedback,
    get_progressive_feedback_generator,
)


@pytest.mark.asyncio
async def test_get_progressive_feedback_generator_singleton():
    """Test that get_progressive_feedback_generator returns a singleton."""
    generator1 = await get_progressive_feedback_generator()
    generator2 = await get_progressive_feedback_generator()
    assert generator1 is generator2


@pytest.mark.asyncio
async def test_generate_feedback_convenience_function():
    """Test the convenience function generate_feedback."""
    context = FeedbackContext(
        confidence=0.95,
        decision="AUTHENTICATED",
        user_name="operator",
    )
    feedback = generate_feedback(0.95, "AUTHENTICATED", "operator")
    assert feedback.confidence_level == ConfidenceLevel.VERY_HIGH
    assert "operator" in feedback.full_message




@pytest.mark.asyncio
async def test_generate_security_incident_feedback():
    """Test security incident feedback generation."""
    generator = ProgressiveFeedbackGenerator()
    
    # Test replay attack
    message = generator.generate_security_incident_feedback(
        "replay_attack", "operator", {"genuine_probability": 0.3, "anomaly_flags": ["pitch", "formant"]}
    )
    assert "Security alert" in message
    
    # Test unknown speaker
    message = generator.generate_security_incident_feedback(
        "unknown_speaker", "operator"
    )
    assert "I don't recognize this voice" in message
    
    # Test deepfake
    message = generator.generate_security_incident_feedback(
        "deepfake", "operator", {"genuine_probability": 0.2, "anomaly_flags": ["pitch", "formant", "tempo"]}
    )
    assert "Advanced security alert" in message
    
    # Test multiple failed attempts
    message = generator.generate_security_incident_feedback(
        "multiple_failed_attempts", "operator", {"attempts": 5}
    )
    assert "Quick heads up" in message


@pytest.mark.asyncio
async def test_generate_learning_acknowledgment():
    """Test learning acknowledgment feedback generation."""
    generator = ProgressiveFeedbackGenerator()
    
    # Test new microphone
    message = generator.generate_learning_acknowledgment(
        "new_microphone", "operator", {"microphone_name": "USB Microphone"}
    )
    assert "I've learned your voice profile" in message
    
    # Test new environment
    message = generator.generate_learning_acknowledgment(
        "new_environment", "operator", {"environment": "office"}
    )
    assert "First time unlocking from" in message
    
    # Test voice evolution
    message = generator.generate_learning_acknowledgment(
        "voice_evolution", "operator"
    )
    assert "I've noticed your voice has evolved" in message
    
    # Test milestone
    message = generator.generate_learning_acknowledgment(
        "milestone", "operator", {"unlock_count": 100}
    )
    assert "Fun fact" in message


@pytest.mark.asyncio
async def test_generate_environment_feedback():
    """Test environment-aware feedback generation."""
    generator = ProgressiveFeedbackGenerator()
    
    # Test noisy environment
    message = generator.generate_environment_feedback("noisy", 0.95, "operator")
    assert "Give me a second" in message
    
    # Test outdoor environment
    message = generator.generate_environment_feedback("outdoor", 0.85, "operator")
    assert "Adjusting for outdoor acoustics" in message
    
    # Test quiet environment with high confidence
    message = generator.generate_environment_feedback("quiet", 0.98, "operator")
    assert "Unlocking quietly" in message
    
    # Test quiet environment with low confidence
    message = generator.generate_environment_feedback("quiet", 0.75, "operator")
    assert "Verified. Unlocking for you" in message


@pytest.mark.asyncio
async def test_generate_with_name_disabled():
    """Test feedback generation when name usage is disabled."""
    generator = ProgressiveFeedbackGenerator(use_name=False)
    
    context = FeedbackContext(
        confidence=0.95,
        decision="AUTHENTICATED",
        user_name="operator",
    )
    feedback = generator.generate(context)
    assert "there" in feedback.full_message
    assert "operator" not in feedback.full_message


@pytest.mark.asyncio
async def test_generate_with_greetings_disabled():
    """Test feedback generation when greetings are disabled."""
    generator = ProgressiveFeedbackGenerator(use_greetings=False)
    
    context = FeedbackContext(
        confidence=0.95,
        decision="AUTHENTICATED",
        user_name="operator",
        time_of_day=TimeOfDay.MORNING,
    )
    feedback = generator.generate(context)
    assert "Good morning" not in feedback.full_message


@pytest.mark.asyncio
async def test_edge_case_confidence_levels():
    """Test edge cases for confidence level mappings."""
    generator = ProgressiveFeedbackGenerator()
    
    # Test exact boundaries
    context = FeedbackContext(confidence=0.95)
    feedback = generator.generate(context)
    assert feedback.confidence_level == ConfidenceLevel.VERY_HIGH
    
    context.confidence = 0.90
    feedback = generator.generate(context)
    assert feedback.confidence_level == ConfidenceLevel.HIGH
    
    context.confidence = 0.85
    feedback = generator.generate(context)
    assert feedback.confidence_level == ConfidenceLevel.GOOD
    
    context.confidence = 0.80
    feedback = generator.generate(context)
    assert feedback.confidence_level == ConfidenceLevel.BORDERLINE
    
    context.confidence = 0.75
    feedback = generator.generate(context)
    assert feedback.confidence_level == ConfidenceLevel.LOW
    
    context.confidence = 0.50
    feedback = generator.generate(context)
    assert feedback.confidence_level == ConfidenceLevel.VERY_LOW
    
    context.confidence = 0.49
    feedback = generator.generate(context)
    assert feedback.confidence_level == ConfidenceLevel.FAILED