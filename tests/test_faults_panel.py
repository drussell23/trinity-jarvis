# [Ouroboros] Modified by Ouroboros (op=op-01a16ae7-) at 2026-10-23 22:37 UTC
# Reason: `backend/core/tui/faults_panel.py` has no corresponding test module. CREATE `tests/test_faults_panel.py` containing focu

from __future__ import annotations
import pytest
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, List
from backend.core.tui.faults_panel import FaultEntry, FaultsData
from backend.core.telemetry_contract import TelemetryEnvelope


def test_import_smoke() -> None:
    """Verify the module can be imported and basic classes are accessible."""
    assert FaultEntry
    assert FaultsData


def test_fault_entry_creation() -> None:
    """Test that FaultEntry can be created with all required fields."""
    entry = FaultEntry(
        event_id="event-123",
        fault_class="NetworkError",
        component="database",
        message="Connection timeout",
        recovery_policy="retry",
        terminal=False,
        timestamp=1609459200.0,
    )
    assert entry.event_id == "event-123"
    assert entry.fault_class == "NetworkError"
    assert entry.component == "database"
    assert entry.message == "Connection timeout"
    assert entry.recovery_policy == "retry"
    assert not entry.terminal
    assert entry.timestamp == 1609459200.0
    assert not entry.resolved
    assert entry.resolution == ""
    assert entry.duration_ms == 0.0


def test_faults_data_init() -> None:
    """Test that FaultsData initializes correctly."""
    data = FaultsData()
    assert data.active_faults == []
    assert isinstance(data.resolved_faults, deque)
    assert data.resolved_faults.maxlen == 20


def test_update_with_fault_raised() -> None:
    """Test updating with a fault.raised envelope adds to active faults."""
    data = FaultsData()
    envelope = TelemetryEnvelope.create(
        event_schema="fault.raised@1.0.0",
        source="test-component",
        trace_id="trace-123",
        span_id="span-456",
        partition_key="partition-789",
        payload={
            "fault_class": "NetworkError",
            "component": "database",
            "message": "Connection timeout",
            "recovery_policy": "retry",
            "terminal": False,
        }
    )
    data.update(envelope)
    assert len(data.active_faults) == 1
    entry = data.active_faults[0]
    assert entry.event_id == envelope.event_id
    assert entry.fault_class == "NetworkError"
    assert entry.component == "database"
    assert entry.message == "Connection timeout"
    assert entry.recovery_policy == "retry"
    assert not entry.terminal
    assert entry.timestamp == envelope.emitted_at
    assert not entry.resolved


def test_update_with_fault_resolved() -> None:
    """Test updating with a fault.resolved envelope moves fault from active to resolved."""
    data = FaultsData()
    
    # Add a fault first
    raised_envelope = TelemetryEnvelope.create(
        event_schema="fault.raised@1.0.0",
        source="test-component",
        trace_id="trace-123",
        span_id="span-456",
        partition_key="partition-789",
        payload={
            "fault_class": "NetworkError",
            "component": "database",
            "message": "Connection timeout",
            "recovery_policy": "retry",
            "terminal": False,
        }
    )
    data.update(raised_envelope)
    
    # Resolve the fault
    resolved_envelope = TelemetryEnvelope.create(
        event_schema="fault.resolved@1.0.0",
        source="test-component",
        trace_id="trace-123",
        span_id="span-456",
        partition_key="partition-789",
        payload={
            "fault_id": raised_envelope.event_id,
            "resolution": "Retried and succeeded",
            "duration_ms": 5000.0,
        }
    )
    data.update(resolved_envelope)
    
    assert len(data.active_faults) == 0
    assert len(data.resolved_faults) == 1
    entry = data.resolved_faults[0]
    assert entry.event_id == raised_envelope.event_id
    assert entry.resolved
    assert entry.resolution == "Retried and succeeded"
    assert entry.duration_ms == 5000.0


def test_update_with_non_fault_envelope() -> None:
    """Test that updating with a non-fault envelope does nothing."""
    data = FaultsData()
    
    # Add a fault first
    raised_envelope = TelemetryEnvelope.create(
        event_schema="fault.raised@1.0.0",
        source="test-component",
        trace_id="trace-123",
        span_id="span-456",
        partition_key="partition-789",
        payload={
            "fault_class": "NetworkError",
            "component": "database",
            "message": "Connection timeout",
            "recovery_policy": "retry",
            "terminal": False,
        }
    )
    data.update(raised_envelope)
    
    # Update with a non-fault envelope
    other_envelope = TelemetryEnvelope.create(
        event_schema="lifecycle.transition@1.0.0",
        source="test-component",
        trace_id="trace-123",
        span_id="span-456",
        partition_key="partition-789",
        payload={
            "state": "running",
        }
    )
    data.update(other_envelope)
    
    # Should still have one active fault
    assert len(data.active_faults) == 1


def test_update_with_non_matching_resolution() -> None:
    """Test that resolving a non-existent fault does nothing."""
    data = FaultsData()
    
    # Add a fault first
    raised_envelope = TelemetryEnvelope.create(
        event_schema="fault.raised@1.0.0",
        source="test-component",
        trace_id="trace-123",
        span_id="span-456",
        partition_key="partition-789",
        payload={
            "fault_class": "NetworkError",
            "component": "database",
            "message": "Connection timeout",
            "recovery_policy": "retry",
            "terminal": False,
        }
    )
    data.update(raised_envelope)
    
    # Try to resolve with a non-matching fault_id
    resolved_envelope = TelemetryEnvelope.create(
        event_schema="fault.resolved@1.0.0",
        source="test-component",
        trace_id="trace-123",
        span_id="span-456",
        partition_key="partition-789",
        payload={
            "fault_id": "non-existent-id",
            "resolution": "Retried and succeeded",
            "duration_ms": 5000.0,
        }
    )
    data.update(resolved_envelope)
    
    # Should still have one active fault
    assert len(data.active_faults) == 1
    assert len(data.resolved_faults) == 0