# [Ouroboros] Modified by Ouroboros (op=op-01a12780-) at 2026-10-10 20:30 UTC
# Reason: `backend/autonomy/langgraph_phase_manager.py` has no corresponding test module. CREATE `tests/test_langgraph_phase_manag

from __future__ import annotations
import asyncio
import logging
import os
from typing import Any, Dict, List, Optional
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.autonomy.langgraph_phase_manager import (
    Phase,
    PhaseTransition,
    PhaseManagerConfig,
    PhaseState,
    PhaseResult,
    PhaseCallbacks,
    LangGraphPhaseManager,
    get_phase_manager,
    set_phase_manager,
    start_phase_manager,
    stop_phase_manager,
)


def test_import_smoke_test():
    """Test that all public symbols can be imported."""
    assert Phase is not None
    assert PhaseTransition is not None
    assert PhaseManagerConfig is not None
    assert PhaseState is not None
    assert PhaseResult is not None
    assert PhaseCallbacks is not None
    assert LangGraphPhaseManager is not None
    assert get_phase_manager is not None
    assert set_phase_manager is not None
    assert start_phase_manager is not None
    assert stop_phase_manager is not None


def test_config_defaults():
    """Test that configuration defaults are properly set."""
    config = PhaseManagerConfig()
    assert config.min_analysis_confidence == 0.7
    assert config.min_planning_confidence == 0.75
    assert config.min_execution_confidence == 0.8
    assert config.analysis_timeout == 30.0
    assert config.planning_timeout == 60.0
    assert config.execution_timeout == 300.0
    assert config.reflection_timeout == 30.0
    assert config.checkpoint_enabled is True
    assert config.max_checkpoints_per_task == 10
    assert config.learning_enabled is True
    assert config.learning_threshold == 0.85
    assert config.max_phase_retries == 3
    assert config.retry_backoff_base == 1.5


def test_config_env_override():
    """Test that configuration can be overridden by environment variables."""
    with patch.dict(os.environ, {
        'JARVIS_MIN_ANALYSIS_CONFIDENCE': '0.9',
        'JARVIS_PLANNING_TIMEOUT': '120',
        'JARVIS_PHASE_CHECKPOINTS': 'false',
        'JARVIS_MAX_CHECKPOINTS': '5',
    }):
        config = PhaseManagerConfig()
        assert config.min_analysis_confidence == 0.9
        assert config.planning_timeout == 120.0
        assert config.checkpoint_enabled is False
        assert config.max_checkpoints_per_task == 5


@pytest.mark.asyncio
async def test_initialize_and_shutdown():
    """Test initialization and shutdown of the phase manager."""
    manager = LangGraphPhaseManager()
    assert not manager._initialized
    
    result = await manager.initialize()
    assert result is True
    assert manager._initialized is True
    
    await manager.shutdown()
    assert manager._initialized is False


@pytest.mark.asyncio
async def test_start_task():
    """Test starting a new task."""
    manager = LangGraphPhaseManager()
    await manager.initialize()
    
    task_id = "test_task_1"
    goal = "Test goal"
    context = {"key": "value"}
    
    state = await manager.start_task(task_id, goal, context)
    
    assert state.task_id == task_id
    assert state.current_phase == Phase.IDLE
    assert state.context["goal"] == goal
    assert state.context["key"] == "value"
    assert manager._stats["total_tasks"] == 1
    
    # Test duplicate task
    with pytest.raises(ValueError):
        await manager.start_task(task_id, "another goal")


@pytest.mark.asyncio
async def test_get_state():
    """Test getting task state."""
    manager = LangGraphPhaseManager()
    await manager.initialize()
    
    # Test non-existent task
    state = await manager.get_state("non_existent")
    assert state is None
    
    # Test existing task
    await manager.start_task("test_task", "goal")
    state = await manager.get_state("test_task")
    assert state is not None
    assert state.task_id == "test_task"


@pytest.mark.asyncio
async def test_transition_valid():
    """Test valid phase transitions."""
    manager = LangGraphPhaseManager()
    await manager.initialize()
    
    await manager.start_task("test_task", "goal")
    
    # Start task
    success, new_phase = await manager.transition("test_task", PhaseTransition.START)
    assert success is True
    assert new_phase == Phase.ANALYZING
    
    # Analyze complete
    success, new_phase = await manager.transition("test_task", PhaseTransition.ANALYZE_COMPLETE)
    assert success is True
    assert new_phase == Phase.PLANNING


@pytest.mark.asyncio
async def test_transition_invalid():
    """Test invalid phase transitions."""
    manager = LangGraphPhaseManager()
    await manager.initialize()
    
    await manager.start_task("test_task", "goal")
    
    # Try invalid transition
    success, new_phase = await manager.transition("test_task", PhaseTransition.PLAN_COMPLETE)
    assert success is False
    assert new_phase == Phase.IDLE  # Should remain in current phase






@pytest.mark.asyncio
async def test_execute_phase_success():
    """Test successful phase execution."""
    manager = LangGraphPhaseManager()
    await manager.initialize()
    
    await manager.start_task("test_task", "goal")
    
    # Mock a handler that succeeds
    async def mock_handler(task_id, input_data):
        return "handler_result"
    
    result = await manager.execute_phase("test_task", mock_handler)
    
    assert result.success is True
    assert result.output == "handler_result"
    assert result.phase == Phase.IDLE  # Should not have transitioned






@pytest.mark.asyncio
async def test_get_stats():
    """Test getting statistics."""
    manager = LangGraphPhaseManager()
    await manager.initialize()
    
    stats = manager.get_stats()
    assert "total_tasks" in stats
    assert "completed_tasks" in stats
    assert "failed_tasks" in stats
    assert "total_transitions" in stats
    assert "checkpoints_created" in stats
    assert "learning_triggers" in stats


@pytest.mark.asyncio
async def test_get_active_tasks():
    """Test getting active tasks."""
    manager = LangGraphPhaseManager()
    await manager.initialize()
    
    # No tasks initially
    tasks = manager.get_active_tasks()
    assert len(tasks) == 0
    
    # Add a task
    await manager.start_task("test_task", "goal")
    tasks = manager.get_active_tasks()
    assert len(tasks) == 1
    assert "test_task" in tasks




@pytest.mark.asyncio
async def test_global_manager_functions():
    """Test global manager functions."""
    # Test get_phase_manager when none set
    manager = get_phase_manager()
    assert manager is None
    
    # Set a manager
    new_manager = LangGraphPhaseManager()
    await new_manager.initialize()
    set_phase_manager(new_manager)
    
    retrieved_manager = get_phase_manager()
    assert retrieved_manager is new_manager
    
    # Test start/stop functions
    await stop_phase_manager()
    assert get_phase_manager() is None
