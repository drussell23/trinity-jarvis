# [Ouroboros] Modified by Ouroboros (op=op-01a16dfe-) at 2026-10-24 13:01 UTC
# Reason: `backend/ghost_hands/silent_actuator.py` has no corresponding test module. CREATE `tests/test_silent_actuator.py` contai

from __future__ import annotations
import asyncio
import json
import logging
import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.ghost_hands.silent_actuator import SilentActuator


@pytest.fixture
async def actuator():
    actuator = SilentActuator.get_instance()
    await actuator.start()
    yield actuator
    await actuator.stop()


async def test_import_smoke_test():
    """Ensure the module can be imported without errors."""
    assert SilentActuator is not None




async def test_the_hardware_click_and_scroll_are_gone():
    """A click or scroll at a screen position is ``backend.core.cursor_free``'s
    (posted to the app's window, the user's cursor untouched): the client has
    no method that sent the worker's old hardware ``click`` / ``scroll``."""
    assert not hasattr(SilentActuator, "click") and not hasattr(SilentActuator, "scroll")
    from backend.ghost_hands import cgevent_worker
    assert not hasattr(cgevent_worker, "_do_click") and not hasattr(cgevent_worker, "_do_scroll")


async def test_key():
    """Test key functionality."""
    actuator = SilentActuator.get_instance()
    with patch.object(actuator, '_send_command', new_callable=AsyncMock) as mock_send:
        mock_send.return_value = {'ok': True}
        result = await actuator.key('return')
        assert result is True
        mock_send.assert_called_once_with({'cmd': 'key', 'name': 'return'})

    # Test failure case
    with patch.object(actuator, '_send_command', new_callable=AsyncMock) as mock_send:
        mock_send.return_value = {'ok': False, 'error': 'test error'}
        result = await actuator.key('return')
        assert result is False


async def test_type_text():
    """Test type_text functionality."""
    actuator = SilentActuator.get_instance()
    with patch.object(actuator, '_send_command', new_callable=AsyncMock) as mock_send:
        mock_send.return_value = {'ok': True}
        result = await actuator.type_text('hello world')
        assert result is True
        mock_send.assert_called_once_with({'cmd': 'type', 'text': 'hello world'})

    # Test failure case
    with patch.object(actuator, '_send_command', new_callable=AsyncMock) as mock_send:
        mock_send.return_value = {'ok': False, 'error': 'test error'}
        result = await actuator.type_text('hello world')
        assert result is False


async def test_ping():
    """Test ping functionality."""
    actuator = SilentActuator.get_instance()
    with patch.object(actuator, '_send_command', new_callable=AsyncMock) as mock_send:
        mock_send.return_value = {'ok': True}
        result = await actuator.ping()
        assert result is True
        mock_send.assert_called_once_with({'cmd': 'ping'})

    # Test failure case
    with patch.object(actuator, '_send_command', new_callable=AsyncMock) as mock_send:
        mock_send.return_value = {'ok': False}
        result = await actuator.ping()
        assert result is False


async def test_ensure_running_restart():
    """Test that _ensure_running restarts the worker if needed."""
    actuator = SilentActuator.get_instance()
    # Mock the start method to track calls
    with patch.object(actuator, 'start', new_callable=AsyncMock) as mock_start:
        mock_start.return_value = True
        # Set up a fake dead process
        actuator._proc = MagicMock()
        actuator._proc.returncode = 1
        actuator._started = False
        
        result = await actuator._ensure_running()
        assert result is True
        mock_start.assert_called_once()




