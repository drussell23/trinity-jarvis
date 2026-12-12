# [Ouroboros] Modified by Ouroboros (op=op-01a16e44-) at 2026-10-24 14:17 UTC
# Reason: `backend/vision/macos_memory_manager.py` has no corresponding test module. CREATE `tests/test_macos_memory_manager.py` c

import asyncio
import logging
import os
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.vision.macos_memory_manager import (
    MemoryConfig,
    MemoryPressure,
    MacOSMemoryManager,
    get_memory_manager,
)


class TestMacOSMemoryManager:
    @pytest.fixture
    def mock_psutil(self):
        with patch("backend.vision.macos_memory_manager.psutil") as mock:
            # Mock virtual memory
            vm = MagicMock()
            vm.total = 16 * (1024**3)
            vm.available = 8 * (1024**3)
            vm.percent = 50.0
            vm.used = 8 * (1024**3)
            vm.cached = 2 * (1024**3)
            vm.wired = 4 * (1024**3)
            mock.virtual_memory.return_value = vm

            # Mock swap memory
            swap = MagicMock()
            swap.used = 0
            mock.swap_memory.return_value = swap

            yield mock

    @pytest.fixture
    def mock_asyncio(self):
        with patch("backend.vision.macos_memory_manager.asyncio") as mock:
            yield mock

    @pytest.fixture
    def mock_subprocess(self):
        with patch("backend.vision.macos_memory_manager.asyncio.create_subprocess_exec") as mock:
            yield mock

    @pytest.fixture
    def memory_manager(self):
        return MacOSMemoryManager()

    def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        assert get_memory_manager() is not None

    def test_init_default_config(self, memory_manager):
        """Test default initialization behavior."""
        assert memory_manager.config.enable_adaptive_management is True
        assert memory_manager.current_pressure == MemoryPressure.UNKNOWN
        assert memory_manager._monitoring_task is None
        assert memory_manager._pressure_callbacks == []

    def test_init_with_config(self):
        """Test initialization with custom config."""
        config = MemoryConfig(
            enable_adaptive_management=False,
            cache_size_green=1000,
            cache_size_yellow=500,
            cache_size_red=100,
            quality_green="high",
            quality_yellow="medium",
            quality_red="low",
            pressure_check_interval=10,
        )
        manager = MacOSMemoryManager(config)
        assert manager.config == config

    def test_get_recommended_cache_size(self, memory_manager):
        """Test cache size recommendations based on pressure."""
        # GREEN pressure
        memory_manager.current_pressure = MemoryPressure.GREEN
        assert memory_manager.get_recommended_cache_size() == memory_manager.config.cache_size_green

        # YELLOW pressure
        memory_manager.current_pressure = MemoryPressure.YELLOW
        assert memory_manager.get_recommended_cache_size() == memory_manager.config.cache_size_yellow

        # RED pressure
        memory_manager.current_pressure = MemoryPressure.RED
        assert memory_manager.get_recommended_cache_size() == memory_manager.config.cache_size_red

        # UNKNOWN pressure (should default to yellow)
        memory_manager.current_pressure = MemoryPressure.UNKNOWN
        assert memory_manager.get_recommended_cache_size() == memory_manager.config.cache_size_yellow

    def test_get_recommended_quality(self, memory_manager):
        """Test quality recommendations based on pressure."""
        # GREEN pressure
        memory_manager.current_pressure = MemoryPressure.GREEN
        assert memory_manager.get_recommended_quality() == memory_manager.config.quality_green

        # YELLOW pressure
        memory_manager.current_pressure = MemoryPressure.YELLOW
        assert memory_manager.get_recommended_quality() == memory_manager.config.quality_yellow

        # RED pressure
        memory_manager.current_pressure = MemoryPressure.RED
        assert memory_manager.get_recommended_quality() == memory_manager.config.quality_red

        # UNKNOWN pressure (should default to yellow)
        memory_manager.current_pressure = MemoryPressure.UNKNOWN
        assert memory_manager.get_recommended_quality() == memory_manager.config.quality_yellow

    def test_should_monitor_all_spaces(self, memory_manager):
        """Test space monitoring logic based on pressure."""
        # When adaptive management is disabled, should always return True
        memory_manager.config.enable_adaptive_management = False
        assert memory_manager.should_monitor_all_spaces() is True

        # When adaptive management is enabled and no specific spaces configured
        memory_manager.config.enable_adaptive_management = True
        memory_manager.config.monitored_spaces = []
        
        # With monitor_active_only_on_pressure=True, should return True only on GREEN pressure
        memory_manager.config.monitor_active_only_on_pressure = True
        memory_manager.current_pressure = MemoryPressure.GREEN
        assert memory_manager.should_monitor_all_spaces() is True
        
        memory_manager.current_pressure = MemoryPressure.YELLOW
        assert memory_manager.should_monitor_all_spaces() is False
        
        memory_manager.current_pressure = MemoryPressure.RED
        assert memory_manager.should_monitor_all_spaces() is False

        # With monitor_active_only_on_pressure=False, should return True always
        memory_manager.config.monitor_active_only_on_pressure = False
        memory_manager.current_pressure = MemoryPressure.YELLOW
        assert memory_manager.should_monitor_all_spaces() is True

        # When specific spaces are configured, should return False
        memory_manager.config.monitored_spaces = [1, 2]
        assert memory_manager.should_monitor_all_spaces() is False

    def test_register_pressure_callback(self, memory_manager):
        """Test registering pressure change callbacks."""
        def dummy_callback(pressure, stats):
            pass

        memory_manager.register_pressure_callback(dummy_callback)
        assert len(memory_manager._pressure_callbacks) == 1
        assert memory_manager._pressure_callbacks[0] is dummy_callback

    @patch("backend.vision.macos_memory_manager.logger")
    async def test_check_pressure_success(self, mock_logger, memory_manager, mock_psutil, mock_subprocess):
        """Test successful pressure check."""
        # Mock subprocess to return normal pressure
        mock_subprocess.return_value.communicate = AsyncMock(return_value=(b"level: 1\nnormal", b"")
        )
        
        result = await memory_manager.check_pressure()
        assert result == MemoryPressure.GREEN
        assert memory_manager.current_pressure == MemoryPressure.GREEN

    @patch("backend.vision.macos_memory_manager.logger")
    async def test_check_pressure_error(self, mock_logger, memory_manager):
        """Test pressure check when it fails."""
        with patch.object(memory_manager, "_get_memory_stats", side_effect=Exception("test error")):
            result = await memory_manager.check_pressure()
            assert result == MemoryPressure.UNKNOWN

    @patch("backend.vision.macos_memory_manager.logger")
    async def test_get_memory_stats_with_fallback(self, mock_logger, memory_manager, mock_psutil):
        """Test getting memory stats with fallback logic."""
        # Mock subprocess to fail (simulate no memory_pressure command)
        mock_subprocess = patch.object(
            memory_manager,
            "_get_macos_pressure_level",
            side_effect=FileNotFoundError("memory_pressure not found")
        )
        
        with mock_subprocess:
            stats = await memory_manager._get_memory_stats()
            assert stats.pressure == MemoryPressure.UNKNOWN
            assert stats.total_gb == 16.0
            assert stats.available_gb == 8.0
            assert stats.used_percent == 50.0

    @patch("backend.vision.macos_memory_manager.logger")
    async def test_get_macos_pressure_level_success(self, mock_logger, memory_manager, mock_subprocess):
        """Test successful macOS pressure level check."""
        mock_subprocess.return_value.communicate = AsyncMock(return_value=(b"level: 2\nwarn", b"")
        )
        result = await memory_manager._get_macos_pressure_level()
        assert result == "warn"

    @patch("backend.vision.macos_memory_manager.logger")
    async def test_get_macos_pressure_level_fallback(self, mock_logger, memory_manager, mock_subprocess):
        """Test fallback pressure check."""
        mock_subprocess.side_effect = [FileNotFoundError("memory_pressure not found"), None]
        
        # Mock vm_stat to return something
        with patch.object(memory_manager, "_fallback_pressure_check", return_value="normal"):
            result = await memory_manager._get_macos_pressure_level()
            assert result == "normal"

    @patch("backend.vision.macos_memory_manager.logger")
    async def test_fallback_pressure_check_success(self, mock_logger, memory_manager, mock_subprocess):
        """Test successful fallback pressure check."""
        mock_subprocess.return_value.communicate = AsyncMock(return_value=(b"Pages active:", b"")
        )
        result = await memory_manager._fallback_pressure_check()
        assert result == "normal"

    @patch("backend.vision.macos_memory_manager.logger")
    async def test_fallback_pressure_check_error(self, mock_logger, memory_manager, mock_subprocess):
        """Test fallback pressure check when it fails."""
        mock_subprocess.return_value.communicate = AsyncMock(side_effect=Exception("test error"))
        result = await memory_manager._fallback_pressure_check()
        assert result == "unknown"

    async def test_get_stats_summary(self, memory_manager):
        """Test getting stats summary."""
        # Test when no stats exist
        summary = memory_manager.get_stats_summary()
        assert summary["status"] == "not_initialized"

        # Test with mock stats
        from backend.vision.macos_memory_manager import MemoryStats
        stats = MemoryStats(
            pressure=MemoryPressure.GREEN,
            total_gb=16.0,
            available_gb=8.0,
            used_percent=50.0,
            app_memory_gb=4.0,
            wired_memory_gb=2.0,
            compressed_gb=0.0,
            swap_used_gb=0.0,
        )
        memory_manager.last_stats = stats
        memory_manager.current_pressure = MemoryPressure.GREEN

        summary = memory_manager.get_stats_summary()
        assert summary["pressure"] == "normal"
        assert summary["total_gb"] == 16.0
        assert summary["available_gb"] == 8.0
        assert summary["used_percent"] == 50.0
        assert summary["recommended_cache_mb"] == memory_manager.config.cache_size_green
        assert summary["recommended_quality"] == memory_manager.config.quality_green
