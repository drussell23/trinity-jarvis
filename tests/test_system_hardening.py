# [Ouroboros] Modified by Ouroboros (op=op-01a1699d-) at 2026-10-23 16:37 UTC
# Reason: `backend/core/system_hardening.py` has no corresponding test module. CREATE `tests/test_system_hardening.py` containing 

"""
System Hardening - Test Suite
=============================

Tests for backend/core/system_hardening.py.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.system_hardening import (
    CriticalDirectoryManager,
    GracefulShutdownManager,
    HardeningConfig,
    ResourceGuard,
    ShutdownPhase,
    get_resource_guard,
    get_shutdown_manager,
    initialize_critical_directories,
)


def test_import_smoke_test() -> None:
    """Test that all public symbols can be imported."""
    # This test ensures no import errors in the module
    assert CriticalDirectoryManager is not None
    assert GracefulShutdownManager is not None
    assert HardeningConfig is not None
    assert ResourceGuard is not None
    assert ShutdownPhase is not None
    assert get_resource_guard is not None
    assert get_shutdown_manager is not None
    assert initialize_critical_directories is not None


@pytest.mark.asyncio
async def test_initialize_critical_directories() -> None:
    """Test that critical directories are initialized correctly."""
    # Mock the directory creation to avoid actual filesystem I/O
    with patch("backend.core.system_hardening.CriticalDirectoryManager._create_directory_atomic") as mock_mkdir:
        mock_mkdir.return_value = asyncio.sleep(0.01)
        
        results = await initialize_critical_directories()
        assert isinstance(results, dict)
        assert len(results) > 0
        # Check that all expected directories are in the results
        for dir_name in CriticalDirectoryManager.CRITICAL_DIRS:
            assert dir_name in results


@pytest.mark.asyncio
async def test_critical_directory_manager_initialize_all() -> None:
    """Test CriticalDirectoryManager.initialize_all with mocked directory creation."""
    config = HardeningConfig()
    manager = CriticalDirectoryManager(config)
    
    # Mock the _create_directory_atomic method to avoid actual filesystem I/O
    with patch.object(manager, "_create_directory_atomic", new_callable=AsyncMock) as mock_mkdir:
        mock_mkdir.return_value = None
        
        results = await manager.initialize_all()
        assert isinstance(results, dict)
        assert len(results) == len(CriticalDirectoryManager.CRITICAL_DIRS)
        
        # All directories should be marked as successful
        for dir_name, success in results.items():
            assert success is True


@pytest.mark.asyncio
async def test_critical_directory_manager_cleanup_stale_files() -> None:
    """Test cleanup_stale_files method with mocked file operations."""
    config = HardeningConfig()
    manager = CriticalDirectoryManager(config)
    
    # Mock path operations to avoid actual filesystem I/O
    with patch("pathlib.Path.exists", return_value=True), \
         patch("pathlib.Path.iterdir") as mock_iterdir, \
         patch("pathlib.Path.stat") as mock_stat, \
         patch("backend.core.system_hardening.asyncio.to_thread") as mock_to_thread:
        
        # Setup mock return values
        mock_iterdir.return_value = []
        mock_stat.return_value.st_mtime = 0  # Old timestamp
        mock_to_thread.side_effect = lambda func, *args: func(*args)
        
        cleaned_count = await manager.cleanup_stale_files()
        assert isinstance(cleaned_count, int)
        assert cleaned_count >= 0


def test_critical_directory_manager_verify_all_exist() -> None:
    """Test verify_all_exist method."""
    config = HardeningConfig()
    manager = CriticalDirectoryManager(config)
    
    results = manager.verify_all_exist()
    assert isinstance(results, dict)
    assert len(results) == len(CriticalDirectoryManager.CRITICAL_DIRS)
    
    # All should be False (no real directories exist in test)
    for dir_name, exists in results.items():
        assert isinstance(exists, bool)


@pytest.mark.asyncio
async def test_graceful_shutdown_manager_register_hook() -> None:
    """Test registration of shutdown hooks."""
    manager = GracefulShutdownManager()
    
    # Define a mock callback
    async def mock_callback():
        pass
    
    # Register hook
    manager.register_hook("test_hook", mock_callback)
    
    assert len(manager._hooks) == 1
    hook = manager._hooks[0]
    assert hook.name == "test_hook"
    assert hook.callback is mock_callback
    assert hook.phase == ShutdownPhase.CLEANUP
    assert hook.timeout == 10.0
    assert hook.priority == 0


@pytest.mark.asyncio
async def test_graceful_shutdown_manager_unregister_hook() -> None:
    """Test unregistration of shutdown hooks."""
    manager = GracefulShutdownManager()
    
    # Define a mock callback
    async def mock_callback():
        pass
    
    # Register hook
    manager.register_hook("test_hook", mock_callback)
    assert len(manager._hooks) == 1
    
    # Unregister hook
    result = manager.unregister_hook("test_hook")
    assert result is True
    assert len(manager._hooks) == 0


@pytest.mark.asyncio
async def test_graceful_shutdown_manager_is_shutdown_requested() -> None:
    """Test shutdown requested check."""
    manager = GracefulShutdownManager()
    
    # Initially should be False
    assert manager.is_shutdown_requested() is False
    
    # After installing handlers, it should still be False
    loop = asyncio.get_event_loop()
    manager.install_signal_handlers(loop)
    assert manager.is_shutdown_requested() is False
    
    # Cleanup
    manager.restore_signal_handlers()


@pytest.mark.asyncio
async def test_resource_guard_tracking() -> None:
    """Test resource tracking functionality."""
    guard = ResourceGuard()
    
    # Test file tracking
    guard.track_file(123)
    guard.untrack_file(123)
    
    # Test process tracking
    guard.track_process(456)
    guard.untrack_process(456)
    
    # Stats should be accessible
    stats = guard.get_stats()
    assert isinstance(stats, dict)


@pytest.mark.asyncio
async def test_get_shutdown_manager_singleton() -> None:
    """Test that get_shutdown_manager returns the same instance."""
    manager1 = get_shutdown_manager()
    manager2 = get_shutdown_manager()
    
    assert manager1 is manager2


@pytest.mark.asyncio
async def test_get_resource_guard_singleton() -> None:
    """Test that get_resource_guard returns the same instance."""
    guard1 = get_resource_guard()
    guard2 = get_resource_guard()
    
    assert guard1 is guard2
