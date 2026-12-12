# [Ouroboros] Modified by Ouroboros (op=op-01a16add-) at 2026-10-23 22:25 UTC
# Reason: `backend/core/tui/pipeline_panel.py` has no corresponding test module. CREATE `tests/test_pipeline_panel.py` containing 

from __future__ import annotations
import pytest
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, List

from backend.core.tui.pipeline_panel import CommandTrace, PipelineData
from backend.core.telemetry_contract import TelemetryEnvelope


def test_import_smoke() -> None:
    """Verify the module can be imported and basic classes are accessible."""
    assert CommandTrace
    assert PipelineData


def test_pipeline_data_init() -> None:
    """Test PipelineData initialization with default and custom max_commands."""
    # Test default initialization
    pipeline = PipelineData()
    assert isinstance(pipeline.commands, deque)
    assert pipeline.commands.maxlen == 50
    assert pipeline.total_commands == 0

    # Test custom max_commands
    pipeline = PipelineData(max_commands=100)
    assert pipeline.commands.maxlen == 100
    assert pipeline.total_commands == 0


def test_pipeline_data_update_with_decision_event() -> None:
    """Test PipelineData.update with a valid reasoning.decision event."""
    pipeline = PipelineData(max_commands=5)
    
    # Create a valid telemetry envelope
    envelope = TelemetryEnvelope.create(
        event_schema="reasoning.decision@1.0.0",
        source="test",
        trace_id="trace-123",
        span_id="span-456",
        partition_key="test-partition",
        payload={
            "command": "test command",
            "is_proactive": True,
            "confidence": 0.95,
            "signals": ["signal1", "signal2"],
            "phase": "planning",
            "expanded_intents": ["intent1"],
            "mind_requests": 2,
            "delegations": 1,
            "total_ms": 150.5,
            "success_rate": 0.85,
        }
    )
    
    # Update pipeline
    pipeline.update(envelope)
    
    # Verify the command was added
    assert len(pipeline.commands) == 1
    assert pipeline.total_commands == 1
    
    cmd = pipeline.commands[0]
    assert cmd.trace_id == "trace-123"
    assert cmd.command == "test command"
    assert cmd.is_proactive is True
    assert cmd.confidence == 0.95
    assert cmd.signals == ["signal1", "signal2"]
    assert cmd.phase == "planning"
    assert cmd.expanded_intents == ["intent1"]
    assert cmd.mind_requests == 2
    assert cmd.delegations == 1
    assert cmd.total_ms == 150.5
    assert cmd.success_rate == 0.85


def test_pipeline_data_update_with_non_decision_event() -> None:
    """Test PipelineData.update ignores non-decision events."""
    pipeline = PipelineData()
    
    # Create a non-decision telemetry envelope
    envelope = TelemetryEnvelope.create(
        event_schema="lifecycle.transition@1.0.0",
        source="test",
        trace_id="trace-123",
        span_id="span-456",
        partition_key="test-partition",
        payload={}
    )
    
    # Update pipeline
    pipeline.update(envelope)
    
    # Verify no command was added
    assert len(pipeline.commands) == 0
    assert pipeline.total_commands == 0


def test_pipeline_data_update_with_missing_payload_fields() -> None:
    """Test PipelineData.update handles missing payload fields gracefully."""
    pipeline = PipelineData()
    
    # Create a telemetry envelope with minimal payload
    envelope = TelemetryEnvelope.create(
        event_schema="reasoning.decision@1.0.0",
        source="test",
        trace_id="trace-123",
        span_id="span-456",
        partition_key="test-partition",
        payload={}
    )
    
    # Update pipeline
    pipeline.update(envelope)
    
    # Verify the command was added with defaults
    assert len(pipeline.commands) == 1
    cmd = pipeline.commands[0]
    assert cmd.command == ""
    assert cmd.is_proactive is False
    assert cmd.confidence == 0.0
    assert cmd.signals == []
    assert cmd.phase == ""
    assert cmd.expanded_intents == []
    assert cmd.mind_requests == 0
    assert cmd.delegations == 0
    assert cmd.total_ms == 0.0
    assert cmd.success_rate == 0.0


def test_pipeline_data_update_bounded_deque() -> None:
    """Test that PipelineData respects the bounded deque size."""
    pipeline = PipelineData(max_commands=3)
    
    # Add more commands than max_commands
    for i in range(5):
        envelope = TelemetryEnvelope.create(
            event_schema="reasoning.decision@1.0.0",
            source="test",
            trace_id=f"trace-{i}",
            span_id="span-456",
            partition_key="test-partition",
            payload={"command": f"command-{i}"}
        )
        pipeline.update(envelope)
    
    # Verify only max_commands were kept
    assert len(pipeline.commands) == 3
    assert pipeline.total_commands == 5
    
    # Verify the oldest commands were dropped
    assert pipeline.commands[0].trace_id == "trace-2"
    assert pipeline.commands[1].trace_id == "trace-3"
    assert pipeline.commands[2].trace_id == "trace-4"
