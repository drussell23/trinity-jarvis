# [Ouroboros] Modified by Ouroboros (op=op-01a16ae3-) at 2026-10-23 22:32 UTC
# Reason: `backend/core/tui/bus_consumer.py` has no corresponding test module. CREATE `tests/test_bus_consumer.py` containing focu

from __future__ import annotations
import asyncio
import pytest
from unittest.mock import MagicMock
from backend.core.tui.bus_consumer import StatusBarData, TelemetryBusConsumer
from backend.core.telemetry_contract import TelemetryEnvelope

class TestStatusBarData:
    def test_update_with_lifecycle_transition(self):
        status = StatusBarData()
        envelope = MagicMock(spec=TelemetryEnvelope)
        envelope.event_schema = "lifecycle.transition@1.0.0"
        envelope.payload = {"to_state": "RUNNING"}
        
        status.update(envelope)
        assert status.lifecycle_state == "RUNNING"

    def test_update_with_reasoning_activation(self):
        status = StatusBarData()
        envelope = MagicMock(spec=TelemetryEnvelope)
        envelope.event_schema = "reasoning.activation@1.0.0"
        envelope.payload = {"to_state": "ACTIVE"}
        
        status.update(envelope)
        assert status.gate_state == "ACTIVE"

    def test_update_with_scheduler_graph_state(self):
        status = StatusBarData()
        envelope = MagicMock(spec=TelemetryEnvelope)
        envelope.event_schema = "scheduler.graph_state@1.0.0"
        envelope.payload = {"initialized": 5, "total_agents": 10}
        
        status.update(envelope)
        assert status.agent_count == "5/10"




    def test_to_string(self):
        status = StatusBarData()
        status.lifecycle_state = "RUNNING"
        status.gate_state = "ACTIVE"
        status.agent_count = "5/10"
        status.fault_count = 3
        status.command_count = 7
        status.bus_emitted = 100
        
        result = status.to_string()
        expected = "J-Prime:RUNNING | Gate:ACTIVE | Agents:5/10 | Faults:3 | Cmds:7 | Bus:100"
        assert result == expected

class TestTelemetryBusConsumer:
    def test_init(self):
        pipeline = MagicMock()
        agents = MagicMock()
        system = MagicMock()
        faults = MagicMock()
        status = StatusBarData()
        ouroboros = MagicMock()
        
        consumer = TelemetryBusConsumer(pipeline, agents, system, faults, status, ouroboros)
        
        assert consumer._pipeline == pipeline
        assert consumer._agents == agents
        assert consumer._system == system
        assert consumer._faults == faults
        assert consumer._status == status
        assert consumer._ouroboros == ouroboros





