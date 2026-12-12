# [Ouroboros] Modified by Ouroboros (op=op-01a1356f-) at 2026-10-13 13:38 UTC
# Reason: [auto] uncovered_module: test_architect.py  `backend/core_contexts/architect.py` has no corresponding test module. CREAT

from __future__ import annotations
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core_contexts.architect import (
    DAGStep,
    TaskPlan,
    Architect,
    intelligence,
    memory,
)


class TestArchitect:
    """Test cases for the Architect class."""

    def test_import_smoke_test(self):
        """Ensure the module can be imported without errors."""
        assert Architect is not None
        assert DAGStep is not None
        assert TaskPlan is not None

    @pytest.mark.asyncio
    async def test_classify_returns_intent_classification(self):
        """Test that classify returns an IntentClassification object."""
        mock_intent = MagicMock()
        mock_intent.category = "test_category"
        mock_intent.level = "simple"
        mock_intent.suggested_context = "executor"

        with patch.object(intelligence, 'classify_intent', return_value=mock_intent):
            architect = Architect()
            result = await architect.classify("test command")
            assert result == mock_intent

    @pytest.mark.asyncio
    async def test_recall_relevant_context_returns_memory_entries(self):
        """Test that recall_relevant_context returns a list of MemoryEntry objects."""
        mock_entry = MagicMock()
        mock_entry.content = "test content"

        with patch.object(memory, 'recall_similar_context', return_value=[mock_entry]):
            architect = Architect()
            result = await architect.recall_relevant_context("test goal")
            assert isinstance(result, list)
            assert len(result) == 1
            assert result[0] == mock_entry

    @pytest.mark.asyncio
    async def test_plan_creates_task_plan(self):
        """Test that plan creates a TaskPlan with correct structure."""
        mock_intent = MagicMock()
        mock_intent.category = "test_category"
        mock_intent.level = "simple"
        mock_intent.suggested_context = "executor"

        with patch.object(intelligence, 'classify_intent', return_value=mock_intent):
            architect = Architect()
            result = await architect.plan("test goal")
            assert isinstance(result, TaskPlan)
            assert result.goal == "test goal"
            assert result.intent == "test_category"
            assert len(result.steps) == 1
            assert result.primary_context == "executor"
            assert result.estimated_turns == 1

    @pytest.mark.asyncio
    async def test_plan_handles_complex_intent(self):
        """Test that plan correctly sets estimated_turns for complex intents."""
        mock_intent = MagicMock()
        mock_intent.category = "test_category"
        mock_intent.level = "heavy"
        mock_intent.suggested_context = "executor"

        with patch.object(intelligence, 'classify_intent', return_value=mock_intent):
            architect = Architect()
            result = await architect.plan("test goal")
            assert result.estimated_turns == 3

    @pytest.mark.asyncio
    async def test_plan_handles_complex_level(self):
        """Test that plan correctly sets estimated_turns for complex level intents."""
        mock_intent = MagicMock()
        mock_intent.category = "test_category"
        mock_intent.level = "complex"
        mock_intent.suggested_context = "executor"

        with patch.object(intelligence, 'classify_intent', return_value=mock_intent):
            architect = Architect()
            result = await architect.plan("test goal")
            assert result.estimated_turns == 3

    def test_tool_manifest_returns_list_of_dicts(self):
        """Test that tool_manifest returns a list of dictionaries with correct structure."""
        result = Architect.tool_manifest()
        assert isinstance(result, list)
        assert len(result) > 0
        for item in result:
            assert isinstance(item, dict)
            assert "name" in item
            assert "description" in item
            assert "module" in item

    @pytest.mark.asyncio
    async def test_execute_tool_executes_sync_function(self):
        """Test that execute_tool can execute a synchronous function."""
        mock_function = MagicMock(return_value="test result")
        
        with patch.object(Architect, 'TOOLS', {"test.tool": mock_function}):
            architect = Architect()
            result = await architect.execute_tool("test.tool", arg1="value1")
            assert result == "test result"
            mock_function.assert_called_once_with(arg1="value1")

    @pytest.mark.asyncio
    async def test_execute_tool_executes_async_function(self):
        """Test that execute_tool can execute an asynchronous function."""
        mock_async_function = AsyncMock(return_value="async result")
        
        with patch.object(Architect, 'TOOLS', {"test.async_tool": mock_async_function}):
            architect = Architect()
            result = await architect.execute_tool("test.async_tool", arg1="value1")
            assert result == "async result"
            mock_async_function.assert_called_once_with(arg1="value1")

    @pytest.mark.asyncio
    async def test_execute_tool_raises_key_error_for_unknown_tool(self):
        """Test that execute_tool raises KeyError for unknown tools."""
        architect = Architect()
        with pytest.raises(KeyError, match="Unknown Architect tool"):
            await architect.execute_tool("nonexistent.tool")

    @pytest.mark.asyncio
    async def test_plan_creates_correct_step_structure(self):
        """Test that plan creates DAGStep with correct structure."""
        mock_intent = MagicMock()
        mock_intent.category = "test_category"
        mock_intent.level = "simple"
        mock_intent.suggested_context = "communicator"

        with patch.object(intelligence, 'classify_intent', return_value=mock_intent):
            architect = Architect()
            result = await architect.plan("test goal")
            step = result.steps[0]
            assert isinstance(step, DAGStep)
            assert step.step_id == "step-0"
            assert step.context == "communicator"
            assert step.tool == "__goal__"
            assert step.args == {"goal": "test goal"}
            assert step.description.startswith("Execute via communicator")
