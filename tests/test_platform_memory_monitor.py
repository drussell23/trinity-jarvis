# [Ouroboros] Modified by Ouroboros (op=op-01a1695c-) at 2026-10-23 15:26 UTC
# Reason: `backend/core/platform_memory_monitor.py` has no corresponding test module. CREATE `tests/test_platform_memory_monitor.p

import asyncio
import time
from unittest.mock import AsyncMock, patch, MagicMock

from backend.core.platform_memory_monitor import (
    MemoryPressureSnapshot,
    PlatformMemoryMonitor,
    get_memory_monitor,
    get_memory_snapshot,
    test_memory_monitor,
)

class TestPlatformMemoryMonitor:

    def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        # This is a smoke test - if we get here, import worked
        assert PlatformMemoryMonitor is not None
        assert MemoryPressureSnapshot is not None
        assert get_memory_monitor is not None
        assert get_memory_snapshot is not None
        assert test_memory_monitor is not None

    def test_get_memory_monitor_singleton(self):
        """Test that get_memory_monitor returns the same instance."""
        system1 = get_memory_monitor()
        system2 = get_memory_monitor()
        assert system1 is system2

    def test_capture_snapshot_sync(self):
        """Test synchronous capture_snapshot method."""
        monitor = get_memory_monitor()
        
        # Mock the async method to return a known snapshot
        mock_snapshot = MemoryPressureSnapshot(
            timestamp=asyncio.run(get_memory_snapshot()).timestamp,
            platform="darwin",
            total_gb=16.0,
            available_gb=4.0,
            used_gb=12.0,
            usage_percent=75.0,
        )
        
        with patch.object(monitor, 'get_memory_pressure', new_callable=AsyncMock) as mock_get:
            mock_get.return_value = mock_snapshot
            
            # Test sync capture
            result = monitor.capture_snapshot()
            assert isinstance(result, MemoryPressureSnapshot)
            assert result.total_gb == 16.0
            assert result.available_gb == 4.0





    async def test_fallback_pressure_detection(self):
        """Test fallback pressure detection for unknown platforms."""
        monitor = get_memory_monitor()
        
        # Mock psutil
        with patch('psutil.virtual_memory') as mock_psutil:
            mock_psutil.return_value.total = 16 * (1024**3)
            mock_psutil.return_value.available = 4 * (1024**3)
            mock_psutil.return_value.used = 12 * (1024**3)
            mock_psutil.return_value.percent = 75.0
            
            # Force unknown platform
            original_platform = monitor.platform
            monitor.platform = 'unknown'
            monitor.is_macos = False
            monitor.is_linux = False
            
            try:
                result = await monitor.get_memory_pressure()
                assert isinstance(result, MemoryPressureSnapshot)
                # Should have fallback logic applied
                assert result.pressure_level in ['normal', 'elevated', 'high', 'critical']
            finally:
                # Restore platform
                monitor.platform = original_platform
                monitor.is_macos = original_platform == 'darwin'
                monitor.is_linux = original_platform == 'linux'
