# [Ouroboros] Modified by Ouroboros (op=op-01a16af0-) at 2026-10-23 22:46 UTC
# [Ouroboros] Modified by Ouroboros (op=op-01a16d53-) at 2026-10-24 09:54 UTC
# Reason: `backend/core/tui/system_panel.py` has no corresponding test module. CREATE `tests/test_system_panel.py` containing focu

# Reason: `backend/core/tui/system_panel.py` has no corresponding test module. CREATE `tests/test_system_panel.py` containing focu

from __future__ import annotations
import pytest
from collections import deque
from dataclasses import dataclass, field
from typing import Deque, List
from backend.core.tui.system_panel import TransitionEntry, SystemData
from backend.core.telemetry_contract import TelemetryEnvelope

pytestmark = pytest.mark.asyncio


def test_import_smoke() -> None:
    """Verify the module can be imported and basic classes are accessible."""
    assert TransitionEntry
    assert SystemData


class TestSystemData:
    def test_init_defaults(self) -> None:
        """Test that SystemData initializes with expected default values."""
        system_data = SystemData()
        assert system_data.lifecycle_state == "UNKNOWN"
        assert system_data.lifecycle_restarts == 0
        assert system_data.gate_state == "DISABLED"
        assert system_data.gate_sequence == 0
        assert system_data.gate_deps == {}
        assert isinstance(system_data.recent_transitions, deque)
        assert system_data.recent_transitions.maxlen == 20

    def test_update_lifecycle_transition(self) -> None:
        """Test updating with a lifecycle.transition envelope."""
        system_data = SystemData()
        envelope = TelemetryEnvelope.create(
            event_schema="lifecycle.transition@1.0.0",
            source="test",
            trace_id="trace-1",
            span_id="span-1",
            partition_key="test-key",
            payload={
                "from_state": "STARTING",
                "to_state": "RUNNING",
                "trigger": "user_initiated",
                "restarts_in_window": 3,
            }
        )
        system_data.update(envelope)
        assert system_data.lifecycle_state == "RUNNING"
        assert system_data.lifecycle_restarts == 3
        assert len(system_data.recent_transitions) == 1
        entry = system_data.recent_transitions[0]
        assert entry.domain == "lifecycle"
        assert entry.from_state == "STARTING"
        assert entry.to_state == "RUNNING"
        assert entry.trigger == "user_initiated"

    def test_update_reasoning_activation(self) -> None:
        """Test updating with a reasoning.activation envelope."""
        system_data = SystemData()
        envelope = TelemetryEnvelope.create(
            event_schema="reasoning.activation@1.0.0",
            source="test",
            trace_id="trace-2",
            span_id="span-2",
            partition_key="test-key",
            payload={
                "from_state": "DISABLED",
                "to_state": "ENABLED",
                "trigger": "system_initiated",
                "gate_sequence": 5,
                "critical_deps": {"dep1": "active", "dep2": "inactive"},
            }
        )
        system_data.update(envelope)
        assert system_data.gate_state == "ENABLED"
        assert system_data.gate_sequence == 5
        assert system_data.gate_deps == {"dep1": "active", "dep2": "inactive"}
        assert len(system_data.recent_transitions) == 1
        entry = system_data.recent_transitions[0]
        assert entry.domain == "gate"
        assert entry.from_state == "DISABLED"
        assert entry.to_state == "ENABLED"
        assert entry.trigger == "system_initiated"

    def test_update_unrelated_schema(self) -> None:
        """Test that unrelated schemas are ignored."""
        system_data = SystemData()
        envelope = TelemetryEnvelope.create(
            event_schema="some.other.schema@1.0.0",
            source="test",
            trace_id="trace-3",
            span_id="span-3",
            partition_key="test-key",
            payload={
                "from_state": "OLD",
                "to_state": "NEW",
            }
        )
        system_data.update(envelope)
        # State should remain unchanged
        assert system_data.lifecycle_state == "UNKNOWN"
        assert system_data.gate_state == "DISABLED"
        assert len(system_data.recent_transitions) == 0

    def test_update_with_missing_payload_fields(self) -> None:
        """Test updating with missing payload fields."""
        system_data = SystemData()
        envelope = TelemetryEnvelope.create(
            event_schema="lifecycle.transition@1.0.0",
            source="test",
            trace_id="trace-4",
            span_id="span-4",
            partition_key="test-key",
            payload={
                "from_state": "STARTING",
                # Missing to_state, restarts_in_window
            }
        )
        system_data.update(envelope)
        assert system_data.lifecycle_state == "UNKNOWN"  # Default value used
        assert system_data.lifecycle_restarts == 0  # Default value used
        assert len(system_data.recent_transitions) == 1
        entry = system_data.recent_transitions[0]
        assert entry.to_state == "?"  # Default fallback
        assert entry.trigger == "?"  # Default fallback
