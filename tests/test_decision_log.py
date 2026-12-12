# [Ouroboros] Modified by Ouroboros (op=op-01a1696f-) at 2026-10-23 15:48 UTC
# Reason: `backend/core/decision_log.py` has no corresponding test module. CREATE `tests/test_decision_log.py` containing focused 

from __future__ import annotations
import os
import pytest
from unittest.mock import patch, MagicMock
from backend.core.decision_log import (
    DecisionLog,
    DecisionRecord,
    get_decision_log,
    record_decision,
    DECISION_VM_TERMINATION,
    DECISION_ROUTING_PROMOTE,
    DECISION_ROUTING_DEMOTE,
    DECISION_MODE_TRANSITION,
)


def test_import_smoke_test():
    """Ensure the module can be imported without errors."""
    assert DecisionLog is not None
    assert DecisionRecord is not None
    assert get_decision_log is not None
    assert record_decision is not None


def test_decision_log_singleton_access():
    """Test that get_instance returns the same instance on subsequent calls."""
    log1 = DecisionLog.get_instance()
    log2 = DecisionLog.get_instance()
    assert log1 is log2


def test_record_decision_functionality():
    """Test basic record functionality and return value."""
    # Clear any existing instance
    DecisionLog._instance = None
    
    log = get_decision_log()
    record = log.record(
        decision_type=DECISION_VM_TERMINATION,
        reason="memory pressure",
        inputs={"pressure": 0.95},
        outcome="terminated",
        component="gcp_vm_manager",
        metadata={"cost": 12.5}
    )
    
    assert isinstance(record, DecisionRecord)
    assert record.decision_type == DECISION_VM_TERMINATION
    assert record.reason == "memory pressure"
    assert record.inputs["pressure"] == 0.95
    assert record.outcome == "terminated"
    assert record.component == "gcp_vm_manager"
    assert record.metadata["cost"] == 12.5
    assert log.size == 1


def test_record_decision_with_envelope():
    """Test recording with a TraceEnvelope."""
    # Clear any existing instance
    DecisionLog._instance = None
    
    mock_envelope = MagicMock()
    mock_envelope.to_dict.return_value = {"trace_id": "test-id"}
    
    log = get_decision_log()
    record = log.record(
        decision_type=DECISION_ROUTING_PROMOTE,
        reason="load balancing",
        inputs={"cpu": 0.75},
        outcome="promoted",
        envelope=mock_envelope
    )
    
    assert record.envelope is mock_envelope
    assert "envelope" in record.to_dict()


def test_query_functionality():
    """Test querying decisions by type and time range."""
    # Clear any existing instance
    DecisionLog._instance = None
    
    log = get_decision_log()
    
    # Record some decisions
    log.record(
        decision_type=DECISION_VM_TERMINATION,
        reason="memory pressure",
        inputs={"pressure": 0.95},
        outcome="terminated"
    )
    
    log.record(
        decision_type=DECISION_ROUTING_PROMOTE,
        reason="load balancing",
        inputs={"cpu": 0.75},
        outcome="promoted"
    )
    
    # Query all decisions
    all_decisions = log.query()
    assert len(all_decisions) == 2
    
    # Query by type
    vm_terminations = log.query(decision_type=DECISION_VM_TERMINATION)
    assert len(vm_terminations) == 1
    assert vm_terminations[0].decision_type == DECISION_VM_TERMINATION
    
    # Query with limit
    limited = log.query(limit=1)
    assert len(limited) == 1


def test_get_counts():
    """Test getting cumulative decision counts."""
    # Clear any existing instance
    DecisionLog._instance = None
    
    log = get_decision_log()
    
    # Record some decisions
    log.record(
        decision_type=DECISION_VM_TERMINATION,
        reason="memory pressure",
        inputs={"pressure": 0.95},
        outcome="terminated"
    )
    
    log.record(
        decision_type=DECISION_ROUTING_PROMOTE,
        reason="load balancing",
        inputs={"cpu": 0.75},
        outcome="promoted"
    )
    
    counts = log.get_counts()
    assert counts[DECISION_VM_TERMINATION] == 1
    assert counts[DECISION_ROUTING_PROMOTE] == 1


def test_get_recent():
    """Test getting recent decisions."""
    # Clear any existing instance
    DecisionLog._instance = None
    
    log = get_decision_log()
    
    # Record some decisions
    for i in range(5):
        log.record(
            decision_type=DECISION_MODE_TRANSITION,
            reason=f"transition {i}",
            inputs={"step": i},
            outcome="completed"
        )
    
    recent = log.get_recent(3)
    assert len(recent) == 3
    # Should be newest first
    assert recent[0].reason == "transition 4"
    assert recent[2].reason == "transition 2"


def test_to_dicts():
    """Test serializing all entries to dicts."""
    # Clear any existing instance
    DecisionLog._instance = None
    
    log = get_decision_log()
    
    # Record a decision
    log.record(
        decision_type=DECISION_ROUTING_DEMOTE,
        reason="performance degradation",
        inputs={"latency": 150},
        outcome="demoted"
    )
    
    dicts = log.to_dicts()
    assert len(dicts) == 1
    assert dicts[0]["decision_type"] == DECISION_ROUTING_DEMOTE
    assert dicts[0]["reason"] == "performance degradation"


def test_flush_to_jsonl_error_handling():
    """Test that flush_to_jsonl handles errors gracefully."""
    # Clear any existing instance
    DecisionLog._instance = None
    
    log = get_decision_log()
    
    # Record a decision
    log.record(
        decision_type=DECISION_VM_TERMINATION,
        reason="memory pressure",
        inputs={"pressure": 0.95},
        outcome="terminated"
    )
    
    # Mock the JSONLWriter to raise an exception
    with patch("backend.core.trace_store.JSONLWriter") as mock_writer:
        mock_writer.side_effect = Exception("Test error")
        result = log.flush_to_jsonl("/some/path")
        assert result == 0


def test_record_decision_module_level_function():
    """Test the module-level record_decision function."""
    # Clear any existing instance
    DecisionLog._instance = None
    
    # Test successful recording
    record = record_decision(
        decision_type=DECISION_VM_TERMINATION,
        reason="memory pressure",
        inputs={"pressure": 0.95},
        outcome="terminated"
    )
    assert record is not None
    
    # Test that it returns None on failure
    with patch("backend.core.decision_log.get_decision_log") as mock_get:
        mock_get.side_effect = Exception("Test error")
        result = record_decision(
            decision_type=DECISION_VM_TERMINATION,
            reason="memory pressure",
            inputs={"pressure": 0.95},
            outcome="terminated"
        )
        assert result is None


def test_edge_case_empty_buffer():
    """Test behavior with empty buffer."""
    # Clear any existing instance
    DecisionLog._instance = None
    
    log = get_decision_log()
    
    # Test all query methods on empty buffer
    assert log.size == 0
    assert len(log.query()) == 0
    assert len(log.get_counts()) == 0
    assert len(log.get_recent(5)) == 0
    assert len(log.to_dicts()) == 0


def test_edge_case_max_entries_limit():
    """Test behavior when buffer reaches max entries."""
    # Clear any existing instance
    DecisionLog._instance = None
    
    # Create a log with small max entries
    log = DecisionLog(max_entries=2)
    
    # Record more entries than the limit
    for i in range(5):
        log.record(
            decision_type=DECISION_MODE_TRANSITION,
            reason=f"transition {i}",
            inputs={"step": i},
            outcome="completed"
        )
    
    # Should only keep the last 2 entries
    assert log.size == 2
    recent = log.get_recent(5)
    assert len(recent) == 2
    assert recent[0].reason == "transition 4"
    assert recent[1].reason == "transition 3"
