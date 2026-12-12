# [Ouroboros] Modified by Ouroboros (op=op-01a1356c-) at 2026-10-13 13:27 UTC
# Reason: [auto] uncovered_module: test_input.py  `backend/core_contexts/tools/input.py` has no corresponding test module. CREATE 

"""
Import smoke test and unit tests for input tools.

This module tests the atomic input tools (click, type_text, press_key, scroll,
save_focus, restore_focus) that provide focus-preserving UI automation.
"""
from __future__ import annotations
import asyncio
import dataclasses
import logging
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core_contexts.tools.input import (
    ActionResult,
    click,
    double_click,
    press_key,
    restore_focus,
    save_focus,
    scroll,
    type_text,
)


@pytest.mark.asyncio
class TestInputTools:
    """Test suite for input tools module."""


    async def _execute_ghost_hands_helper(self, action_type, coordinates, text, key, modifiers):
        """Helper to call _execute_ghost_hands with appropriate parameters."""
        if action_type == "CLICK":
            return await click(100, 200)
        elif action_type == "DOUBLE_CLICK":
            return await double_click(100, 200)
        elif action_type == "TYPE":
            return await type_text("hello world")
        elif action_type == "KEY":
            return await press_key("return", ["shift"])
        elif action_type == "SCROLL":
            return await scroll(5)

    @pytest.mark.parametrize(
        "action_type, coordinates, text, key, modifiers",
        [
            ("CLICK", (100, 200), None, None, None),
            ("DOUBLE_CLICK", (100, 200), None, None, None),
            ("TYPE", None, "hello world", None, None),
            ("KEY", None, None, "return", ["shift"]),
            ("SCROLL", None, "5", None, None),
        ],
    )
    async def test_execute_ghost_hands_failure(self, action_type, coordinates, text, key, modifiers):
        """Test _execute_ghost_hands with failed execution."""
        mock_actuator = AsyncMock()
        mock_actuator.execute.return_value = AsyncMock(
            result="FAILURE",
            backend_used="cgevent",
            duration_ms=100.0,
            focus_preserved=True,
        )

        with patch("backend.core_contexts.tools.input._get_actuator", return_value=mock_actuator):
            result = await self._execute_ghost_hands_helper(
                action_type, coordinates, text, key, modifiers
            )
            assert result.success is False
            assert result.backend == "cgevent"
            assert result.duration_ms == 100.0
            assert result.focus_preserved is True

    async def test_get_actuator_none(self):
        """Test _get_actuator returns None when actuator cannot be initialized."""
        with patch("backend.core_contexts.tools.input._get_actuator", return_value=None):
            # Test that functions gracefully handle None actuator
            result = await click(100, 200)
            assert result.success is False
            assert result.backend == "none"
            assert "BackgroundActuator not available" in result.error






    async def test_save_focus_success(self):
        """Test save_focus function with successful execution."""
        mock_actuator = AsyncMock()
        mock_actuator._focus_guard.save_focus.return_value = {
            "app_name": "TestApp",
            "window_id": 12345,
            "pid": 67890,
        }

        with patch("backend.core_contexts.tools.input._get_actuator", return_value=mock_actuator):
            result = await save_focus()
            assert result == {
                "app_name": "TestApp",
                "window_id": 12345,
                "pid": 67890,
            }

    async def test_save_focus_failure(self):
        """Test save_focus function with failed execution."""
        mock_actuator = AsyncMock()
        mock_actuator._focus_guard.save_focus.side_effect = Exception("Save failed")

        with patch("backend.core_contexts.tools.input._get_actuator", return_value=mock_actuator):
            result = await save_focus()
            assert result == {}

    async def test_restore_focus_success(self):
        """Test restore_focus function with successful execution."""
        mock_actuator = AsyncMock()
        mock_actuator._focus_guard.restore_focus.return_value = True

        with patch("backend.core_contexts.tools.input._get_actuator", return_value=mock_actuator):
            result = await restore_focus()
            assert result is True

    async def test_restore_focus_failure(self):
        """Test restore_focus function with failed execution."""
        mock_actuator = AsyncMock()
        mock_actuator._focus_guard.restore_focus.side_effect = Exception("Restore failed")

        with patch("backend.core_contexts.tools.input._get_actuator", return_value=mock_actuator):
            result = await restore_focus()
            assert result is False

    async def test_type_text_with_coords_click_failure(self):
        """Test type_text function when click fails."""
        mock_click_result = ActionResult(
            success=False,
            backend="cgevent",
            duration_ms=0.0,
            focus_preserved=True,
            error="Click failed",
        )

        with patch("backend.core_contexts.tools.input.click", return_value=mock_click_result):
            result = await type_text("hello world", target_coords=(100, 200))
            assert result.success is False
            assert result.error == "Click failed"

    async def test_type_text_with_coords_click_success(self):
        """Test type_text function when click succeeds but type fails."""
        mock_click_result = ActionResult(
            success=True,
            backend="cgevent",
            duration_ms=50.0,
            focus_preserved=True,
        )

        mock_actuator = AsyncMock()
        mock_actuator.execute.return_value = AsyncMock(
            result="FAILURE",
            backend_used="cgevent",
            duration_ms=100.0,
            focus_preserved=True,
        )

        with patch("backend.core_contexts.tools.input.click", return_value=mock_click_result):
            with patch("backend.core_contexts.tools.input._get_actuator", return_value=mock_actuator):
                result = await type_text("hello world", target_coords=(100, 200))
                assert result.success is False
                assert result.backend == "cgevent"

    async def test_timeout_handling(self):
        """Test timeout handling in _execute_ghost_hands."""
        mock_actuator = AsyncMock()
        mock_actuator.execute.side_effect = asyncio.TimeoutError()

        with patch("backend.core_contexts.tools.input._get_actuator", return_value=mock_actuator):
            result = await click(100, 200)
            assert result.success is False
            assert result.backend == "timeout"
            assert "Action timed out" in result.error

    async def test_cancelled_error_handling(self):
        """Test cancelled error handling in _execute_ghost_hands."""
        mock_actuator = AsyncMock()
        mock_actuator.execute.side_effect = asyncio.CancelledError()

        with patch("backend.core_contexts.tools.input._get_actuator", return_value=mock_actuator):
            with pytest.raises(asyncio.CancelledError):
                await click(100, 200)

    async def test_general_exception_handling(self):
        """Test general exception handling in _execute_ghost_hands."""
        mock_actuator = AsyncMock()
        mock_actuator.execute.side_effect = Exception("General error")

        with patch("backend.core_contexts.tools.input._get_actuator", return_value=mock_actuator):
            result = await click(100, 200)
            assert result.success is False
            assert result.backend == "error"
            assert "General error" in result.error
