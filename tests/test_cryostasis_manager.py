# [Ouroboros] Modified by Ouroboros (op=op-01a16dca-) at 2026-10-24 12:05 UTC
# Reason: `backend/system/cryostasis_manager.py` has no corresponding test module. CREATE `tests/test_cryostasis_manager.py` conta

import asyncio
import json
import logging
import os
import signal
import time
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.system.cryostasis_manager import (
    CryostasisManager,
    FrozenAppState,
    get_cryostasis_manager,
    freeze_app,
    thaw_app,
    is_app_frozen,
    ensure_app_thawed,
)

class TestCryostasisManager:
    @pytest.fixture
    def cryostasis_manager(self):
        # Create a fresh instance for each test
        manager = CryostasisManager()
        # Reset the singleton instance to avoid state leakage between tests
        manager._instance = None
        return get_cryostasis_manager()

    async def test_import_smoke(self):
        """Verify the module can be imported without errors."""
        from backend.system.cryostasis_manager import (
            CryostasisManager,
            FrozenAppState,
            get_cryostasis_manager,
            freeze_app,
            thaw_app,
            is_app_frozen,
            ensure_app_thawed,
        )

        # All these should be accessible
        assert CryostasisManager is not None
        assert FrozenAppState is not None
        assert get_cryostasis_manager is not None
        assert freeze_app is not None
        assert thaw_app is not None
        assert is_app_frozen is not None
        assert ensure_app_thawed is not None

    async def test_get_cryostasis_manager_singleton(self, cryostasis_manager):
        """Test that get_cryostasis_manager returns the same instance."""
        manager2 = get_cryostasis_manager()
        assert manager2 is cryostasis_manager

    @patch('backend.system.cryostasis_manager.os.kill')
    @patch('backend.system.cryostasis_manager.os.killpg')
    @patch('backend.system.cryostasis_manager.CryostasisManager._discover_app_processes_async')
    async def test_freeze_app_async_success(self, mock_discover, mock_killpg, mock_kill, cryostasis_manager):
        """Test successful freezing of an app."""
        # Setup mocks
        mock_discover.return_value = [
            {'pid': 1001, 'name': 'chrome', 'pgid': 100},
            {'pid': 1002, 'name': 'chrome_renderer', 'pgid': 100}
        ]
        mock_kill.return_value = None
        mock_killpg.return_value = None

        result = await cryostasis_manager.freeze_app_async("Chrome")

        assert result['success'] is True
        assert result['app_name'] == "Chrome"
        assert 'frozen_pids' in result
        assert 'frozen_pgids' in result
        assert 'total_processes' in result
        assert 'memory_preserved_mb' in result


    @patch('backend.system.cryostasis_manager.os.kill')
    @patch('backend.system.cryostasis_manager.os.killpg')
    @patch('backend.system.cryostasis_manager.CryostasisManager._discover_app_processes_async')
    async def test_freeze_app_async_all_protected(self, mock_discover, mock_killpg, mock_kill, cryostasis_manager):
        """Test freezing when all processes are protected."""
        mock_discover.return_value = [
            {'pid': 1001, 'name': 'launchd', 'pgid': 100}
        ]

        result = await cryostasis_manager.freeze_app_async("Launchd")

        assert result['success'] is False
        assert 'All processes for Launchd are protected' in result['error']

    @patch('backend.system.cryostasis_manager.os.kill')
    @patch('backend.system.cryostasis_manager.os.killpg')
    @patch('backend.system.cryostasis_manager.CryostasisManager._discover_app_processes_async')
    async def test_freeze_app_async_already_frozen(self, mock_discover, mock_killpg, mock_kill, cryostasis_manager):
        """Test freezing when app is already frozen."""
        # First freeze
        mock_discover.return_value = [
            {'pid': 1001, 'name': 'chrome', 'pgid': 100}
        ]
        mock_kill.return_value = None
        mock_killpg.return_value = None
        await cryostasis_manager.freeze_app_async("Chrome")

        # Second freeze (should return already frozen)
        result = await cryostasis_manager.freeze_app_async("Chrome")

        assert result['success'] is True
        assert result['already_frozen'] is True

    @patch('backend.system.cryostasis_manager.os.kill')
    @patch('backend.system.cryostasis_manager.os.killpg')
    @patch('backend.system.cryostasis_manager.CryostasisManager._discover_app_processes_async')
    async def test_freeze_app_async_disabled(self, mock_discover, mock_killpg, mock_kill, cryostasis_manager):
        """Test freezing when cryostasis is disabled."""
        # Disable cryostasis
        cryostasis_manager.enabled = False

        result = await cryostasis_manager.freeze_app_async("Chrome")

        assert result['success'] is False
        assert 'Cryostasis disabled' in result['error']
        assert result['skipped'] is True



    @patch('backend.system.cryostasis_manager.os.kill')
    @patch('backend.system.cryostasis_manager.os.killpg')
    @patch('backend.system.cryostasis_manager.CryostasisManager._discover_app_processes_async')
    async def test_thaw_app_async_disabled(self, mock_discover, mock_killpg, mock_kill, cryostasis_manager):
        """Test thawing when cryostasis is disabled."""
        # Disable cryostasis
        cryostasis_manager.enabled = False

        result = await cryostasis_manager.thaw_app_async("Chrome")

        assert result['success'] is True
        assert result['disabled'] is True




    async def test_get_stats(self, cryostasis_manager):
        """Test get_stats method."""
        stats = cryostasis_manager.get_stats()
        assert isinstance(stats, dict)
        assert 'total_freezes' in stats
        assert 'total_thaws' in stats
        assert 'protected_skips' in stats
        assert 'freeze_failures' in stats
        assert 'thaw_failures' in stats


