# [Ouroboros] Modified by Ouroboros (op=op-01a16e07-) at 2026-10-24 13:12 UTC
# Reason: `backend/vision/swift_video_bridge.py` has no corresponding test module. CREATE `tests/test_swift_video_bridge.py` conta

from __future__ import annotations
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from backend.vision.swift_video_bridge import (
    SwiftCaptureConfig,
    SwiftVideoBridge,
    check_screen_recording_permission,
    request_screen_recording_permission,
    start_swift_video_capture,
    stop_swift_video_capture,
)


def test_import_smoke_test():
    """Ensure all public imports work correctly."""
    assert SwiftCaptureConfig
    assert SwiftVideoBridge
    assert check_screen_recording_permission
    assert request_screen_recording_permission
    assert start_swift_video_capture
    assert stop_swift_video_capture


async def test_swift_capture_config_from_env():
    """Test creating config from environment variables."""
    with patch.dict('os.environ', {
        'VIDEO_CAPTURE_DISPLAY_ID': '1',
        'VIDEO_CAPTURE_FPS': '60',
        'VIDEO_CAPTURE_RESOLUTION': '3840x2160',
        'VIDEO_CAPTURE_OUTPUT_PATH': '/tmp/output.mp4'
    }):
        config = SwiftCaptureConfig.from_env()
        assert config.display_id == 1
        assert config.fps == 60
        assert config.resolution == '3840x2160'
        assert config.output_path == '/tmp/output.mp4'




async def test_ensure_swift_available_success():
    """Test successful Swift availability check."""
    with patch('subprocess.run') as mock_run:
        mock_run.return_value = MagicMock(returncode=0, stdout=b'Swift version 5.7.0')
        bridge = SwiftVideoBridge()
        assert bridge._ensure_swift_available() is True


async def test_ensure_swift_available_failure():
    """Test failed Swift availability check."""
    with patch('subprocess.run') as mock_run:
        mock_run.side_effect = Exception("Swift not found")
        bridge = SwiftVideoBridge()
        assert bridge._ensure_swift_available() is False


async def test_compile_swift_module_success():
    """Test successful Swift module compilation."""
    with patch('subprocess.run') as mock_run, \
         patch.object(Path, 'exists', return_value=False), \
         patch.object(SwiftVideoBridge, '_ensure_swift_available', return_value=True):
        
        mock_run.return_value = MagicMock(returncode=0, stdout=b'', stderr=b'')
        bridge = SwiftVideoBridge()
        assert bridge._compile_swift_module() is True
        assert bridge.is_compiled is True


async def test_compile_swift_module_failure():
    """Test failed Swift module compilation."""
    with patch('subprocess.run') as mock_run, \
         patch.object(Path, 'exists', return_value=False), \
         patch.object(SwiftVideoBridge, '_ensure_swift_available', return_value=True):
        
        mock_run.return_value = MagicMock(returncode=1, stdout=b'', stderr=b'Compilation error')
        bridge = SwiftVideoBridge()
        assert bridge._compile_swift_module() is False
        assert bridge.is_compiled is False


async def test_prepare_environment():
    """Test environment variable preparation."""
    config = SwiftCaptureConfig(
        display_id=2,
        fps=24,
        resolution='1280x720',
        output_path='/tmp/test.mp4'
    )
    bridge = SwiftVideoBridge(config)
    env = bridge._prepare_environment()
    
    assert env['VIDEO_CAPTURE_DISPLAY_ID'] == '2'
    assert env['VIDEO_CAPTURE_FPS'] == '24'
    assert env['VIDEO_CAPTURE_RESOLUTION'] == '1280x720'
    assert env['VIDEO_CAPTURE_OUTPUT_PATH'] == '/tmp/test.mp4'


async def test_run_swift_command_success():
    """Test successful Swift command execution."""
    with patch('asyncio.create_subprocess_exec') as mock_create_subprocess, \
         patch.object(Path, 'exists', return_value=True):
        
        mock_process = AsyncMock()
        mock_process.communicate = AsyncMock(return_value=(b'{"success": true}', b''))
        mock_process.returncode = 0
        mock_create_subprocess.return_value = mock_process
        
        bridge = SwiftVideoBridge()
        result = await bridge._run_swift_command('test-command')
        
        assert result['success'] is True


async def test_run_swift_command_failure():
    """Test failed Swift command execution."""
    with patch('asyncio.create_subprocess_exec') as mock_create_subprocess, \
         patch.object(Path, 'exists', return_value=True):
        
        mock_process = AsyncMock()
        mock_process.communicate = AsyncMock(return_value=(b'{"success": false, "error": "test error"}', b''))
        mock_process.returncode = 1
        mock_create_subprocess.return_value = mock_process
        
        bridge = SwiftVideoBridge()
        result = await bridge._run_swift_command('test-command')
        
        assert result['success'] is False
        assert result['error'] == 'test error'


async def test_run_swift_command_invalid_json():
    """Test Swift command with invalid JSON response."""
    with patch('asyncio.create_subprocess_exec') as mock_create_subprocess, \
         patch.object(Path, 'exists', return_value=True):
        
        mock_process = AsyncMock()
        mock_process.communicate = AsyncMock(return_value=(b'invalid json', b''))
        mock_process.returncode = 0
        mock_create_subprocess.return_value = mock_process
        
        bridge = SwiftVideoBridge()
        result = await bridge._run_swift_command('test-command')
        
        assert result['success'] is False
        assert 'Invalid response' in result['error']


























