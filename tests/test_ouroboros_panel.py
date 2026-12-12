# [Ouroboros] Modified by Ouroboros (op=op-01a16af4-) at 2026-10-23 22:52 UTC
# Reason: `backend/core/tui/ouroboros_panel.py` has no corresponding test module. CREATE `tests/test_ouroboros_panel.py` containin

"""Tests for the Ouroboros TUI panel data layer and formatter.

This module tests:
- Import smoke test
- Public API functions (update, format_ouroboros_display)
- Edge cases in update handler logic
"""
from __future__ import annotations
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, Dict, List, Optional

import pytest

from backend.core.tui.ouroboros_panel import (
    RemEpochEntry,
    SagaEntry,
    FindingEntry,
    OuroborosData,
    format_ouroboros_display,
)
from backend.core.telemetry_contract import TelemetryEnvelope

def test_import_smoke() -> None:
    """Verify the module can be imported and basic classes are accessible."""
    assert RemEpochEntry
    assert SagaEntry
    assert FindingEntry
    assert OuroborosData
    assert format_ouroboros_display


class TestOuroborosDataUpdate:
    """Test the update method of OuroborosData with various telemetry events."""

    def test_update_non_ouroboros_event(self) -> None:
        """Non-ouroboros events should be ignored."""
        data = OuroborosData()
        envelope = TelemetryEnvelope.create(
            event_schema="lifecycle.transition@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={"status": "running"}
        )
        data.update(envelope)
        # State should remain unchanged
        assert data.rem_state == "IDLE_WATCH"
        assert data.total_epochs == 0

    def test_update_rem_epoch_start(self) -> None:
        """Test handling of rem.epoch_start event."""
        data = OuroborosData()
        envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.rem.epoch_start@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={"epoch_id": 42}
        )
        data.update(envelope)
        assert data.rem_state == "EXPLORING"
        assert data.current_epoch_id == 42

    def test_update_rem_epoch_complete(self) -> None:
        """Test handling of rem.epoch_complete event."""
        data = OuroborosData()
        envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.rem.epoch_complete@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={
                "epoch_id": 42,
                "findings_count": 5,
                "envelopes_submitted": 3,
                "duration_s": 10.5
            }
        )
        data.update(envelope)
        assert data.rem_state == "COOLDOWN"
        assert data.total_epochs == 1
        assert data.total_findings == 5
        assert data.total_envelopes == 3
        assert data.last_epoch is not None
        assert data.last_epoch.epoch_id == 42
        assert data.last_epoch.findings_count == 5
        assert data.last_epoch.envelopes_submitted == 3
        assert data.last_epoch.duration_s == 10.5

    def test_update_rem_idle_watch(self) -> None:
        """Test handling of rem.idle_watch event."""
        data = OuroborosData()
        data.rem_state = "EXPLORING"  # Set to non-default state
        envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.rem.idle_watch@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={}
        )
        data.update(envelope)
        assert data.rem_state == "IDLE_WATCH"

    def test_update_finding(self) -> None:
        """Test handling of finding event."""
        data = OuroborosData()
        envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.finding@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={
                "description": "A test finding",
                "category": "dead_code",
                "source": "oracle"
            }
        )
        data.update(envelope)
        assert len(data.recent_findings) == 1
        finding = data.recent_findings[0]
        assert finding.description == "A test finding"
        assert finding.category == "dead_code"
        assert finding.source == "oracle"

    def test_update_synthesis_complete(self) -> None:
        """Test handling of synthesis.complete event."""
        data = OuroborosData()
        envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.synthesis.complete@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={"hypothesis_count": 7}
        )
        data.update(envelope)
        assert data.synthesis_hypothesis_count == 7
        assert data.synthesis_last_run > 0  # Should be set to current time

    def test_update_saga_started(self) -> None:
        """Test handling of saga.started event."""
        data = OuroborosData()
        envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.saga.started@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={
                "saga_id": "test-saga-123",
                "title": "Test Saga Title",
                "step_count": 10
            }
        )
        data.update(envelope)
        assert "test-saga-123" in data.active_sagas
        saga = data.active_sagas["test-saga-123"]
        assert saga.saga_id == "test-saga-123"
        assert saga.title == "Test Saga Title"
        assert saga.phase == "running"
        assert saga.total_steps == 10

    def test_update_saga_complete(self) -> None:
        """Test handling of saga.complete event."""
        data = OuroborosData()
        # First add a saga to active list
        start_envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.saga.started@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={
                "saga_id": "test-saga-123",
                "title": "Test Saga Title",
                "step_count": 5
            }
        )
        data.update(start_envelope)
        
        # Then complete it
        end_envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.saga.complete@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={"saga_id": "test-saga-123"}
        )
        data.update(end_envelope)
        
        assert "test-saga-123" not in data.active_sagas
        assert len(data.recent_sagas) == 1
        saga = data.recent_sagas[0]
        assert saga.saga_id == "test-saga-123"
        assert saga.phase == "complete"
        assert data.total_prs == 1

    def test_update_saga_aborted(self) -> None:
        """Test handling of saga.aborted event."""
        data = OuroborosData()
        # First add a saga to active list
        start_envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.saga.started@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={
                "saga_id": "test-saga-456",
                "title": "Test Saga Title",
                "step_count": 5
            }
        )
        data.update(start_envelope)
        
        # Then abort it
        abort_envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.saga.aborted@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={"saga_id": "test-saga-456"}
        )
        data.update(abort_envelope)
        
        assert "test-saga-456" not in data.active_sagas
        assert len(data.recent_sagas) == 1
        saga = data.recent_sagas[0]
        assert saga.saga_id == "test-saga-456"
        assert saga.phase == "aborted"

    def test_update_vital(self) -> None:
        """Test handling of vital event."""
        data = OuroborosData()
        envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.vital@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={"status": "fail"}
        )
        data.update(envelope)
        assert data.vital_status == "fail"

    def test_update_spinal(self) -> None:
        """Test handling of spinal event."""
        data = OuroborosData()
        envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.spinal@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={"status": "disconnected"}
        )
        data.update(envelope)
        assert data.spinal_status == "disconnected"

    def test_update_roadmap_snapshot(self) -> None:
        """Test handling of roadmap.snapshot event."""
        data = OuroborosData()
        envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.roadmap.snapshot@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={"version": 2, "fragment_count": 15}
        )
        data.update(envelope)
        assert data.roadmap_snapshot_version == 2
        assert data.roadmap_fragment_count == 15

    def test_update_patch_applied(self) -> None:
        """Test handling of patch_applied event."""
        data = OuroborosData()
        data.total_prs = 5
        envelope = TelemetryEnvelope.create(
            event_schema="ouroboros.patch_applied@1.0.0",
            source="test",
            trace_id="test-trace",
            span_id="test-span",
            partition_key="test-key",
            payload={}
        )
        data.update(envelope)
        assert data.total_prs == 6


class TestFormatOuroborosDisplay:
    """Test the format_ouroboros_display function."""

    def test_format_empty_data(self) -> None:
        """Test formatting with empty data."""
        data = OuroborosData()
        result = format_ouroboros_display(data)
        assert "OUROBOROS" in result
        assert "IDLE_WATCH" in result

    def test_format_with_recent_findings(self) -> None:
        """Test formatting with recent findings."""
        data = OuroborosData()
        # Add a finding
        finding = FindingEntry(
            description="Test finding",
            category="dead_code",
            source="oracle"
        )
        data.recent_findings.append(finding)
        
        result = format_ouroboros_display(data)
        assert "Recent Findings" in result
        assert "Test finding" in result
        assert "[red]*[/] Test finding" in result
