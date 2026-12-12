# [Ouroboros] Modified by Ouroboros (op=op-01a16adf-) at 2026-10-23 22:28 UTC
# Reason: `backend/core/tui/agents_panel.py` has no corresponding test module. CREATE `tests/test_agents_panel.py` containing focu

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock

from backend.core.tui.agents_panel import AgentEntry, AgentsData
from backend.core.telemetry_contract import TelemetryEnvelope


def test_import_smoke_test():
    """Ensure the module can be imported without errors."""
    assert AgentEntry
    assert AgentsData


def test_agents_data_update_graph_state():
    """Test updating with a scheduler.graph_state envelope."""
    data = AgentsData()
    envelope = TelemetryEnvelope.create(
        event_schema="scheduler.graph_state@1.0.0",
        source="test",
        trace_id="trace-1",
        span_id="span-1",
        partition_key="partition-1",
        payload={
            "total_agents": 5,
            "initialized": 3,
            "failed": 1,
            "agent_names": ["agent-a", "agent-b"],
        },
    )
    data.update(envelope)
    assert data.total_agents == 5
    assert data.initialized == 3
    assert data.failed == 1
    assert "agent-a" in data.agents
    assert "agent-b" in data.agents
    assert data.agents["agent-a"].state == "idle"
    assert data.agents["agent-b"].state == "idle"


def test_agents_data_update_unit_state():
    """Test updating with a scheduler.unit_state envelope."""
    data = AgentsData()
    # First, add an agent via graph state
    graph_envelope = TelemetryEnvelope.create(
        event_schema="scheduler.graph_state@1.0.0",
        source="test",
        trace_id="trace-1",
        span_id="span-1",
        partition_key="partition-1",
        payload={
            "total_agents": 1,
            "initialized": 1,
            "failed": 0,
            "agent_names": ["agent-x"],
        },
    )
    data.update(graph_envelope)

    # Then update the agent's state via unit state
    unit_envelope = TelemetryEnvelope.create(
        event_schema="scheduler.unit_state@1.0.0",
        source="test",
        trace_id="trace-1",
        span_id="span-1",
        partition_key="partition-1",
        payload={
            "agent_name": "agent-x",
            "state": "running",
            "tasks_completed": 10,
        },
    )
    data.update(unit_envelope)

    assert data.agents["agent-x"].state == "running"
    assert data.agents["agent-x"].tasks_completed == 10


def test_agents_data_update_unit_state_nonexistent_agent():
    """Test updating unit state for an agent not in the graph."""
    data = AgentsData()
    unit_envelope = TelemetryEnvelope.create(
        event_schema="scheduler.unit_state@1.0.0",
        source="test",
        trace_id="trace-1",
        span_id="span-1",
        partition_key="partition-1",
        payload={
            "agent_name": "nonexistent-agent",
            "state": "running",
            "tasks_completed": 5,
        },
    )
    data.update(unit_envelope)
    # Should not crash and should not add the agent
    assert "nonexistent-agent" not in data.agents


def test_agents_data_update_non_scheduler_schema():
    """Test that non-scheduler schemas are ignored."""
    data = AgentsData()
    envelope = TelemetryEnvelope.create(
        event_schema="some.other.schema@1.0.0",
        source="test",
        trace_id="trace-1",
        span_id="span-1",
        partition_key="partition-1",
        payload={
            "some_field": "some_value",
        },
    )
    data.update(envelope)
    # Should not change anything
    assert data.total_agents == 0
    assert data.initialized == 0
    assert data.failed == 0
    assert len(data.agents) == 0


def test_agents_data_update_with_missing_fields():
    """Test updating with missing fields in payload."""
    data = AgentsData()
    envelope = TelemetryEnvelope.create(
        event_schema="scheduler.graph_state@1.0.0",
        source="test",
        trace_id="trace-1",
        span_id="span-1",
        partition_key="partition-1",
        payload={
            "total_agents": 2,
            # Missing initialized, failed, agent_names
        },
    )
    data.update(envelope)
    assert data.total_agents == 2
    assert data.initialized == 0  # default value
    assert data.failed == 0  # default value
    assert len(data.agents) == 0  # no agent names provided
