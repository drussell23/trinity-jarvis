# [Ouroboros] Modified by Ouroboros (op=op-01a16852-) at 2026-10-23 10:36 UTC
# Reason: `backend/core/unified_agi_orchestrator.py` has no corresponding test module. CREATE `tests/test_unified_agi_orchestrator

from __future__ import annotations
import asyncio
import json
import logging
import os
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.core.unified_agi_orchestrator import (
    AGIOrchestratorConfig,
    get_agi_config,
    AGIComponent,
    EventPriority,
    AgentState,
    HealthStatus,
    LearningType,
    AGIEvent,
    EventSubscriber,
    UnifiedEventBus,
    PersistentState,
    PersistentStateManager,
    LearningExperience,
    LearningPipeline,
    AgentInfo,
    AgentRegistry,
    ComponentHealth,
    CrossRepoHealthAggregator,
    UnifiedAGIOrchestrator,
    get_agi_orchestrator,
    start_agi_orchestrator,
    stop_agi_orchestrator,
)


class TestUnifiedAGIOrchestrator:
    def test_import_smoke(self):
        """Verify the module can be imported without errors."""
        assert True  # If we reach here, import succeeded


    def test_get_agi_config_singleton(self):
        """Test that get_agi_config returns the same instance."""
        config1 = get_agi_config()
        config2 = get_agi_config()
        assert config1 is config2

    def test_agi_event_to_dict(self):
        """Test AGIEvent.to_dict() method."""
        event = AGIEvent(
            event_type="test.event",
            source=AGIComponent.ORCHESTRATOR,
            priority=EventPriority.HIGH,
            payload={"key": "value"},
            metadata={"meta": "data"}
        )
        
        result = event.to_dict()
        assert result["event_id"] == event.event_id
        assert result["event_type"] == "test.event"
        assert result["source"] == "orchestrator"
        assert result["priority"] == 1
        assert result["payload"] == {"key": "value"}
        assert result["metadata"] == {"meta": "data"}

    def test_agi_event_from_dict(self):
        """Test AGIEvent.from_dict() method."""
        event_data = {
            "event_id": "test-event-id",
            "event_type": "test.event",
            "timestamp": 1234567890.0,
            "source": "orchestrator",
            "priority": 1,
            "payload": {"key": "value"},
            "metadata": {"meta": "data"}
        }
        
        event = AGIEvent.from_dict(event_data)
        assert event.event_id == "test-event-id"
        assert event.event_type == "test.event"
        assert event.timestamp == 1234567890.0
        assert event.source == AGIComponent.ORCHESTRATOR
        assert event.priority == EventPriority.HIGH
        assert event.payload == {"key": "value"}
        assert event.metadata == {"meta": "data"}

    @pytest.mark.asyncio
    async def test_unified_event_bus_initialize(self):
        """Test UnifiedEventBus initialize method."""
        config = AGIOrchestratorConfig()
        bus = UnifiedEventBus(config)
        
        await bus.initialize()
        assert bus._initialized is True

    @pytest.mark.asyncio
    async def test_unified_event_bus_publish_and_get_events(self):
        """Test publishing and retrieving events."""
        config = AGIOrchestratorConfig()
        bus = UnifiedEventBus(config)
        
        await bus.initialize()
        
        # Publish an event
        event = AGIEvent(event_type="test.event", payload={"data": "value"})
        event_id = await bus.publish(event)
        
        assert event_id == event.event_id
        
        # Get events
        events = await bus.get_events()
        assert len(events) >= 1
        assert events[0].event_type == "test.event"

    @pytest.mark.asyncio
    async def test_persistent_state_manager(self):
        """Test PersistentStateManager functionality."""
        config = AGIOrchestratorConfig()
        state_mgr = PersistentStateManager(config)
        
        await state_mgr.initialize()
        
        # Test setting and getting values
        await state_mgr.set("test_key", {"data": "value"})
        value = await state_mgr.get("test_key")
        assert value == {"data": "value"}
        
        # Test get_all
        all_data = await state_mgr.get_all()
        assert "test_key" in all_data
        
        await state_mgr.stop()

    @pytest.mark.asyncio
    async def test_learning_pipeline_record_experience(self):
        """Test LearningPipeline record_experience method."""
        config = AGIOrchestratorConfig()
        pipeline = LearningPipeline(config)
        
        await pipeline.initialize()
        
        # Create a learning experience
        experience = LearningExperience(
            experience_type=LearningType.INTERACTION,
            input_data={"query": "test query"},
            output_data={"response": "test response"}
        )
        
        # Record the experience
        exp_id = await pipeline.record_experience(experience)
        assert exp_id == experience.experience_id
        
        await pipeline.stop()





    @pytest.mark.asyncio
    async def test_start_stop_agi_orchestrator(self):
        """Test start and stop of AGI orchestrator."""
        # We'll create a mock to verify calls without actually starting components
        with patch("backend.core.unified_agi_orchestrator.UnifiedAGIOrchestrator.start") as mock_start, \
             patch("backend.core.unified_agi_orchestrator.UnifiedAGIOrchestrator.stop") as mock_stop:
            
            await start_agi_orchestrator()
            assert mock_start.called
            
            await stop_agi_orchestrator()  
            assert mock_stop.called