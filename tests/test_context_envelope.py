# [Ouroboros] Modified by Ouroboros (op=op-01a16c2a-) at 2026-10-24 04:31 UTC
# Reason: `backend/core/models/context_envelope.py` has no corresponding test module. CREATE `tests/test_context_envelope.py` cont

import pytest
from datetime import datetime, timedelta
from unittest.mock import patch

from backend.core.models.context_envelope import (
    ContextCategory,
    ContextPriority,
    ContextState,
    ContextMetadata,
    ContextEnvelope,
    VisionContextPayload,
    InteractionContextPayload,
)


class TestContextCategory:
    """Test ContextCategory enum values and behavior."""

    def test_from_string_case_insensitive(self):
        """Test that from_string handles case-insensitive lookup."""
        assert ContextCategory.from_string("vision") == ContextCategory.VISION
        assert ContextCategory.from_string("VISION") == ContextCategory.VISION
        assert ContextCategory.from_string("Vision") == ContextCategory.VISION

    def test_from_string_fallback(self):
        """Test that from_string falls back to SYSTEM for unknown categories."""
        assert ContextCategory.from_string("unknown") == ContextCategory.SYSTEM
        assert ContextCategory.from_string("random") == ContextCategory.SYSTEM


class TestContextPriority:
    """Test ContextPriority enum values and behavior."""

    def test_priority_values(self):
        """Test that all priority levels have expected numeric values."""
        assert ContextPriority.CRITICAL.value == 100
        assert ContextPriority.HIGH.value == 75
        assert ContextPriority.NORMAL.value == 50
        assert ContextPriority.LOW.value == 25
        assert ContextPriority.BACKGROUND.value == 10


class TestContextState:
    """Test ContextState enum values and behavior."""

    def test_state_values(self):
        """Test that all state values have expected string representations."""
        assert ContextState.PENDING.value == "pending"
        assert ContextState.ACTIVE.value == "active"
        assert ContextState.CONSUMED.value == "consumed"
        assert ContextState.EXPIRED.value == "expired"
        assert ContextState.INVALIDATED.value == "invalidated"


class TestContextMetadata:
    """Test ContextMetadata functionality."""

    def test_with_tags(self):
        """Test the with_tags method creates new metadata with combined tags."""
        original = ContextMetadata(tags=("ui", "form"))
        new_metadata = original.with_tags("login", "secure")
        
        assert new_metadata.tags == ("ui", "form", "login", "secure")
        assert original.tags == ("ui", "form")  # original unchanged


class TestContextEnvelope:
    """Test ContextEnvelope core functionality."""

    def test_is_expired(self):
        """Test is_expired correctly identifies expired contexts."""
        # Create a context that should not be expired
        metadata = ContextMetadata()
        payload = VisionContextPayload(
            window_type="browser",
            window_id="win123",
            space_id="space1",
            snapshot_id="snap456",
            summary="test"
        )
        envelope = ContextEnvelope(metadata, payload, ttl_seconds=60)
        
        # Should not be expired initially
        assert not envelope.is_expired()
        
        # Mock datetime to simulate time passing
        future_time = datetime.utcnow() + timedelta(seconds=61)
        assert envelope.is_expired(now=future_time)

    def test_is_valid(self):
        """Test is_valid correctly identifies valid contexts."""
        metadata = ContextMetadata()
        payload = VisionContextPayload(
            window_type="browser",
            window_id="win123",
            space_id="space1",
            snapshot_id="snap456",
            summary="test"
        )
        envelope = ContextEnvelope(metadata, payload)
        
        # Should be valid initially
        assert envelope.is_valid()
        
        # Test expired context
        future_time = datetime.utcnow() + timedelta(seconds=121)
        assert not envelope.is_valid(now=future_time)
        
        # Test invalidated context
        envelope.invalidate("test reason")
        assert not envelope.is_valid()

    def test_relevance_score(self):
        """Test relevance_score calculation and edge cases."""
        metadata = ContextMetadata(priority=ContextPriority.HIGH)
        payload = VisionContextPayload(
            window_type="browser",
            window_id="win123",
            space_id="space1",
            snapshot_id="snap456",
            summary="test"
        )
        envelope = ContextEnvelope(metadata, payload)
        
        # Should return a score between 0.0 and 1.0
        score = envelope.relevance_score()
        assert 0.0 <= score <= 1.0
        
        # Test expired context returns 0.0
        future_time = datetime.utcnow() + timedelta(seconds=121)
        score = envelope.relevance_score(now=future_time)
        assert score == 0.0
        
        # Test access count affects score
        envelope.access()
        score_after_access = envelope.relevance_score()
        assert 0.0 <= score_after_access <= 1.0

    def test_access(self):
        """Test access tracking functionality."""
        metadata = ContextMetadata()
        payload = VisionContextPayload(
            window_type="browser",
            window_id="win123",
            space_id="space1",
            snapshot_id="snap456",
            summary="test"
        )
        envelope = ContextEnvelope(metadata, payload)
        
        assert envelope.state == ContextState.PENDING
        assert envelope.access_count == 0
        
        envelope.access()
        
        assert envelope.state == ContextState.ACTIVE
        assert envelope.access_count == 1
        assert envelope.last_accessed is not None

    def test_consume(self):
        """Test consume functionality."""
        metadata = ContextMetadata()
        payload = VisionContextPayload(
            window_type="browser",
            window_id="win123",
            space_id="space1",
            snapshot_id="snap456",
            summary="test"
        )
        envelope = ContextEnvelope(metadata, payload)
        
        assert envelope.state == ContextState.PENDING
        assert envelope.access_count == 0
        
        envelope.consume()
        
        assert envelope.state == ContextState.CONSUMED
        assert envelope.access_count == 1
        assert envelope.last_accessed is not None

    def test_invalidate(self):
        """Test invalidate functionality."""
        metadata = ContextMetadata()
        payload = VisionContextPayload(
            window_type="browser",
            window_id="win123",
            space_id="space1",
            snapshot_id="snap456",
            summary="test"
        )
        envelope = ContextEnvelope(metadata, payload)
        
        assert envelope.state == ContextState.PENDING
        
        envelope.invalidate("test reason")
        
        assert envelope.state == ContextState.INVALIDATED
        assert envelope.constraints["invalidation_reason"] == "test reason"

    def test_matches_constraint(self):
        """Test constraint matching functionality."""
        metadata = ContextMetadata()
        payload = VisionContextPayload(
            window_type="browser",
            window_id="win123",
            space_id="space1",
            snapshot_id="snap456",
            summary="test"
        )
        envelope = ContextEnvelope(metadata, payload)
        
        # Set a constraint
        envelope.constraints["source"] = "test_source"
        
        assert envelope.matches_constraint("source", "test_source")
        assert not envelope.matches_constraint("source", "different_source")
        assert not envelope.matches_constraint("nonexistent", "value")

    def test_to_dict(self):
        """Test serialization to dictionary."""
        metadata = ContextMetadata(
            category=ContextCategory.VISION,
            priority=ContextPriority.HIGH,
            source="test_source",
            tags=("ui", "form")
        )
        payload = VisionContextPayload(
            window_type="browser",
            window_id="win123",
            space_id="space1",
            snapshot_id="snap456",
            summary="test"
        )
        envelope = ContextEnvelope(metadata, payload)
        
        data = envelope.to_dict()
        
        assert "metadata" in data
        assert "payload" in data
        assert "state" in data
        assert "ttl_seconds" in data
        assert "decay_rate" in data
        assert "access_count" in data
        assert "last_accessed" in data
        assert "constraints" in data
        
        # Check metadata values
        assert data["metadata"]["category"] == "VISION"
        assert data["metadata"]["priority"] == "HIGH"
        assert data["metadata"]["source"] == "test_source"
        assert data["metadata"]["tags"] == ["ui", "form"]


class TestVisionContextPayload:
    """Test VisionContextPayload functionality."""

    def test_to_dict(self):
        """Test serialization of vision payload to dictionary."""
        payload = VisionContextPayload(
            window_type="browser",
            window_id="win123",
            space_id="space1",
            snapshot_id="snap456",
            summary="test summary",
            ocr_text="ocr text here",
            detected_elements=[{"type": "button", "text": "Submit"}],
            analysis_metadata={"confidence": 0.9}
        )
        
        data = payload.to_dict()
        
        assert "window_type" in data
        assert "window_id" in data
        assert "space_id" in data
        assert "snapshot_id" in data
        assert "summary" in data
        assert "ocr_text" in data
        assert "detected_elements" in data
        assert "analysis_metadata" in data
        
        assert data["window_type"] == "browser"
        assert data["summary"] == "test summary"
        assert data["ocr_text"] == "ocr text here"
        assert data["detected_elements"] == [{"type": "button", "text": "Submit"}]
        assert data["analysis_metadata"] == {"confidence": 0.9}

    def test_from_dict(self):
        """Test deserialization from dictionary."""
        data = {
            "window_type": "browser",
            "window_id": "win123",
            "space_id": "space1",
            "snapshot_id": "snap456",
            "summary": "test summary",
            "ocr_text": "ocr text here",
            "detected_elements": [{"type": "button", "text": "Submit"}],
            "analysis_metadata": {"confidence": 0.9}
        }
        
        payload = VisionContextPayload.from_dict(data)
        
        assert payload.window_type == "browser"
        assert payload.summary == "test summary"
        assert payload.ocr_text == "ocr text here"
        assert payload.detected_elements == [{"type": "button", "text": "Submit"}]
        assert payload.analysis_metadata == {"confidence": 0.9}


class TestInteractionContextPayload:
    """Test InteractionContextPayload functionality."""

