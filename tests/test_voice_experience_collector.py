# [Ouroboros] Modified by Ouroboros (op=op-01a1279a-) at 2026-10-10 20:57 UTC
# Reason: `backend/voice_unlock/learning/voice_experience_collector.py` has no corresponding test module. CREATE `tests/test_voice

from __future__ import annotations
import asyncio
import time
from typing import Any, Dict, List, Optional
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

# Import the module under test
from backend.voice_unlock.learning.voice_experience_collector import (
    ExperienceOutcome,
    ExperienceQuality,
    VoiceExperience,
    CollectionStats,
    VoiceExperienceCollector,
    get_voice_experience_collector,
    collect_voice_experience,
)


@pytest.mark.asyncio
async def test_import_smoke_test():
    """Test that the module can be imported without errors."""
    # This test ensures all imports work correctly
    assert VoiceExperienceCollector is not None
    assert ExperienceOutcome is not None
    assert ExperienceQuality is not None
    assert VoiceExperience is not None
    assert CollectionStats is not None
    assert get_voice_experience_collector is not None
    assert collect_voice_experience is not None






@pytest.mark.asyncio
async def test_collect_basic_functionality():
    """Test basic experience collection."""
    collector = VoiceExperienceCollector()
    await collector.start()
    
    # Collect an experience
    experience_id = await collector.collect(
        session_id="test_session",
        user_id="test_user",
        outcome=ExperienceOutcome.TRUE_POSITIVE,
        confidence=0.95,
        audio_metrics={"snr_db": 15.0, "duration_seconds": 2.0},
    )
    
    assert experience_id is not None
    assert len(collector._buffer) == 1
    
    # Check stats
    stats = collector.get_stats()
    assert stats.total_collected == 1
    
    await collector.stop()








@pytest.mark.asyncio
async def test_collect_with_callbacks():
    """Test collection with registered callbacks."""
    collector = VoiceExperienceCollector()
    await collector.start()
    
    # Register callbacks
    collected_calls = []
    forwarded_calls = []
    
    def on_collected(exp):
        collected_calls.append(exp)
    
    def on_forwarded(count):
        forwarded_calls.append(count)
    
    collector.on_experience_collected(on_collected)
    collector.on_batch_forwarded(on_forwarded)
    
    # Collect an experience
    experience_id = await collector.collect(
        session_id="test_session",
        user_id="test_user",
        outcome=ExperienceOutcome.TRUE_POSITIVE,
        confidence=0.95,
    )
    
    assert experience_id is not None
    assert len(collected_calls) == 1
    
    await collector.stop()






@pytest.mark.asyncio
async def test_convenience_function():
    """Test the convenience function collect_voice_experience."""
    # Test that it works through the singleton
    collector = await get_voice_experience_collector()
    await collector.start()
    
    # This should work without error
    experience_id = await collect_voice_experience(
        session_id="test_session",
        user_id="test_user",
        outcome=ExperienceOutcome.TRUE_POSITIVE,
        confidence=0.95,
    )
    
    assert experience_id is not None
    
    await collector.stop()
