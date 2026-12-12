# [Ouroboros] Modified by Ouroboros (op=op-01a15737-) at 2026-10-20 02:52 UTC
# Reason: `backend/macos_helper/system_event_monitor.py` has no corresponding test module. CREATE `tests/test_system_event_monitor

import asyncio
import os
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

# Import the module under test
from backend.macos_helper.system_event_monitor import (
    ToolUnavailable,
    MonitorConfig,
    SystemEventMonitor,
    get_system_event_monitor,
    stop_system_event_monitor,
)


class TestSystemEventMonitor:
    def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        assert SystemEventMonitor is not None
        assert MonitorConfig is not None
        assert get_system_event_monitor is not None
        assert stop_system_event_monitor is not None

    @pytest.mark.asyncio
    async def test_get_system_event_monitor_singleton(self):
        """Test that get_system_event_monitor returns the same instance."""
        monitor1 = await get_system_event_monitor(auto_start=False)
        monitor2 = await get_system_event_monitor(auto_start=False)
        assert monitor1 is monitor2


    @pytest.mark.asyncio
    async def test_stop_system_event_monitor(self):
        """Test that stop_system_event_monitor works correctly."""
        # Mock the global instance to avoid side effects
        with patch('backend.macos_helper.system_event_monitor._system_event_monitor') as mock_monitor:
            mock_monitor.stop = AsyncMock()
            await stop_system_event_monitor()
            mock_monitor.stop.assert_called_once()

    def test_monitor_config_defaults(self):
        """Test that MonitorConfig has correct default values."""
        config = MonitorConfig()
        assert config.window_poll_interval_ms == 100
        assert config.space_poll_interval_ms == 250
        assert config.idle_poll_interval_ms == 5000
        assert config.enable_app_monitoring is True
        assert config.enable_window_monitoring is True
        assert config.enable_space_monitoring is True
        assert config.enable_system_state_monitoring is True
        assert config.enable_idle_monitoring is True
        assert config.use_yabai_if_available is True
        assert config.yabai_path == "/opt/homebrew/bin/yabai"
        assert config.idle_threshold_seconds == 300.0
        assert config.short_idle_threshold_seconds == 30.0
        assert config.enable_event_batching is True
        assert config.batch_window_ms == 50

    @pytest.mark.asyncio
    async def test_system_event_monitor_init(self):
        """Test SystemEventMonitor initialization."""
        monitor = SystemEventMonitor()
        assert monitor.config is not None
        assert monitor._running is False
        assert monitor._tasks == []
        assert monitor._tool_paths == {}
        assert monitor._loop_task_names == set()
        assert monitor._startup_state == "idle"
        assert monitor._startup_error is None
        assert monitor._startup_phase == "idle"
        assert monitor._startup_progress == 0.0
        assert monitor._startup_started_at is None
        assert monitor._startup_completed_at is None
        assert monitor._startup_forecast_ready_at is None
        assert monitor._startup_phase_estimates_seconds == {}
        assert monitor._startup_phase_results == {}
        assert monitor._startup_task is None


    @pytest.mark.asyncio
    async def test_system_event_monitor_get_status(self):
        """Test SystemEventMonitor get_status method."""
        monitor = SystemEventMonitor()
        status = monitor.get_status()
        assert isinstance(status, dict)
        assert 'running' in status
        assert 'startup_state' in status
        assert 'startup_phase' in status
        
    @pytest.mark.asyncio
    async def test_system_event_monitor_get_running_apps(self):
        """Test SystemEventMonitor get_running_apps method."""
        monitor = SystemEventMonitor()
        apps = monitor.get_running_apps()
        assert isinstance(apps, dict)

    @pytest.mark.asyncio
    async def test_system_event_monitor_get_focused_window(self):
        """Test SystemEventMonitor get_focused_window method."""
        monitor = SystemEventMonitor()
        window = monitor.get_focused_window()
        assert window is None  # Initially no focused window

    @pytest.mark.asyncio
    async def test_tool_unavailable_exception(self):
        """Test ToolUnavailable exception behavior."""
        with pytest.raises(ToolUnavailable):
            raise ToolUnavailable("test tool")

    @pytest.mark.asyncio
    async def test_run_subprocess_with_timeout(self):
        """Test _run_subprocess method with timeout handling."""
        monitor = SystemEventMonitor()
        
        # Mock subprocess to simulate timeout
        with patch.object(monitor, '_resolve_tool', return_value='/bin/true'):
            with patch('asyncio.wait_for', side_effect=asyncio.TimeoutError):
                with pytest.raises(asyncio.TimeoutError):
                    await monitor._run_subprocess('/bin/true', timeout_seconds=0.1)

    @pytest.mark.asyncio
    async def test_run_subprocess_tool_unavailable(self):
        """Test _run_subprocess method when tool is unavailable."""
        monitor = SystemEventMonitor()
        
        # Mock subprocess to return None (tool not found)
        with patch.object(monitor, '_resolve_tool', return_value=None):
            with pytest.raises(ToolUnavailable):
                await monitor._run_subprocess('/bin/false')

    @pytest.mark.asyncio
    async def test_resolve_tool(self):
        """Test _resolve_tool method."""
        monitor = SystemEventMonitor()
        
        # Test with a tool that exists
        with patch('asyncio.to_thread', return_value='/bin/ls'):
            result = await monitor._resolve_tool('ls')
            assert result == '/bin/ls'
            
        # Test with a tool that doesn't exist
        with patch('asyncio.to_thread', return_value=None):
            result = await monitor._resolve_tool('nonexistent_tool')
            assert result is None

    @pytest.mark.asyncio
    async def test_end_loop_without(self):
        """Test _end_loop_without method."""
        monitor = SystemEventMonitor()
        
        # Create a mock task
        task = MagicMock()
        task.get_name.return_value = 'test_task'
        
        # Mock the task to be in loop_task_names
        monitor._loop_task_names.add('test_task')
        
        # This should cancel the task
        with patch('asyncio.current_task', return_value=task):
            monitor._end_loop_without('test_tool')
            task.cancel.assert_called_once()

    @pytest.mark.asyncio
    async def test_cancel_tasks_by_name(self):
        """Test _cancel_tasks_by_name method."""
        monitor = SystemEventMonitor()
        
        # Create a mock task and register it
        task = MagicMock()
        task.get_name.return_value = 'test_task'
        task.done.return_value = False
        
        monitor._register_task(task)
        
        await monitor._cancel_tasks_by_name('test_task')
        assert task.cancel.called
