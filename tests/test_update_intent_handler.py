# [Ouroboros] Modified by Ouroboros (op=op-01a16ca5-) at 2026-10-24 06:45 UTC
# Reason: `backend/core/supervisor/update_intent_handler.py` has no corresponding test module. CREATE `tests/test_update_intent_ha

from __future__ import annotations
import asyncio
import logging
import os
import sys
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.supervisor.update_intent_handler import (
    UpdateIntentHandler,
    get_update_handler,
    handle_update_command,
    handle_rollback_command,
    is_supervised,
    get_supervisor_pid,
)


class TestUpdateIntentHandler:
    """
    Tests for UpdateIntentHandler class.
    """

    def test_import_smoke(self):
        """
        Test that the module can be imported without errors.
        """
        assert UpdateIntentHandler is not None
        assert get_update_handler is not None
        assert handle_update_command is not None
        assert handle_rollback_command is not None
        assert is_supervised is not None
        assert get_supervisor_pid is not None

    def test_init_default(self):
        """
        Test default initialization.
        """
        handler = UpdateIntentHandler()
        assert handler._speak_func is None
        assert handler._confirmation_enabled is True
        assert handler._update_pending is False
        assert handler._registered is False

    def test_init_with_args(self):
        """
        Test initialization with custom arguments.
        """
        mock_speak = AsyncMock()
        handler = UpdateIntentHandler(speak_func=mock_speak, confirmation_enabled=False)
        assert handler._speak_func is mock_speak
        assert handler._confirmation_enabled is False

    def test_set_speak_function(self):
        """
        Test setting the speak function.
        """
        handler = UpdateIntentHandler()
        mock_speak = AsyncMock()
        handler.set_speak_function(mock_speak)
        assert handler._speak_func is mock_speak

    @patch("backend.core.supervisor.update_intent_handler.get_voice_orchestrator")
    async def test_speak_with_configured_func(self, mock_get_orchestrator):
        """
        Test that _speak uses configured speak function if provided.
        """
        mock_speak = AsyncMock()
        handler = UpdateIntentHandler(speak_func=mock_speak)
        await handler._speak("test message")
        mock_speak.assert_awaited_once_with("test message")

    @patch("backend.core.supervisor.update_intent_handler.get_voice_orchestrator")
    async def test_speak_fallback_to_orchestrator(self, mock_get_orchestrator):
        """
        Test that _speak falls back to voice orchestrator if no speak function provided.
        """
        mock_orchestrator = AsyncMock()
        mock_get_orchestrator.return_value = mock_orchestrator
        
        handler = UpdateIntentHandler()
        await handler._speak("test message")
        
        mock_orchestrator.speak.assert_awaited_once()

    @patch("backend.core.supervisor.update_intent_handler.get_voice_orchestrator")
    async def test_handle_update_request_with_summary(self, mock_get_orchestrator):
        """
        Test handle_update_request with summary.
        """
        mock_speak = AsyncMock()
        handler = UpdateIntentHandler(speak_func=mock_speak)
        
        with patch("os._exit") as mock_exit:
            await handler.handle_update_request(summary="New features added", immediate=False)
            
        mock_speak.assert_awaited_once()
        mock_exit.assert_called_once_with(100)

    @patch("backend.core.supervisor.update_intent_handler.get_voice_orchestrator")
    async def test_handle_update_request_no_summary(self, mock_get_orchestrator):
        """
        Test handle_update_request without summary.
        """
        mock_speak = AsyncMock()
        handler = UpdateIntentHandler(speak_func=mock_speak)
        
        with patch("os._exit") as mock_exit:
            await handler.handle_update_request(summary=None, immediate=False)
            
        mock_speak.assert_awaited_once()
        mock_exit.assert_called_once_with(100)

    @patch("backend.core.supervisor.update_intent_handler.get_voice_orchestrator")
    async def test_handle_rollback_request(self, mock_get_orchestrator):
        """
        Test handle_rollback_request.
        """
        mock_speak = AsyncMock()
        handler = UpdateIntentHandler(speak_func=mock_speak)
        
        with patch("os._exit") as mock_exit:
            await handler.handle_rollback_request()
            
        mock_speak.assert_awaited_once()
        mock_exit.assert_called_once_with(101)

    @patch("backend.core.supervisor.update_intent_handler.get_voice_orchestrator")
    async def test_handle_restart_request(self, mock_get_orchestrator):
        """
        Test handle_restart_request.
        """
        mock_speak = AsyncMock()
        handler = UpdateIntentHandler(speak_func=mock_speak)
        
        with patch("os._exit") as mock_exit:
            await handler.handle_restart_request()
            
        mock_speak.assert_awaited_once()
        mock_exit.assert_called_once_with(102)

    @patch("backend.core.supervisor.update_detector.UpdateDetector")
    async def test_check_for_updates_available(self, mock_detector_class):
        """
        Test check_for_updates when updates are available.
        """
        mock_detector = AsyncMock()
        mock_detector.check_for_updates.return_value = MagicMock(
            available=True,
            commits_behind=2,
            summary="Fixed bugs and added features",
            current_version="v1.2.3",
            remote_version="v1.2.5"
        )
        mock_detector_class.return_value = mock_detector
        
        handler = UpdateIntentHandler()
        result = await handler.check_for_updates()
        
        expected = {
            "available": True,
            "commits_behind": 2,
            "summary": "Fixed bugs and added features",
            "current": "v1.2.3",
            "latest": "v1.2.5"
        }
        assert result == expected

    @patch("backend.core.supervisor.update_detector.UpdateDetector")
    async def test_check_for_updates_not_available(self, mock_detector_class):
        """
        Test check_for_updates when no updates are available.
        """
        mock_detector = AsyncMock()
        mock_detector.check_for_updates.return_value = MagicMock(available=False)
        mock_detector_class.return_value = mock_detector
        
        handler = UpdateIntentHandler()
        result = await handler.check_for_updates()
        
        assert result == {"available": False}

    @patch("backend.core.supervisor.update_detector.UpdateDetector")
    async def test_check_for_updates_import_error(self, mock_detector_class):
        """
        Test check_for_updates when UpdateDetector import fails.
        """
        mock_detector_class.side_effect = ImportError("Module not found")
        
        handler = UpdateIntentHandler()
        result = await handler.check_for_updates()
        
        assert result == {"available": False, "error": "Update detector not installed"}

    @patch("backend.core.supervisor.update_detector.UpdateDetector")
    async def test_check_for_updates_exception(self, mock_detector_class):
        """
        Test check_for_updates when an exception occurs.
        """
        mock_detector_class.side_effect = Exception("Network error")
        
        handler = UpdateIntentHandler()
        result = await handler.check_for_updates()
        
        assert result == {"available": False, "error": "Network error"}

    @patch("backend.core.supervisor.update_intent_handler.get_voice_orchestrator")
    async def test_announce_update_status_available(self, mock_get_orchestrator):
        """
        Test announce_update_status when updates are available.
        """
        mock_speak = AsyncMock()
        handler = UpdateIntentHandler(speak_func=mock_speak)
        
        with patch.object(handler, "check_for_updates", return_value=AsyncMock(return_value={
            "available": True,
            "summary": "New features added"
        })):
            await handler.announce_update_status()
            
        mock_speak.assert_awaited_once()

    @patch("backend.core.supervisor.update_intent_handler.get_voice_orchestrator")
    async def test_announce_update_status_not_available(self, mock_get_orchestrator):
        """
        Test announce_update_status when no updates are available.
        """
        mock_speak = AsyncMock()
        handler = UpdateIntentHandler(speak_func=mock_speak)
        
        with patch.object(handler, "check_for_updates", return_value=AsyncMock(return_value={
            "available": False
        })):
            await handler.announce_update_status()
            
        mock_speak.assert_awaited_once()

    def test_register_with_event_coordinator_not_registered(self):
        """
        Test register_with_event_coordinator when not already registered.
        """
        handler = UpdateIntentHandler()
        mock_coordinator = MagicMock()
        
        # Mock event bus subscribe to avoid actual async
        mock_event_bus = MagicMock()
        mock_coordinator.event_bus = mock_event_bus
        
        handler.register_with_event_coordinator(mock_coordinator)
        
        assert handler._registered is True
        assert mock_event_bus.subscribe.call_count == 2

    def test_register_with_event_coordinator_already_registered(self):
        """
        Test register_with_event_coordinator when already registered.
        """
        handler = UpdateIntentHandler()
        handler._registered = True
        
        mock_coordinator = MagicMock()
        mock_event_bus = MagicMock()
        mock_coordinator.event_bus = mock_event_bus
        
        handler.register_with_event_coordinator(mock_coordinator)
        
        # Should not call subscribe
        assert mock_event_bus.subscribe.call_count == 0

    def test_get_update_handler_singleton(self):
        """
        Test that get_update_handler returns the same instance.
        """
        handler1 = get_update_handler()
        handler2 = get_update_handler()
        
        assert handler1 is handler2

    @patch("backend.core.supervisor.update_intent_handler.get_update_handler")
    async def test_handle_update_command(self, mock_get_handler):
        """
        Test handle_update_command convenience function.
        """
        mock_handler = AsyncMock()
        mock_get_handler.return_value = mock_handler
        
        await handle_update_command()
        
        mock_handler.handle_update_request.assert_awaited_once()

    @patch("backend.core.supervisor.update_intent_handler.get_update_handler")
    async def test_handle_rollback_command(self, mock_get_handler):
        """
        Test handle_rollback_command convenience function.
        """
        mock_handler = AsyncMock()
        mock_get_handler.return_value = mock_handler
        
        await handle_rollback_command()
        
        mock_handler.handle_rollback_request.assert_awaited_once()

    def test_is_supervised_true(self):
        """
        Test is_supervised when JARVIS_SUPERVISED is set to 1.
        """
        with patch.dict(os.environ, {"JARVIS_SUPERVISED": "1"}):
            assert is_supervised() is True

    def test_is_supervised_false(self):
        """
        Test is_supervised when JARVIS_SUPERVISED is not set to 1.
        """
        with patch.dict(os.environ, {"JARVIS_SUPERVISED": "0"}):
            assert is_supervised() is False

    def test_is_supervised_not_set(self):
        """
        Test is_supervised when JARVIS_SUPERVISED is not set.
        """
        with patch.dict(os.environ, {}, clear=True):
            assert is_supervised() is False

    def test_get_supervisor_pid_valid(self):
        """
        Test get_supervisor_pid when valid PID is provided.
        """
        with patch.dict(os.environ, {"JARVIS_SUPERVISOR_PID": "12345"}):
            assert get_supervisor_pid() == 12345

    def test_get_supervisor_pid_invalid(self):
        """
        Test get_supervisor_pid when invalid PID is provided.
        """
        with patch.dict(os.environ, {"JARVIS_SUPERVISOR_PID": "abc"}):
            assert get_supervisor_pid() is None

    def test_get_supervisor_pid_not_set(self):
        """
        Test get_supervisor_pid when JARVIS_SUPERVISOR_PID is not set.
        """
        with patch.dict(os.environ, {}, clear=True):
            assert get_supervisor_pid() is None