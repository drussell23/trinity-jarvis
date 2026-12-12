# [Ouroboros] Modified by Ouroboros (op=op-01a135a9-) at 2026-10-13 14:36 UTC
# Reason: [auto] uncovered_module: test_experience_schema.py  `backend/schemas/experience_schema.py` has no corresponding test mod

import pytest
from datetime import datetime, timezone
from typing import Any, Dict, List
from unittest.mock import patch

# Import the module under test
from backend.schemas.experience_schema import (
    ExperienceType,
    ExperienceOutcome,
    ExperienceSource,
    ExperienceEvent,
    ExperienceBatch,
    from_telemetry_emitter_format,
    from_telemetry_hook_format,
    from_trinity_receiver_format,
    from_raw_dict,
)


class TestExperienceSchema:
    """Test Experience Schema functionality."""

    def test_experience_event_creation(self):
        """Test basic experience event creation."""
        event = ExperienceEvent(
            event_id="test-event-123",
            event_type=ExperienceType.INTERACTION,
            source=ExperienceSource.JARVIS_BODY,
            timestamp="2023-01-01T00:00:00Z",
            user_input="Hello world",
            assistant_output="Hi there!",
            outcome=ExperienceOutcome.SUCCESS,
            confidence=0.95,
        )

        assert event.event_id == "test-event-123"
        assert event.event_type == ExperienceType.INTERACTION
        assert event.source == ExperienceSource.JARVIS_BODY
        assert event.timestamp == "2023-01-01T00:00:00Z"
        assert event.user_input == "Hello world"
        assert event.assistant_output == "Hi there!"
        assert event.outcome == ExperienceOutcome.SUCCESS
        assert event.confidence == 0.95

    def test_experience_event_defaults(self):
        """Test experience event with default values."""
        event = ExperienceEvent()

        assert event.event_id is not None  # Should be auto-generated
        assert event.schema_version == "1.0"
        assert event.event_type == ExperienceType.INTERACTION
        assert event.source == ExperienceSource.JARVIS_BODY
        assert event.timestamp is not None  # Should be auto-generated
        assert event.user_input == ""
        assert event.assistant_output == ""
        assert event.outcome == ExperienceOutcome.UNKNOWN
        assert event.confidence == 1.0

    def test_experience_event_to_reactor_core_format(self):
        """Test conversion to Reactor Core format."""
        event = ExperienceEvent(
            event_id="test-event-123",
            event_type=ExperienceType.INTERACTION,
            source=ExperienceSource.JARVIS_BODY,
            timestamp="2023-01-01T00:00:00Z",
            user_input="Hello world",
            assistant_output="Hi there!",
            system_context="System prompt here",
            outcome=ExperienceOutcome.SUCCESS,
            confidence=0.95,
            model_id="test-model-123",
            latency_ms=100.0,
            tokens_used=50,
            session_id="session-456",
            task_type="test-task",
            complexity_level="SIMPLE",
            metadata={"custom": "value"},
        )

        result = event.to_reactor_core_format()

        assert result["event_id"] == "test-event-123"
        assert result["user_input"] == "Hello world"
        assert result["assistant_output"] == "Hi there!"
        assert result["system_context"] == "System prompt here"
        assert result["confidence"] == 0.95
        assert result["timestamp"] == "2023-01-01T00:00:00Z"
        assert result["session_id"] == "session-456"
        assert result["metadata"]["model_id"] == "test-model-123"
        assert result["metadata"]["task_type"] == "test-task"
        assert result["metadata"]["complexity_level"] == "SIMPLE"

    def test_experience_event_to_training_pair_format(self):
        """Test conversion to training pair format."""
        event = ExperienceEvent(
            event_id="test-event-123",
            event_type=ExperienceType.INTERACTION,
            source=ExperienceSource.JARVIS_BODY,
            timestamp="2023-01-01T00:00:00Z",
            user_input="Hello world",
            assistant_output="Hi there!",
            system_context="System prompt here",
            outcome=ExperienceOutcome.SUCCESS,
            confidence=0.95,
            model_id="test-model-123",
            latency_ms=100.0,
            tokens_used=50,
        )

        result = event.to_training_pair_format()

        assert len(result["messages"]) == 3  # system, user, assistant
        assert result["messages"][0]["role"] == "system"
        assert result["messages"][0]["content"] == "System prompt here"
        assert result["messages"][1]["role"] == "user"
        assert result["messages"][1]["content"] == "Hello world"
        assert result["messages"][2]["role"] == "assistant"
        assert result["messages"][2]["content"] == "Hi there!"

        assert result["metadata"]["event_id"] == "test-event-123"
        assert result["metadata"]["model_id"] == "test-model-123"
        assert result["metadata"]["task_type"] is None  # Not set
        assert result["metadata"]["confidence"] == 0.95
        assert result["metadata"]["outcome"] == ExperienceOutcome.SUCCESS
        assert result["metadata"]["latency_ms"] == 100.0
        assert result["metadata"]["timestamp"] == "2023-01-01T00:00:00Z"

    def test_experience_event_to_dpo_candidate(self):
        """Test conversion to DPO candidate format."""
        event = ExperienceEvent(
            event_id="test-event-123",
            event_type=ExperienceType.INTERACTION,
            source=ExperienceSource.JARVIS_BODY,
            timestamp="2023-01-01T00:00:00Z",
            user_input="Hello world",
            assistant_output="Hi there!",
            outcome=ExperienceOutcome.SUCCESS,
            confidence=0.95,
            model_id="test-model-123",
            latency_ms=100.0,
        )

        result = event.to_dpo_candidate()

        assert result["prompt"] == "Hello world"
        assert result["response"] == "Hi there!"
        assert result["model_id"] == "test-model-123"
        assert result["confidence"] == 0.95
        assert result["outcome"] == ExperienceOutcome.SUCCESS
        assert result["latency_ms"] == 100.0
        assert result["timestamp"] == "2023-01-01T00:00:00Z"
        assert result["event_id"] == "test-event-123"

    def test_experience_batch_creation(self):
        """Test experience batch creation."""
        event1 = ExperienceEvent(event_id="event-1")
        event2 = ExperienceEvent(event_id="event-2")

        batch = ExperienceBatch(
            events=[event1, event2],
            source=ExperienceSource.JARVIS_PRIME,
            batch_id="test-batch-123",
        )

        assert len(batch.events) == 2
        assert batch.source == ExperienceSource.JARVIS_PRIME
        assert batch.batch_id == "test-batch-123"
        assert batch.schema_version == "1.0"

    def test_from_telemetry_emitter_format(self):
        """Test adapter from TelemetryEmitter format."""
        event_data = {
            "event_id": "test-event-123",
            "event_type": "interaction",
            "timestamp": 1672531200.0,
            "data": {
                "user_input": "Hello world",
                "response": "Hi there!",
                "success": True,
                "confidence": 0.95,
                "metadata": {
                    "model_id": "test-model-123",
                    "task_type": "test-task",
                    "complexity_level": "SIMPLE"
                },
                "latency_ms": 100.0,
                "session_id": "session-456"
            },
            "source": "jarvis_agent",
            "retry_count": 2
        }

        event = from_telemetry_emitter_format(event_data)

        assert event.event_id == "test-event-123"
        assert event.user_input == "Hello world"
        assert event.assistant_output == "Hi there!"
        assert event.outcome == ExperienceOutcome.SUCCESS
        assert event.confidence == 0.95
        assert event.model_id == "test-model-123"
        assert event.latency_ms == 100.0
        assert event.session_id == "session-456"
        assert event.task_type == "test-task"
        assert event.complexity_level == "SIMPLE"
        assert event.retry_count == 2

    def test_from_telemetry_emitter_format_with_invalid_timestamp(self):
        """Test adapter with invalid timestamp."""
        event_data = {
            "event_id": "test-event-123",
            "event_type": "interaction",
            "timestamp": "invalid-timestamp",
            "data": {
                "user_input": "Hello world",
                "response": "Hi there!"
            }
        }

        event = from_telemetry_emitter_format(event_data)

        # Should fallback to current timestamp
        assert event.event_id == "test-event-123"
        assert event.user_input == "Hello world"
        assert event.assistant_output == "Hi there!"
        assert event.timestamp is not None  # Should be auto-generated

    def test_from_telemetry_hook_format(self):
        """Test adapter from TelemetryHook format."""
        record_data = {
            "id": "test-event-123",
            "messages": [
                {"role": "user", "content": "Hello world"},
                {"role": "assistant", "content": "Hi there!"},
                {"role": "system", "content": "System prompt here"}
            ],
            "metadata": {
                "success": False,
                "confidence": 0.85,
                "complexity": 0.7,
                "model_version": "test-model-123",
                "task_type": "test-task"
            },
            "timestamp": "2023-01-01T00:00:00Z",
            "latency_ms": 150.0
        }

        event = from_telemetry_hook_format(record_data)

        assert event.event_id == "test-event-123"
        assert event.user_input == "Hello world"
        assert event.assistant_output == "Hi there!"
        assert event.system_context == "System prompt here"
        assert event.outcome == ExperienceOutcome.FAILURE
        assert event.confidence == 0.85  # From metadata
        assert event.model_id == "test-model-123"
        assert event.latency_ms == 150.0
        assert event.task_type == "test-task"

    def test_from_trinity_receiver_format(self):
        """Test adapter from Trinity receiver format."""
        event_data = {
            "event_id": "test-event-123",
            "timestamp": "2023-01-01T00:00:00Z",
            "payload": {
                "experiences": [
                    {
                        "user_input": "Hello world",
                        "assistant_output": "Hi there!",
                        "confidence": 0.95,
                        "feedback_type": "explicit"
                    }
                ]
            }
        }

        events = from_trinity_receiver_format(event_data)

        assert len(events) == 1
        assert events[0].user_input == "Hello world"
        assert events[0].assistant_output == "Hi there!"
        assert events[0].confidence == 0.95

    def test_from_raw_dict(self):
        """Test best-effort adapter from raw dict."""
        data = {
            "user_input": "Hello world",
            "assistant_output": "Hi there!",
            "model_id": "test-model-123",
            "confidence": 0.95,
            "timestamp": "2023-01-01T00:00:00Z"
        }

        event = from_raw_dict(data)

        assert event.user_input == "Hello world"
        assert event.assistant_output == "Hi there!"
        assert event.model_id == "test-model-123"
        assert event.confidence == 0.95
        assert event.timestamp == "2023-01-01T00:00:00Z"

    def test_from_raw_dict_with_legacy_fields(self):
        """Test adapter with legacy field names."""
        data = {
            "input": "Hello world",
            "response": "Hi there!",
            "model": "test-model-123"
        }

        event = from_raw_dict(data)

        assert event.user_input == "Hello world"
        assert event.assistant_output == "Hi there!"
        assert event.model_id == "test-model-123"

    def test_from_raw_dict_empty(self):
        """Test adapter with empty dict."""
        data = {}

        event = from_raw_dict(data)

        assert event.user_input == ""
        assert event.assistant_output == ""
        assert event.model_id is None
