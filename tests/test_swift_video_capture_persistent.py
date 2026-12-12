# [Ouroboros] Modified by Ouroboros (op=op-01a16e3f-) at 2026-10-24 14:12 UTC
# Reason: `backend/vision/swift_video_capture_persistent.py` has no corresponding test module. CREATE `tests/test_swift_video_capt

from __future__ import annotations
import asyncio
import socket
import subprocess
from pathlib import Path
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

# Import the module under test
from backend.vision.swift_video_capture_persistent import (
    PersistentSwiftVideoCapture,
    start_persistent_video_capture,
    stop_persistent_video_capture,
    is_video_capturing
)


@pytest.mark.asyncio
class TestPersistentSwiftVideoCapture:
    
    def test_import_smoke(self) -> None:
        """Test that all public functions and classes can be imported."""
        assert PersistentSwiftVideoCapture is not None
        assert start_persistent_video_capture is not None
        assert stop_persistent_video_capture is not None
        assert is_video_capturing is not None
    
    @patch('backend.vision.swift_video_capture_persistent.subprocess.Popen')
    @patch('backend.vision.swift_video_capture_persistent.asyncio.sleep')
    @patch('backend.vision.swift_video_capture_persistent.PersistentSwiftVideoCapture._ping_server')
    async def test_ensure_server_running_success(self, mock_ping, mock_sleep, mock_popen) -> None:
        """Test successful server startup."""
        # Setup mocks
        mock_ping.return_value = False  # Initially not running
        mock_ping.side_effect = [False, True]  # First call returns False, second returns True
        mock_popen.return_value = MagicMock()
        
        capture = PersistentSwiftVideoCapture()
        result = await capture.ensure_server_running()
        
        assert result is True
        assert capture.server_started is True
        
    @patch('backend.vision.swift_video_capture_persistent.subprocess.Popen')
    @patch('backend.vision.swift_video_capture_persistent.asyncio.sleep')
    @patch('backend.vision.swift_video_capture_persistent.PersistentSwiftVideoCapture._ping_server')
    async def test_ensure_server_running_failure(self, mock_ping, mock_sleep, mock_popen) -> None:
        """Test server startup failure."""
        # Setup mocks
        mock_ping.return_value = False  # Initially not running
        mock_popen.return_value = MagicMock()
        
        capture = PersistentSwiftVideoCapture()
        result = await capture.ensure_server_running()
        
        assert result is False
        assert capture.server_started is False
    
    @patch('backend.vision.swift_video_capture_persistent.socket.socket')
    async def test_ping_server_success(self, mock_socket_class) -> None:
        """Test successful ping."""
        # Setup mocks
        mock_socket = MagicMock()
        mock_socket_class.return_value = mock_socket
        mock_socket.recv.return_value = b'OK:PONG'
        
        capture = PersistentSwiftVideoCapture()
        result = await capture._ping_server()
        
        assert result is True
        
    @patch('backend.vision.swift_video_capture_persistent.socket.socket')
    async def test_ping_server_failure(self, mock_socket_class) -> None:
        """Test failed ping."""
        # Setup mocks
        mock_socket = MagicMock()
        mock_socket_class.return_value = mock_socket
        mock_socket.recv.side_effect = Exception("Connection error")
        
        capture = PersistentSwiftVideoCapture()
        result = await capture._ping_server()
        
        assert result is False
    
    @patch('backend.vision.swift_video_capture_persistent.socket.socket')
    async def test_send_command_success(self, mock_socket_class) -> None:
        """Test successful command send."""
        # Setup mocks
        mock_socket = MagicMock()
        mock_socket_class.return_value = mock_socket
        mock_socket.recv.return_value = b'OK:STARTED'
        
        capture = PersistentSwiftVideoCapture()
        result = await capture._send_command('START')
        
        assert result == 'OK:STARTED'
    
    @patch('backend.vision.swift_video_capture_persistent.socket.socket')
    async def test_send_command_failure(self, mock_socket_class) -> None:
        """Test failed command send."""
        # Setup mocks
        mock_socket = MagicMock()
        mock_socket_class.return_value = mock_socket
        mock_socket.recv.side_effect = Exception("Send error")
        
        capture = PersistentSwiftVideoCapture()
        with pytest.raises(Exception):
            await capture._send_command('START')
    
    @patch('backend.vision.swift_video_capture_persistent.PersistentSwiftVideoCapture.ensure_server_running')
    @patch('backend.vision.swift_video_capture_persistent.PersistentSwiftVideoCapture._send_command')
    async def test_start_capture_success(self, mock_send, mock_ensure) -> None:
        """Test successful capture start."""
        # Setup mocks
        mock_ensure.return_value = True
        mock_send.return_value = 'OK:STARTED'
        
        capture = PersistentSwiftVideoCapture()
        result = await capture.start_capture()
        
        assert result is True
    
    @patch('backend.vision.swift_video_capture_persistent.PersistentSwiftVideoCapture.ensure_server_running')
    @patch('backend.vision.swift_video_capture_persistent.PersistentSwiftVideoCapture._send_command')
    async def test_start_capture_failure(self, mock_send, mock_ensure) -> None:
        """Test failed capture start."""
        # Setup mocks
        mock_ensure.return_value = True
        mock_send.return_value = 'ERROR:START_FAILED'
        
        capture = PersistentSwiftVideoCapture()
        result = await capture.start_capture()
        
        assert result is False
    
    @patch('backend.vision.swift_video_capture_persistent.PersistentSwiftVideoCapture._send_command')
    async def test_stop_capture_success(self, mock_send) -> None:
        """Test successful capture stop."""
        # Setup mocks
        mock_send.return_value = 'OK:STOPPED'
        
        capture = PersistentSwiftVideoCapture()
        result = await capture.stop_capture()
        
        assert result is True
    
    @patch('backend.vision.swift_video_capture_persistent.PersistentSwiftVideoCapture._send_command')
    async def test_stop_capture_failure(self, mock_send) -> None:
        """Test failed capture stop."""
        # Setup mocks
        mock_send.return_value = 'ERROR:STOP_FAILED'
        
        capture = PersistentSwiftVideoCapture()
        result = await capture.stop_capture()
        
        assert result is False
    
    @patch('backend.vision.swift_video_capture_persistent.PersistentSwiftVideoCapture._send_command')
    async def test_is_capturing_true(self, mock_send) -> None:
        """Test is_capturing returns True."""
        # Setup mocks
        mock_send.return_value = 'OK:CAPTURING=true'
        
        capture = PersistentSwiftVideoCapture()
        result = await capture.is_capturing()
        
        assert result is True
    
    @patch('backend.vision.swift_video_capture_persistent.PersistentSwiftVideoCapture._send_command')
    async def test_is_capturing_false(self, mock_send) -> None:
        """Test is_capturing returns False."""
        # Setup mocks
        mock_send.return_value = 'OK:CAPTURING=false'
        
        capture = PersistentSwiftVideoCapture()
        result = await capture.is_capturing()
        
        assert result is False
    
    @patch('backend.vision.swift_video_capture_persistent.PersistentSwiftVideoCapture._send_command')
    async def test_is_capturing_error(self, mock_send) -> None:
        """Test is_capturing handles error."""
        # Setup mocks
        mock_send.side_effect = Exception("Network error")
        
        capture = PersistentSwiftVideoCapture()
        result = await capture.is_capturing()
        
        assert result is False
    
    def test_cleanup(self) -> None:
        """Test cleanup method."""
        # Setup mocks
        mock_process = MagicMock()
        capture = PersistentSwiftVideoCapture()
        capture.server_process = mock_process
        capture.server_started = True
        
        capture.cleanup()
        
        assert capture.server_process is None
        assert capture.server_started is False
