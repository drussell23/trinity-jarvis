# [Ouroboros] Modified by Ouroboros (op=op-01a121f9-) at 2026-10-09 18:45 UTC
# Reason: `backend/api/vision_command_handler.py` has no corresponding test module. CREATE `tests/test_vision_command_handler.py` 

import asyncio
from unittest.mock import MagicMock, patch, AsyncMock
import pytest
from backend.api.vision_command_handler import (
    VisionCommandHandler,
    VisionDescribeResult,
    WebSocketLogger,
    get_vision_command_handler
)
from datetime import datetime


class TestVisionCommandHandler:
    def test_import_smoke(self):
        """Test that the module can be imported without errors"""
        assert get_vision_command_handler() is not None

    def test_init(self):
        """Test VisionCommandHandler initialization"""
        handler = VisionCommandHandler()
        assert isinstance(handler, VisionCommandHandler)
        assert hasattr(handler, 'intelligence')
        assert hasattr(handler, 'monitoring_active')

    def test_vision_describe_result(self):
        """Test VisionDescribeResult class functionality"""
        result = VisionDescribeResult(
            success=True,
            description="test description",
            data={"key": "value"},
            error=None,
            confidence=0.9
        )
        
        assert result.success is True
        assert result.description == "test description"
        assert result.data == {"key": "value"}
        assert result.error is None
        assert result.confidence == 0.9




    @pytest.mark.asyncio
    async def test_handle_command_timeout(self):
        """Test handle_command with timeout"""
        handler = VisionCommandHandler()
        
        # Mock the internal command handler to raise timeout
        with patch.object(handler, '_handle_command_internal', side_effect=asyncio.TimeoutError()):
            result = await handler.handle_command("test command", timeout=1.0)
            
            assert result["handled"] is True
            assert "timeout" in result
            assert result["error"] is True
            assert result["pure_intelligence"] is True

    @pytest.mark.asyncio
    async def test_handle_command_exception(self):
        """Test handle_command with general exception"""
        handler = VisionCommandHandler()
        
        # Mock the internal command handler to raise an exception
        with patch.object(handler, '_handle_command_internal', side_effect=Exception("General error")):
            result = await handler.handle_command("test command")
            
            assert result["handled"] is True
            assert "exception" in result
            assert result["error"] is True
            assert result["pure_intelligence"] is True



    @pytest.mark.asyncio
    @pytest.mark.parametrize("raised, error", [
        (Exception("Analysis failed"), "Analysis failed"),
        (RuntimeError("the frame could not be read"), "the frame could not be read"),
    ])
    async def test_describe_screen_exception(self, raised, error):
        """An analysis that fails is a failed description that says why --
        never a success. The failure is raised where ``describe_screen``
        asks (its own ``analyze_screen``), so nothing reaches the real
        screen: the test once patched ``intelligence.analyze_screen``, which
        ``describe_screen`` does not call, and the real analysis ran -- its
        answer depended on whether yabai could be asked on this Mac."""
        handler = VisionCommandHandler()
        with patch.object(handler, "analyze_screen", AsyncMock(side_effect=raised)) as analyse:
            result = await handler.describe_screen({"query": "what is on screen?"})

        analyse.assert_awaited_once_with("what is on screen?")
        assert isinstance(result, VisionDescribeResult)
        assert result.success is False and result.error == error
        assert error in result.description and result.confidence == 0.0

    @pytest.mark.asyncio
    async def test_describe_screen_with_no_vision_lane_says_so(self):
        from backend.api.vision_command_handler import VisionLaneUnavailable

        handler = VisionCommandHandler()
        with patch.object(handler, "analyze_screen",
                          AsyncMock(side_effect=VisionLaneUnavailable("no lane", "not configured"))):
            result = await handler.describe_screen()
        assert result.success is False and result.error == "vision_lane_unavailable"
        assert "no vision model is available" in result.description

    @pytest.mark.asyncio
    async def test_describe_screen_that_overruns_its_time_says_so(self):
        handler = VisionCommandHandler()

        async def slow(_query):
            await asyncio.sleep(5)
        with patch.object(handler, "analyze_screen", slow):
            result = await handler.describe_screen({"timeout": 0.1})
        assert result.success is False and result.error == "timeout"
        assert "0.1s" in result.description

    @pytest.mark.asyncio
    async def test_describe_screen_of_a_frame_in_hand_that_fails_is_a_failure(self):
        handler = VisionCommandHandler()
        handler.intelligence = MagicMock()
        handler.intelligence.understand_and_respond = AsyncMock(side_effect=Exception("model error"))
        with patch.object(handler, "analyze_screen", AsyncMock()) as live:
            result = await handler.describe_screen({"screenshot": object(), "query": "read it"})
        live.assert_not_awaited()                     # the frame in hand is read, not the screen
        assert result.success is False and result.error == "model error"


    @pytest.mark.asyncio
    async def test_get_vision_command_handler_singleton(self):
        """Test that get_vision_command_handler returns the same instance"""
        handler1 = get_vision_command_handler()
        handler2 = get_vision_command_handler()
        
        assert handler1 is handler2

    @pytest.mark.asyncio
    async def test_websocket_logger(self):
        """Test WebSocketLogger functionality"""
        logger = WebSocketLogger()
        
        # Test setting callback
        mock_callback = AsyncMock()
        logger.set_websocket_callback(mock_callback)
        
        # Test logging
        await logger.log("test message", "info")
        
        assert mock_callback.called

    @pytest.mark.asyncio
    async def test_websocket_logger_error(self):
        """Test WebSocketLogger error handling"""
        logger = WebSocketLogger()
        
        # Test with broken callback
        mock_callback = AsyncMock(side_effect=Exception("WebSocket error"))
        logger.set_websocket_callback(mock_callback)
        
        # Should not raise exception
        await logger.log("test message", "error")
        
        # Should still log to console
        assert mock_callback.called