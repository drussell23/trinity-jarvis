# [Ouroboros] Modified by Ouroboros (op=op-01a16856-) at 2026-10-23 10:41 UTC
# Reason: `backend/core/task_chain_executor.py` has no corresponding test module. CREATE `tests/test_task_chain_executor.py` conta

"""
Task Chain Executor — tests
=========================

Tests for backend/core/task_chain_executor.py
"""
from __future__ import annotations
import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.task_chain_executor import (
    TaskChainExecutor,
    get_task_chain_executor,
    _goal_text_to_task_type,
    _task_type_to_capability,
)


def test_import_smoke_test():
    """Verify that the module can be imported without errors."""
    assert TaskChainExecutor is not None
    assert get_task_chain_executor is not None
    assert _goal_text_to_task_type is not None
    assert _task_type_to_capability is not None


async def test_get_task_chain_executor_singleton():
    """Test that get_task_chain_executor returns a singleton."""
    executor1 = await get_task_chain_executor()
    executor2 = await get_task_chain_executor()
    assert executor1 is executor2


async def test_get_task_chain_executor_with_coordinator():
    """Test that coordinator can be set on first call."""
    mock_coord = MagicMock()
    executor = await get_task_chain_executor(coordinator_agent=mock_coord)
    assert executor._coordinator is mock_coord


async def test_execute_chain_empty_goals():
    """Test execute_chain with empty sub_goals list."""
    executor = TaskChainExecutor()
    results = await executor.execute_chain(sub_goals=[], origin_command="test")
    assert results == []












async def test_delegate_step_with_coordinator_fallback():
    """Test that _delegate_step falls back to inline when coordinator fails."""
    executor = TaskChainExecutor()
    
    # Mock coordinator to fail delegation
    mock_coordinator = MagicMock()
    mock_coordinator.delegate_task.side_effect = Exception("delegation failed")
    executor._coordinator = mock_coordinator
    
    output = await executor._delegate_step(
        goal="open LinkedIn",
        task_type="system_command",
        brain_id="qwen_coder",
        context={"speaker": "speaker_primary"},
        timeout_s=1.0
    )
    
    assert output is not None
    assert "[chain step]" in str(output)


async def test_delegate_step_with_coordinator_success():
    """Test that _delegate_step succeeds with coordinator when available."""
    executor = TaskChainExecutor()
    
    # Mock coordinator to succeed delegation
    mock_coordinator = AsyncMock()
    mock_coordinator.delegate_task.return_value = {"response": "task completed successfully"}
    executor._coordinator = mock_coordinator
    
    output = await executor._delegate_step(
        goal="open LinkedIn",
        task_type="system_command",
        brain_id="qwen_coder",
        context={"speaker": "speaker_primary"},
        timeout_s=1.0
    )
    
    assert output is not None
    assert output["response"] == "task completed successfully"


async def test_goal_text_to_task_type_rules():
    """Test _goal_text_to_task_type with various goal texts."""
    # Test system command rules
    assert _goal_text_to_task_type("open LinkedIn") == "system_command"
    assert _goal_text_to_task_type("start chrome") == "system_command"
    
    # Test vision action rules
    assert _goal_text_to_task_type("click on the button") == "vision_action"
    assert _goal_text_to_task_type("type into field") == "vision_action"
    
    # Test browser navigation
    assert _goal_text_to_task_type("navigate to website") == "browser_navigation"
    
    # Test email compose
    assert _goal_text_to_task_type("send an email to john") == "email_compose"
    
    # Test fallback for unknown goal type
    assert _goal_text_to_task_type("unknown task") == "goal_chain_step"


async def test_task_type_to_capability_mapping():
    """Test that _task_type_to_capability maps correctly."""
    # Test known mappings
    assert _task_type_to_capability("system_command", "brain_id") == "system_control"
    assert _task_type_to_capability("vision_action", "brain_id") == "computer_use"
    assert _task_type_to_capability("browser_navigation", "brain_id") == "browser_control"
    
    # Test fallback for unknown task type
    assert _task_type_to_capability("unknown_task_type", "brain_id") == "general_execution"
