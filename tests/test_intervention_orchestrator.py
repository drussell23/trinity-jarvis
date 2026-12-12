# [Ouroboros] Modified by Ouroboros (op=op-01a12783-) at 2026-10-10 20:35 UTC
# Reason: `backend/autonomy/intervention_orchestrator.py` has no corresponding test module. CREATE `tests/test_intervention_orches

from __future__ import annotations
import asyncio
import time
from dataclasses import dataclass
from typing import Any, List, Optional
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from backend.autonomy.intervention_orchestrator import (
    InterventionConfig,
    InterventionType,
    InterventionPriority,
    InterventionResult,
    Intervention,
    UserState,
    EffectivenessRecord,
    InterventionOrchestrator,
    get_intervention_orchestrator,
    set_intervention_orchestrator,
    start_intervention_orchestrator,
    stop_intervention_orchestrator,
)


class TestInterventionConfig:
    def test_default_values(self):
        config = InterventionConfig()
        assert config.enabled is True
        assert config.min_interval == 10.0
        assert config.max_queue_size == 5
        assert config.optimal_timing_enabled is True
        assert config.idle_detection_threshold == 5.0
        assert config.learn_effectiveness is True
        assert config.min_samples_for_learning == 10
        assert config.urgent_priority_threshold == 0.9


class TestIntervention:
    def test_is_expired_with_no_expiry(self):
        intervention = Intervention(
            intervention_id="test_id",
            intervention_type=InterventionType.SUGGESTION,
            priority=InterventionPriority.NORMAL,
            message="test message",
            context={},
            created_at=time.time(),
            expires_at=None
        )
        assert intervention.is_expired() is False

    def test_is_expired_with_expiry(self):
        intervention = Intervention(
            intervention_id="test_id",
            intervention_type=InterventionType.SUGGESTION,
            priority=InterventionPriority.NORMAL,
            message="test message",
            context={},
            created_at=time.time() - 100,
            expires_at=time.time() - 50
        )
        assert intervention.is_expired() is True

    def test_to_dict(self):
        intervention = Intervention(
            intervention_id="test_id",
            intervention_type=InterventionType.SUGGESTION,
            priority=InterventionPriority.NORMAL,
            message="test message",
            context={"key": "value"},
            created_at=time.time(),
            expires_at=None
        )
        result = intervention.to_dict()
        assert result["intervention_id"] == "test_id"
        assert result["type"] == "SUGGESTION"
        assert result["priority"] == "NORMAL"
        assert result["message"] == "test message"
        assert result["delivered"] is False
        assert result["result"] is None


class TestUserState:
    def test_default_values(self):
        state = UserState()
        assert state.is_idle is False
        assert state.idle_duration == 0.0
        assert isinstance(state.last_activity, float)
        assert state.current_focus == ""
        assert state.in_task is False
        assert state.task_progress == 0.0
        assert state.recent_interventions == 0
        assert state.last_intervention is None


class TestEffectivenessRecord:
    def test_creation(self):
        record = EffectivenessRecord(
            intervention_type=InterventionType.SUGGESTION,
            context_type="test_context",
            result=InterventionResult.ACCEPTED,
            response_time=5.0,
            timestamp=time.time()
        )
        assert record.intervention_type == InterventionType.SUGGESTION
        assert record.context_type == "test_context"
        assert record.result == InterventionResult.ACCEPTED
        assert record.response_time == 5.0
        assert isinstance(record.timestamp, float)


class TestInterventionOrchestrator:
    @pytest.mark.asyncio
    async def test_initialize_and_shutdown(self):
        orchestrator = InterventionOrchestrator()
        result = await orchestrator.initialize()
        assert result is True
        assert orchestrator._initialized is True
        
        await orchestrator.shutdown()
        assert orchestrator._initialized is False

    @pytest.mark.asyncio
    async def test_queue_intervention(self):
        orchestrator = InterventionOrchestrator()
        await orchestrator.initialize()
        
        intervention_id = await orchestrator.queue_intervention(
            intervention_type=InterventionType.SUGGESTION,
            message="test suggestion",
            priority=InterventionPriority.NORMAL
        )
        
        assert intervention_id.startswith("int_")
        assert len(orchestrator._queue) == 1
        
        await orchestrator.shutdown()

    @pytest.mark.asyncio
    async def test_queue_suggestion(self):
        orchestrator = InterventionOrchestrator()
        await orchestrator.initialize()
        
        intervention_id = await orchestrator.queue_suggestion(
            message="test suggestion"
        )
        
        assert intervention_id.startswith("int_")
        assert len(orchestrator._queue) == 1
        assert orchestrator._queue[0].intervention_type == InterventionType.SUGGESTION
        
        await orchestrator.shutdown()

    @pytest.mark.asyncio
    async def test_queue_confirmation(self):
        orchestrator = InterventionOrchestrator()
        await orchestrator.initialize()
        
        intervention_id = await orchestrator.queue_confirmation(
            message="test confirmation",
            expires_in=30.0
        )
        
        assert intervention_id.startswith("int_")
        assert len(orchestrator._queue) == 1
        assert orchestrator._queue[0].intervention_type == InterventionType.CONFIRMATION
        
        await orchestrator.shutdown()

    @pytest.mark.asyncio
    async def test_queue_warning(self):
        orchestrator = InterventionOrchestrator()
        await orchestrator.initialize()
        
        intervention_id = await orchestrator.queue_warning(
            message="test warning"
        )
        
        assert intervention_id.startswith("int_")
        assert len(orchestrator._queue) == 1
        assert orchestrator._queue[0].intervention_type == InterventionType.WARNING
        
        await orchestrator.shutdown()

    @pytest.mark.asyncio
    async def test_queue_notification(self):
        orchestrator = InterventionOrchestrator()
        await orchestrator.initialize()
        
        intervention_id = await orchestrator.queue_notification(
            message="test notification"
        )
        
        assert intervention_id.startswith("int_")
        assert len(orchestrator._queue) == 1
        assert orchestrator._queue[0].intervention_type == InterventionType.NOTIFICATION
        
        await orchestrator.shutdown()


    @pytest.mark.asyncio
    async def test_update_user_state(self):
        orchestrator = InterventionOrchestrator()
        await orchestrator.initialize()
        
        await orchestrator.update_user_state(is_idle=True, current_focus="test_task")
        
        assert orchestrator._user_state.is_idle is True
        assert orchestrator._user_state.current_focus == "test_task"
        
        await orchestrator.shutdown()

    @pytest.mark.asyncio
    async def test_pause_and_resume(self):
        orchestrator = InterventionOrchestrator()
        await orchestrator.initialize()
        
        orchestrator.pause()
        assert orchestrator._paused is True
        
        orchestrator.resume()
        assert orchestrator._paused is False
        
        await orchestrator.shutdown()

    @pytest.mark.asyncio
    async def test_clear_queue(self):
        orchestrator = InterventionOrchestrator()
        await orchestrator.initialize()
        
        # Add some interventions
        await orchestrator.queue_intervention(InterventionType.SUGGESTION, "test 1")
        await orchestrator.queue_intervention(InterventionType.WARNING, "test 2")
        
        assert len(orchestrator._queue) == 2
        
        await orchestrator.clear_queue()
        
        assert len(orchestrator._queue) == 0
        
        await orchestrator.shutdown()

    @pytest.mark.asyncio
    async def test_get_stats(self):
        orchestrator = InterventionOrchestrator()
        await orchestrator.initialize()
        
        stats = orchestrator.get_stats()
        assert "total_interventions" in stats
        assert "delivered" in stats
        assert "accepted" in stats
        assert "rejected" in stats
        assert "timed_out" in stats
        assert "deferred" in stats
        assert "expired" in stats
        
        await orchestrator.shutdown()

    @pytest.mark.asyncio
    async def test_get_queue_status(self):
        orchestrator = InterventionOrchestrator()
        await orchestrator.initialize()
        
        # Add some interventions
        await orchestrator.queue_intervention(InterventionType.SUGGESTION, "test 1")
        await orchestrator.queue_intervention(InterventionType.WARNING, "test 2")
        
        status = orchestrator.get_queue_status()
        assert len(status) == 2
        
        await orchestrator.shutdown()

    @pytest.mark.asyncio
    async def test_get_pending_status(self):
        orchestrator = InterventionOrchestrator()
        await orchestrator.initialize()
        
        # Add some interventions
        intervention_id = await orchestrator.queue_intervention(InterventionType.SUGGESTION, "test 1")
        
        status = orchestrator.get_pending_status()
        assert len(status) == 0  # No pending yet
        
        await orchestrator.shutdown()



class TestGlobalFunctions:
    @pytest.mark.asyncio
    async def test_get_set_intervention_orchestrator(self):
        # Start with no global orchestrator
        orchestrator = get_intervention_orchestrator()
        assert orchestrator is None
        
        # Create and set one
        new_orchestrator = InterventionOrchestrator()
        set_intervention_orchestrator(new_orchestrator)
        
        retrieved = get_intervention_orchestrator()
        assert retrieved is new_orchestrator
        
        # Clean up
        set_intervention_orchestrator(None)

    @pytest.mark.asyncio
    async def test_start_stop_intervention_orchestrator(self):
        # Test starting
        orchestrator = await start_intervention_orchestrator()
        assert orchestrator is not None
        assert isinstance(orchestrator, InterventionOrchestrator)
        
        # Test stopping
        await stop_intervention_orchestrator()
        
        # Verify it's cleared
        assert get_intervention_orchestrator() is None