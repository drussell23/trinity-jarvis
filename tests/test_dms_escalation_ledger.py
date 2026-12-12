# [Ouroboros] Modified by Ouroboros (op=op-01a169a9-) at 2026-10-23 16:50 UTC
# Reason: `backend/core/dms_escalation_ledger.py` has no corresponding test module. CREATE `tests/test_dms_escalation_ledger.py` c

from __future__ import annotations
import json
from pathlib import Path
from typing import Optional
from unittest.mock import MagicMock, patch
import pytest
from backend.core.dms_escalation_ledger import (
    DmsEscalationLedger,
    EscalationRecord,
    EscalationTier,
    get_dms_escalation_ledger,
)


def test_import_smoke_test():
    """Ensure the module imports without errors."""
    # This test ensures no import-time errors
    assert DmsEscalationLedger is not None
    assert EscalationRecord is not None
    assert EscalationTier is not None
    assert get_dms_escalation_ledger is not None


def test_get_dms_escalation_ledger_singleton():
    """Test that get_dms_escalation_ledger returns the same instance."""
    ledger1 = get_dms_escalation_ledger()
    ledger2 = get_dms_escalation_ledger()
    assert ledger1 is ledger2


def test_reset_escalation_timer():
    """Test reset_escalation_timer updates heartbeat and escalation timers."""
    ledger = DmsEscalationLedger(ledger_path=Path("/tmp/test_ledger.json"))
    
    # Initial state
    assert ledger._records == {}
    
    # Reset timer for a new component
    ledger.reset_escalation_timer("test_component", progress_pct=50.0)
    
    record = ledger._records["test_component"]
    assert record.component == "test_component"
    assert record.last_heartbeat_progress_pct == 50.0
    # Both timers should be set to the same time
    assert record.last_heartbeat_mono == record.last_escalation_mono




def test_should_escalate_with_recent_heartbeat():
    """Test should_escalate returns False when a heartbeat was recently received."""
    ledger = DmsEscalationLedger(
        ledger_path=Path("/tmp/test_ledger.json"), escalation_interval_s=1.0
    )
    
    # Reset timer to current time
    with patch("time.monotonic", return_value=1.0):
        ledger.reset_escalation_timer("test_component")
    
    # Advance time by less than interval
    with patch("time.monotonic", return_value=1.5):
        assert ledger.should_escalate("test_component") is False


def test_record_restart():
    """Test record_restart increments restart count and flushes."""
    ledger = DmsEscalationLedger(ledger_path=Path("/tmp/test_ledger.json"))
    
    # Record a restart
    count = ledger.record_restart("test_component")
    assert count == 1
    
    # Record another restart
    count = ledger.record_restart("test_component")
    assert count == 2
    
    # Check that the record was updated
    assert ledger._records["test_component"].restart_count == 2






def test_reset_all_timers():
    """Test reset_all_timers resets all escalation timers."""
    ledger = DmsEscalationLedger(ledger_path=Path("/tmp/test_ledger.json"))
    
    # Add some components
    ledger.reset_escalation_timer("comp1")
    ledger.reset_escalation_timer("comp2")
    
    # Record some restarts
    ledger.record_restart("comp1")
    
    # Reset all timers
    ledger.reset_all_timers()
    
    # All components should have their timers reset
    for record in ledger._records.values():
        assert record.last_heartbeat_mono == record.last_escalation_mono




def test_load_existing_ledger():
    """Test that ledger loads existing data from disk."""
    test_path = Path("/tmp/test_ledger.json")
    
    # Create a ledger file with some data
    data = {"test_component": {"restart_count": 5}}
    test_path.write_text(json.dumps(data))
    
    try:
        # Load the ledger
        ledger = DmsEscalationLedger(ledger_path=test_path)
        
        # Check that data was loaded
        assert ledger._records["test_component"].restart_count == 5
    finally:
        # Clean up
        if test_path.exists():
            test_path.unlink()


