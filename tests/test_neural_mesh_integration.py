# [Ouroboros] Modified by Ouroboros (op=op-01a12788-) at 2026-10-10 20:38 UTC
# Reason: `backend/autonomy/neural_mesh_integration.py` has no corresponding test module. CREATE `tests/test_neural_mesh_integrati

"""
Neural Mesh Integration Tests

Tests for the neural mesh integration module including:
- Import smoke tests
- Public function behavior
- Edge case handling
- Error conditions
"""

from __future__ import annotations
import asyncio
import logging
from typing import Any, Dict, List, Optional
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

# Import the module under test
from backend.autonomy.neural_mesh_integration import (
    WorkflowStepType,
    AgenticWorkflowStep,
    AgenticWorkflowResult,
    AgenticWorkflowExecutor,
    register_computer_use_agent,
    get_workflow_executor,
    create_agentic_workflow,
)

# Mock the neural mesh components to avoid actual initialization
@pytest.fixture(autouse=True)
async def mock_neural_mesh_components():
    with patch('backend.autonomy.neural_mesh_integration.NEURAL_MESH_AVAILABLE', True), \
         patch('backend.autonomy.neural_mesh_integration.COMPUTER_USE_AVAILABLE', True), \
         patch('backend.autonomy.neural_mesh_integration.UAE_AVAILABLE', True), \
         patch('backend.neural_mesh.neural_mesh_coordinator.get_neural_mesh') as mock_get_neural_mesh, \
         patch('backend.neural_mesh.neural_mesh_coordinator.start_neural_mesh') as mock_start_neural_mesh, \
         patch('backend.autonomy.computer_use_tool.get_computer_use_tool') as mock_get_computer_use_tool, \
         patch('backend.intelligence.unified_awareness_engine.get_uae_engine') as mock_get_uae_engine:
        
        # Setup mocks
        mock_neural_mesh = MagicMock()
        mock_get_neural_mesh.return_value = mock_neural_mesh
        mock_start_neural_mesh.return_value = mock_neural_mesh
        
        mock_computer_use_tool = AsyncMock()
        mock_computer_use_tool.run.return_value = MagicMock(
            success=True,
            status="completed",
            final_message="Task completed successfully",
            actions_count=1,
            total_duration_ms=100.0,
            confidence=0.95,
            learning_insights=["Insight 1", "Insight 2"]
        )
        mock_get_computer_use_tool.return_value = mock_computer_use_tool
        
        mock_uae_engine = AsyncMock()
        mock_get_uae_engine.return_value = mock_uae_engine
        
        yield


def test_import_smoke_test():
    """Test that all public functions and classes can be imported."""
    # This test ensures no import errors occur
    assert WorkflowStepType is not None
    assert AgenticWorkflowStep is not None
    assert AgenticWorkflowResult is not None
    assert AgenticWorkflowExecutor is not None
    assert register_computer_use_agent is not None
    assert get_workflow_executor is not None
    assert create_agentic_workflow is not None




@pytest.mark.asyncio
async def test_register_computer_use_agent_no_neural_mesh():
    """Test registration when neural mesh is not available."""
    with patch('backend.autonomy.neural_mesh_integration.NEURAL_MESH_AVAILABLE', False):
        result = await register_computer_use_agent()
        assert result is None


@pytest.mark.asyncio
async def test_get_workflow_executor_creates_new():
    """Test that get_workflow_executor creates a new executor when none exists."""
    # Reset the global executor
    from backend.autonomy.neural_mesh_integration import _workflow_executor
    _workflow_executor = None
    
    executor = get_workflow_executor()
    assert isinstance(executor, AgenticWorkflowExecutor)
    assert executor is not None


@pytest.mark.asyncio
async def test_create_agentic_workflow_success():
    """Test successful creation and execution of agentic workflow."""
    # Mock the executor to avoid actual neural mesh calls
    with patch('backend.autonomy.neural_mesh_integration.get_workflow_executor') as mock_get_executor:
        mock_executor = AsyncMock()
        mock_executor.execute_workflow.return_value = AgenticWorkflowResult(
            workflow_id="test-workflow-id",
            goal="Test goal",
            success=True,
            steps_completed=1,
            steps_total=1,
            total_duration_ms=100.0,
            steps_results=[{
                "success": True,
                "goal": "Test goal",
                "final_message": "Task completed"
            }],
            learning_insights=["Insight 1"],
            final_message="Workflow completed successfully",
        )
        mock_get_executor.return_value = mock_executor
        
        result = await create_agentic_workflow(
            goal="Test goal",
            steps=["Step 1"]
        )
        
        assert isinstance(result, AgenticWorkflowResult)
        assert result.success is True
        assert result.goal == "Test goal"


@pytest.mark.asyncio
async def test_create_agentic_workflow_no_steps():
    """Test workflow creation with no steps provided."""
    # Mock the executor to avoid actual neural mesh calls
    with patch('backend.autonomy.neural_mesh_integration.get_workflow_executor') as mock_get_executor:
        mock_executor = AsyncMock()
        mock_executor.execute_workflow.return_value = AgenticWorkflowResult(
            workflow_id="test-workflow-id",
            goal="Test goal",
            success=True,
            steps_completed=1,
            steps_total=1,
            total_duration_ms=100.0,
            steps_results=[{
                "success": True,
                "goal": "Test goal",
                "final_message": "Task completed"
            }],
            learning_insights=["Insight 1"],
            final_message="Workflow completed successfully",
        )
        mock_get_executor.return_value = mock_executor
        
        result = await create_agentic_workflow(goal="Test goal")
        
        assert isinstance(result, AgenticWorkflowResult)
        assert result.success is True


@pytest.mark.asyncio
async def test_workflow_executor_initialization():
    """Test workflow executor initialization."""
    executor = AgenticWorkflowExecutor()
    await executor.initialize()
    
    # Verify that the executor was initialized properly
    assert executor is not None
    assert hasattr(executor, 'metrics')


@pytest.mark.asyncio
async def test_workflow_executor_execute_workflow_with_steps():
    """Test workflow execution with multiple steps."""
    executor = AgenticWorkflowExecutor()
    await executor.initialize()
    
    # Mock the internal step execution methods
    with patch.object(executor, '_execute_step') as mock_execute_step:
        mock_execute_step.return_value = {
            "success": True,
            "goal": "Test step",
            "final_message": "Step completed"
        }
        
        result = await executor.execute_workflow(
            goal="Test workflow",
            steps=["Step 1", "Step 2"]
        )
        
        assert isinstance(result, AgenticWorkflowResult)
        assert result.success is True
        assert result.steps_total == 2


@pytest.mark.asyncio
async def test_workflow_executor_execute_workflow_with_context():
    """Test workflow execution with context provided."""
    executor = AgenticWorkflowExecutor()
    await executor.initialize()
    
    # Mock the internal step execution methods
    with patch.object(executor, '_execute_step') as mock_execute_step:
        mock_execute_step.return_value = {
            "success": True,
            "goal": "Test step",
            "final_message": "Step completed"
        }
        
        result = await executor.execute_workflow(
            goal="Test workflow",
            steps=["Step 1"],
            context={"test_key": "test_value"}
        )
        
        assert isinstance(result, AgenticWorkflowResult)
        assert result.success is True


@pytest.mark.asyncio
async def test_workflow_executor_execute_workflow_parallel():
    """Test workflow execution in parallel mode."""
    executor = AgenticWorkflowExecutor()
    await executor.initialize()
    
    # Mock the internal parallel execution methods
    with patch.object(executor, '_execute_parallel') as mock_execute_parallel:
        mock_execute_parallel.return_value = [
            {
                "success": True,
                "goal": "Step 1",
                "final_message": "Step completed"
            }
        ]
        
        result = await executor.execute_workflow(
            goal="Test workflow",
            steps=["Step 1"],
            parallel=True
        )
        
        assert isinstance(result, AgenticWorkflowResult)
        assert result.success is True
