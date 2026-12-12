# [Ouroboros] Modified by Ouroboros (op=op-01a156e7-) at 2026-10-20 01:44 UTC
# Reason: `backend/memory/experience_types.py` has no corresponding test module. CREATE `tests/test_experience_types.py` containin

from __future__ import annotations
import datetime
import json
from typing import Any, Dict, List, Optional
import pytest
from backend.memory.experience_types import (
    ResponseType,
    OutcomeSignal,
    ToolCategory,
    ToolUsage,
    Outcome,
    PromptContext,
    ExperienceRecord,
    OutcomeUpdate,
    RecorderMetrics,
)

class TestResponseType:
    """ResponseType enum has exactly 5 members."""

    def test_exactly_5_types(self) -> None:
        assert len(ResponseType) == 5

    def test_expected_members(self) -> None:
        expected = {
            "voice",
            "action",
            "both",
            "error",
            "clarification"
        }
        actual = {member.value for member in ResponseType}
        assert actual == expected

class TestOutcomeSignal:
    """OutcomeSignal enum has exactly 6 members."""

    def test_exactly_6_signals(self) -> None:
        assert len(OutcomeSignal) == 6

    def test_expected_members(self) -> None:
        expected = {
            "positive",
            "negative",
            "neutral",
            "implicit_positive",
            "implicit_negative",
            "correction"
        }
        actual = {member.value for member in OutcomeSignal}
        assert actual == expected

class TestToolCategory:
    """ToolCategory enum has exactly 8 members."""

    def test_exactly_8_categories(self) -> None:
        assert len(ToolCategory) == 8

    def test_expected_members(self) -> None:
        expected = {
            "system_control",
            "voice",
            "search",
            "automation",
            "memory",
            "analysis",
            "communication",
            "other"
        }
        actual = {member.value for member in ToolCategory}
        assert actual == expected

class TestToolUsage:
    """ToolUsage dataclass handles tool invocation records."""

    def test_tool_usage_to_dict(self) -> None:
        tool = ToolUsage(
            tool_name="web_search",
            category=ToolCategory.SEARCH,
            parameters={"query": "test"},
            result="search results",
            success=True,
            execution_time_ms=100.0,
            error_message=None
        )
        result = tool.to_dict()
        assert result["tool_name"] == "web_search"
        assert result["category"] == "search"
        assert result["parameters"] == {"query": "test"}
        assert result["result"] == "search results"
        assert result["success"] is True
        assert result["execution_time_ms"] == 100.0
        assert result["error_message"] is None

    def test_tool_usage_sanitize_params(self) -> None:
        tool = ToolUsage(
            tool_name="test",
            parameters={
                "password": "secret",
                "token": "abc123",
                "query": "search"
            }
        )
        result = tool.to_dict()
        assert result["parameters"] == {
            "password": "[REDACTED]",
            "token": "[REDACTED]",
            "query": "search"
        }

    def test_tool_usage_truncate_result(self) -> None:
        tool = ToolUsage(
            tool_name="test",
            result="a" * 600  # Long string > 500 char limit
        )
        result = tool.to_dict()
        assert result["result"] == "a" * 500 + "...[truncated]"


class TestOutcome:
    """Outcome dataclass handles RLHF feedback signals."""

    def test_outcome_to_dict(self) -> None:
        outcome = Outcome(
            signal=OutcomeSignal.POSITIVE,
            feedback_text="Great job!",
            correction=None,
            latency_to_feedback_ms=500.0,
            context={"source": "user"}
        )
        result = outcome.to_dict()
        assert result["signal"] == "positive"
        assert result["feedback_text"] == "Great job!"
        assert result["correction"] is None
        assert result["latency_to_feedback_ms"] == 500.0
        assert result["context"] == {"source": "user"}


class TestPromptContext:
    """PromptContext dataclass handles user interaction context."""

    def test_prompt_context_to_dict(self) -> None:
        context = PromptContext(
            active_app="browser",
            active_window_title="Google Search",
            screen_locked=False,
            time_of_day="morning",
            day_of_week="monday",
            previous_interactions=3,
            session_duration_seconds=120.5,
            network_type="home",
            device_state="active",
            extra={"custom": "data"}
        )
        result = context.to_dict()
        assert result["active_app"] == "browser"
        assert result["active_window_title"] == "Google Search"
        assert result["screen_locked"] is False
        assert result["time_of_day"] == "morning"
        assert result["day_of_week"] == "monday"
        assert result["previous_interactions"] == 3
        assert result["session_duration_seconds"] == 120.5
        assert result["network_type"] == "home"
        assert result["device_state"] == "active"
        assert result["extra"] == {"custom": "data"}


class TestExperienceRecord:
    """ExperienceRecord dataclass handles complete interaction records."""

    def test_experience_record_to_dict(self) -> None:
        record = ExperienceRecord(
            record_id="test-id",
            session_id="session-123",
            timestamp=datetime.datetime(2023, 1, 1, 12, 0, 0),
            user_prompt="Hello world",
            prompt_context=PromptContext(active_app="browser"),
            agent_response="Hi there!",
            response_type=ResponseType.BOTH,
            confidence=0.95,
            tools_used=[ToolUsage(tool_name="web_search")],
            reasoning_trace=["Step 1", "Step 2"],
            execution_time_ms=200.0,
            model_name="gpt-4",
            token_count=150,
            outcome=Outcome(signal=OutcomeSignal.POSITIVE),
            outcome_timestamp=datetime.datetime(2023, 1, 1, 12, 0, 30),
            metadata={"source": "test"}
        )
        result = record.to_dict()
        assert result["record_id"] == "test-id"
        assert result["session_id"] == "session-123"
        assert result["timestamp"] == "2023-01-01T12:00:00"
        assert result["user_prompt"] == "Hello world"
        assert result["agent_response"] == "Hi there!"
        assert result["response_type"] == "both"
        assert result["confidence"] == 0.95
        assert len(result["tools_used"]) == 1
        assert result["reasoning_trace"] == ["Step 1", "Step 2"]
        assert result["execution_time_ms"] == 200.0
        assert result["model_name"] == "gpt-4"
        assert result["token_count"] == 150
        assert result["outcome"] is not None
        assert result["outcome_timestamp"] == "2023-01-01T12:00:30"
        assert result["metadata"] == {"source": "test"}

    def test_experience_record_to_jsonl(self) -> None:
        record = ExperienceRecord(
            user_prompt="test prompt",
            agent_response="test response"
        )
        jsonl = record.to_jsonl()
        parsed = json.loads(jsonl)
        assert parsed["user_prompt"] == "test prompt"
        assert parsed["agent_response"] == "test response"

    def test_experience_record_from_dict(self) -> None:
        data = {
            "record_id": "test-id",
            "session_id": "session-123",
            "timestamp": "2023-01-01T12:00:00",
            "user_prompt": "Hello world",
            "prompt_context": {"active_app": "browser"},
            "agent_response": "Hi there!",
            "response_type": "both",
            "confidence": 0.95,
            "tools_used": [{"tool_name": "web_search", "category": "search"}],
            "reasoning_trace": ["Step 1"],
            "execution_time_ms": 200.0,
            "model_name": "gpt-4",
            "token_count": 150,
            "outcome": {"signal": "positive", "feedback_text": "good"},
            "outcome_timestamp": "2023-01-01T12:00:30",
            "metadata": {"source": "test"}
        }
        record = ExperienceRecord.from_dict(data)
        assert record.record_id == "test-id"
        assert record.session_id == "session-123"
        assert record.user_prompt == "Hello world"
        assert record.agent_response == "Hi there!"
        assert record.response_type == ResponseType.BOTH
        assert record.confidence == 0.95
        assert len(record.tools_used) == 1
        assert record.reasoning_trace == ["Step 1"]
        assert record.execution_time_ms == 200.0
        assert record.model_name == "gpt-4"
        assert record.token_count == 150
        assert record.outcome is not None
        assert record.outcome.signal == OutcomeSignal.POSITIVE
        assert record.metadata == {"source": "test"}


class TestOutcomeUpdate:
    """OutcomeUpdate dataclass handles outcome updates."""

    def test_outcome_update_to_jsonl(self) -> None:
        update = OutcomeUpdate(
            record_id="test-id",
            outcome=Outcome(signal=OutcomeSignal.NEGATIVE)
        )
        jsonl = update.to_jsonl()
        parsed = json.loads(jsonl)
        assert parsed["type"] == "outcome_update"
        assert parsed["record_id"] == "test-id"
        assert parsed["outcome"] is not None


class TestRecorderMetrics:
    """RecorderMetrics dataclass handles monitoring metrics."""

    def test_recorder_metrics_to_dict(self) -> None:
        metrics = RecorderMetrics(
            records_queued=10,
            records_written=8,
            records_dropped=2,
            outcomes_linked=5,
            late_outcomes=1,
            avg_write_time_ms=150.5,
            queue_depth=3,
            pending_outcomes_count=2,
            current_file="2023-01-01_experiences.jsonl",
            files_rotated=1,
            write_errors=0,
            last_error=None
        )
        result = metrics.to_dict()
        assert result["records_queued"] == 10
        assert result["records_written"] == 8
        assert result["records_dropped"] == 2
        assert result["outcomes_linked"] == 5
        assert result["late_outcomes"] == 1
        assert result["avg_write_time_ms"] == 150.5
        assert result["queue_depth"] == 3
        assert result["pending_outcomes_count"] == 2
        assert result["current_file"] == "2023-01-01_experiences.jsonl"
        assert result["files_rotated"] == 1
        assert result["write_errors"] == 0
        assert result["last_error"] is None