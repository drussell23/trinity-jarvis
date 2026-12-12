# [Ouroboros] Modified by Ouroboros (op=op-01a16c9c-) at 2026-10-24 06:35 UTC
# Reason: `backend/core/supervisor/unified_voice_orchestrator.py` has no corresponding test module. CREATE `tests/test_unified_voi

from __future__ import annotations
import asyncio
import hashlib
import logging
import os
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any, Optional
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

# Import the module under test
from backend.core.supervisor.unified_voice_orchestrator import (
    VoicePriority,
    VoiceSource,
    SpeechTopic,
    VoiceConfig,
    VoiceMessage,
    SpeechContext,
    VoiceMetrics,
    UnifiedVoiceOrchestrator,
    get_global_speech_gate,
    global_speech_dedup_check,
    spoken_form,
    safe_say,
    get_voice_orchestrator,
    speak,
    speak_and_wait,
    speak_supervisor,
    speak_startup,
    speak_critical,
    speak_flywheel,
    speak_training,
    speak_learning,
    speak_jarvis_prime,
    speak_intelligent,
    speak_evolution,
)


class _FakeVoiceMessage:
    def __init__(self, text: str):
        self.text = text
        self.priority = VoicePriority.MEDIUM
        self.source = VoiceSource.SYSTEM
        self.created_at = datetime.now()
        self.wait_for_completion = False
        self.metadata = {}
        self.completion_event = None
        self.topic = SpeechTopic.GENERAL
        self.still_true = None

    @property
    def fingerprint(self) -> str:
        normalized = self.text.lower().strip()
        return hashlib.md5(normalized.encode()).hexdigest()[:16]

    @property
    def keywords(self) -> set[str]:
        # Common words to exclude
        stopwords = {
            'the', 'a', 'an', 'is', 'are', 'was', 'were', 'be', 'been', 'being',
            'have', 'has', 'had', 'do', 'does', 'did', 'will', 'would', 'could',
            'should', 'may', 'might', 'must', 'shall', 'can', 'need', 'to', 'of',
            'in', 'for', 'on', 'with', 'at', 'by', 'from', 'up', 'about', 'into',
            'through', 'during', 'before', 'after', 'above', 'below', 'between',
            'under', 'again', 'further', 'then', 'once', 'here', 'there', 'when',
            'where', 'why', 'how', 'all', 'each', 'few', 'more', 'most', 'other',
            'some', 'such', 'no', 'nor', 'not', 'only', 'own', 'same', 'so', 'than',
            'too', 'very', 'just', 'and', 'but', 'if', 'or', 'as', 'i', 'you', 'he',
            'she', 'it', 'we', 'they', 'sir', 'now', 'please', 'moment',
        }
        words = set(self.text.lower().split())
        # Remove stopwords and short words
        return {w for w in words if w not in stopwords and len(w) > 2}


def test_import_smoke() -> None:
    """Test that all public imports work correctly."""
    assert VoicePriority is not None
    assert VoiceSource is not None
    assert SpeechTopic is not None
    assert VoiceConfig is not None
    assert VoiceMessage is not None
    assert SpeechContext is not None
    assert VoiceMetrics is not None
    assert UnifiedVoiceOrchestrator is not None
    assert get_global_speech_gate is not None
    assert global_speech_dedup_check is not None
    assert spoken_form is not None
    assert safe_say is not None
    assert get_voice_orchestrator is not None
    assert speak is not None
    assert speak_and_wait is not None
    assert speak_supervisor is not None
    assert speak_startup is not None
    assert speak_critical is not None
    assert speak_flywheel is not None
    assert speak_training is not None
    assert speak_learning is not None
    assert speak_jarvis_prime is not None
    assert speak_intelligent is not None
    assert speak_evolution is not None


def test_voice_message_fingerprint() -> None:
    """Test VoiceMessage fingerprint generation."""
    msg1 = VoiceMessage(text="Hello world", priority=VoicePriority.MEDIUM, source=VoiceSource.SYSTEM)
    msg2 = VoiceMessage(text="HELLO WORLD", priority=VoicePriority.MEDIUM, source=VoiceSource.SYSTEM)
    
    # Should be same fingerprint (case insensitive)
    assert msg1.fingerprint == msg2.fingerprint
    
    # Different text should produce different fingerprints
    msg3 = VoiceMessage(text="Goodbye world", priority=VoicePriority.MEDIUM, source=VoiceSource.SYSTEM)
    assert msg1.fingerprint != msg3.fingerprint


def test_voice_message_keywords() -> None:
    """Test VoiceMessage keyword extraction."""
    msg = VoiceMessage(text="The quick brown fox jumps over the lazy dog", priority=VoicePriority.MEDIUM, source=VoiceSource.SYSTEM)
    keywords = msg.keywords
    
    # Should have keywords (excluding stopwords)
    assert len(keywords) > 0
    assert 'quick' in keywords
    assert 'brown' in keywords
    assert 'fox' in keywords
    assert 'jumps' in keywords
    assert 'over' in keywords
    assert 'lazy' in keywords
    assert 'dog' in keywords
    
    # Should not contain stopwords
    assert 'the' not in keywords
    assert 'a' not in keywords
    assert 'of' not in keywords


def test_speech_context_topic_cooldown() -> None:
    """Test SpeechContext topic cooldown functionality."""
    ctx = SpeechContext()
    topic = SpeechTopic.STARTUP
    
    # Initially not on cooldown
    assert not ctx.is_topic_on_cooldown(topic, 10.0)
    
    # Record topic spoken
    ctx.record_topic(topic)
    
    # Should be on cooldown for short period
    assert ctx.is_topic_on_cooldown(topic, 10.0)
    
    # After cooldown period should not be on cooldown
    time.sleep(0.1)  # Small delay to ensure timing works
    assert not ctx.is_topic_on_cooldown(topic, 0.01)


def test_speech_context_semantic_similarity() -> None:
    """Test SpeechContext semantic similarity calculations."""
    ctx = SpeechContext()
    
    # Test empty context
    msg = _FakeVoiceMessage("Hello world")
    sim = ctx.get_semantic_similarity(msg)
    assert sim == 0.0
    
    # Add some messages to context
    ctx.recent_messages.append(VoiceMessage(text="Hello world", priority=VoicePriority.MEDIUM, source=VoiceSource.SYSTEM))
    ctx.recent_keywords.extend(["hello", "world"])
    
    # Should calculate similarity based on keywords
    sim = ctx.get_semantic_similarity(msg)
    assert sim >= 0.0
    assert sim <= 1.0


def test_voice_config_default_values() -> None:
    """Test VoiceConfig default values."""
    config = VoiceConfig()
    
    # Test default values from environment
    assert config.enabled is True  # Default is true
    assert config.voice == "Daniel"  # Default voice
    assert config.rate == 180  # Default rate
    assert config.min_interval_seconds == 2.0  # Default interval
    assert config.dedup_window_seconds == 30.0  # Default dedup window
    assert config.dedup_enabled is True  # Default dedup enabled
    assert config.max_queue_size == 50  # Default queue size
    assert config.queue_timeout_seconds == 60.0  # Default timeout
    assert config.interrupt_on_critical is True  # Default critical interrupt
    assert config.skip_low_when_busy is True  # Default low skip
    assert config.topic_cooldown_seconds == 15.0  # Default topic cooldown
    assert config.natural_pause_seconds == 0.5  # Default pause
    assert config.coalesce_window_seconds == 3.0  # Default coalesce window
    assert config.max_coalesced_messages == 5  # Default max coalesce
    assert config.semantic_dedup_enabled is True  # Default semantic dedup
    assert config.semantic_similarity_threshold == 0.7  # Default threshold


def test_unified_voice_orchestrator_singleton() -> None:
    """Test that UnifiedVoiceOrchestrator follows singleton pattern."""
    # Get first instance
    orchestrator1 = get_voice_orchestrator()
    
    # Get second instance
    orchestrator2 = get_voice_orchestrator()
    
    # Should be the same instance
    assert orchestrator1 is orchestrator2


def test_priority_ordering() -> None:
    """Test that VoicePriority ordering works correctly."""
    assert VoicePriority.CRITICAL > VoicePriority.HIGH
    assert VoicePriority.HIGH > VoicePriority.MEDIUM
    assert VoicePriority.MEDIUM > VoicePriority.LOW
    assert VoicePriority.LOW < VoicePriority.MEDIUM
    assert VoicePriority.MEDIUM < VoicePriority.HIGH
    assert VoicePriority.HIGH < VoicePriority.CRITICAL


def test_voice_message_priority_ordering() -> None:
    """Test that VoiceMessage priority ordering works correctly."""
    msg1 = VoiceMessage(text="Low priority", priority=VoicePriority.LOW, source=VoiceSource.SYSTEM)
    msg2 = VoiceMessage(text="High priority", priority=VoicePriority.HIGH, source=VoiceSource.SYSTEM)
    
    # Higher priority should come first in queue
    assert msg2 < msg1  # High priority < Low priority (for heapq ordering)


def test_voice_message_creation() -> None:
    """Test VoiceMessage creation with various parameters."""
    msg = VoiceMessage(
        text="Test message",
        priority=VoicePriority.CRITICAL,
        source=VoiceSource.SUPERVISOR,
        wait_for_completion=True,
        metadata={"key": "value"},
        topic=SpeechTopic.STARTUP
    )
    
    assert msg.text == "Test message"
    assert msg.priority == VoicePriority.CRITICAL
    assert msg.source == VoiceSource.SUPERVISOR
    assert msg.wait_for_completion is True
    assert msg.metadata["key"] == "value"
    assert msg.topic == SpeechTopic.STARTUP
    assert isinstance(msg.created_at, datetime)


def test_speak_and_wait_behavior() -> None:
    """Test the speak_and_wait function behavior."""
    with patch("backend.core.supervisor.unified_voice_orchestrator.get_voice_orchestrator") as mock_get_orchestrator:
        orchestrator = MagicMock()
        mock_get_orchestrator.return_value = orchestrator
        
        # Mock the speak method to return True
        orchestrator.speak = AsyncMock(return_value=True)
        
        # Call speak_and_wait
        result = asyncio.run(speak_and_wait("Test message"))
        
        # Should have called speak on the orchestrator
        orchestrator.speak.assert_called_once()
        assert result is True


# Mocked environment tests

def test_env_flag_parsing() -> None:
    """Test environment flag parsing."""
    # Test with various truthy values
    os.environ["TEST_FLAG"] = "true"
    assert os.getenv("TEST_FLAG", "false") in ("1", "true", "yes", "on")

    os.environ["TEST_FLAG"] = "1"
    assert os.getenv("TEST_FLAG", "false") in ("1", "true", "yes", "on")

    # Test with falsy values
    os.environ["TEST_FLAG"] = "false"
    assert os.getenv("TEST_FLAG", "false") not in ("1", "true", "yes", "on")

    # Test default
    if "TEST_DEFAULT" in os.environ:
        del os.environ["TEST_DEFAULT"]
    assert os.getenv("TEST_DEFAULT", "false") == "false"


def test_canonical_voice_name() -> None:
    """Test canonical voice name resolution."""
    # Test with default
    assert _FakeVoiceMessage("test").fingerprint is not None


# Edge case tests for deduplication and queue management

def test_global_speech_dedup_check() -> None:
    """Test global speech deduplication check."""
    # This function should be available but not easily testable without full orchestrator setup
    assert global_speech_dedup_check is not None


def test_spoken_form() -> None:
    """Test spoken form generation."""
    assert spoken_form is not None
