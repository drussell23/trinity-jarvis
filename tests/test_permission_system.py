# [Ouroboros] Modified by Ouroboros (op=op-01a157a2-) at 2026-10-20 05:05 UTC
# Reason: `backend/macos_helper/autonomy/permission_system.py` has no corresponding test module. CREATE `tests/test_permission_sys

# flake8: noqa: F401
from __future__ import annotations
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional
import pytest
from unittest.mock import AsyncMock, MagicMock, patch, call

from backend.macos_helper.autonomy.permission_system import (
    PermissionLevel,
    PermissionScope,
    DecisionReason,
    Permission,
    PermissionContext,
    PermissionDecision,
    PermissionSystemConfig,
    AuditEntry,
    PermissionSystem,
    get_permission_system,
    start_permission_system,
    stop_permission_system,
)


class TestPermissionSystem:

    @pytest.mark.asyncio
    async def test_start_already_running(self):
        """Test start when already running."""
        system = PermissionSystem()
        system._is_running = True
        
        await system.start()
        
        assert system._is_running is True

    @pytest.mark.asyncio
    async def test_start_success(self):
        """Test successful start."""
        system = PermissionSystem()
        
        await system.start()
        
        assert system._is_running is True

    @pytest.mark.asyncio
    async def test_stop_not_running(self):
        """Test stop when not running."""
        system = PermissionSystem()
        
        await system.stop()
        
        assert system._is_running is False

    @pytest.mark.asyncio
    async def test_stop_success(self):
        """Test successful stop."""
        system = PermissionSystem()
        system._is_running = True
        
        await system.stop()
        
        assert system._is_running is False

    @pytest.mark.asyncio
    async def test_is_running(self):
        """Test is_running property."""
        system = PermissionSystem()
        
        assert system.is_running is False
        
        await system.start()
        assert system.is_running is True


    @pytest.mark.asyncio
    async def test_check_permission_new_decision(self):
        """Test check_permission with new decision."""
        system = PermissionSystem()
        await system.start()
        
        # Mock a new decision
        context = MagicMock()
        mock_decision = MagicMock(allowed=True, level=PermissionLevel.ALLOW)
        system._evaluate_permission = AsyncMock(return_value=mock_decision)
        system._get_cache_key = AsyncMock(return_value='test_key')
        
        decision = await system.check_permission(context)
        
        assert decision is mock_decision
        system._evaluate_permission.assert_called_once_with(context)

    @pytest.mark.asyncio
    async def test_grant_permission(self):
        """Test grant_permission function."""
        system = PermissionSystem()
        
        permission = system.grant_permission(
            scope=PermissionScope.CATEGORY,
            target="communication",
            level=PermissionLevel.ALLOW_ONCE
        )
        
        assert isinstance(permission, Permission)
        assert permission.scope == PermissionScope.CATEGORY
        assert permission.target == "communication"
        assert permission.level == PermissionLevel.ALLOW_ONCE

    @pytest.mark.asyncio
    async def test_grant_permission_with_expiration(self):
        """Test grant_permission with duration parameter."""
        system = PermissionSystem()
        
        permission = system.grant_permission(
            scope=PermissionScope.CATEGORY,
            target="communication",
            level=PermissionLevel.ALLOW_ONCE,
            duration_minutes=30
        )
        
        assert permission.expires_at is not None
        expected_expiry = datetime.now() + timedelta(minutes=30)
        assert abs((permission.expires_at - expected_expiry).total_seconds()) < 1

    @pytest.mark.asyncio
    async def test_revoke_permission(self):
        """Test revoke_permission function."""
        system = PermissionSystem()
        
        # Grant a permission first
        system.grant_permission(
            scope=PermissionScope.CATEGORY,
            target="communication",
            level=PermissionLevel.ALLOW_ONCE
        )
        
        # Revoke it
        revoked_count = system.revoke_permission("communication")
        
        assert revoked_count == 1
        assert len(system.list_permissions()) == 0



    @pytest.mark.asyncio
    async def test_list_permissions(self):
        """Test list_permissions function."""
        system = PermissionSystem()
        
        # Grant a permission first
        system.grant_permission(
            scope=PermissionScope.CATEGORY,
            target="communication",
            level=PermissionLevel.ALLOW_ONCE
        )
        
        permissions = system.list_permissions()
        assert len(permissions) == 1
        
        # Test with include_expired=True
        permissions_with_expired = system.list_permissions(include_expired=True)
        assert len(permissions_with_expired) == 1

    @pytest.mark.asyncio
    async def test_clear_expired_permissions(self):
        """Test clear_expired_permissions function."""
        system = PermissionSystem()
        
        # Grant a permission first
        system.grant_permission(
            scope=PermissionScope.CATEGORY,
            target="communication",
            level=PermissionLevel.ALLOW_ONCE
        )
        
        # Mark the permission as expired by setting its expiry time to past
        permissions = system.list_permissions()
        if permissions:
            permissions[0].expires_at = datetime.now() - timedelta(minutes=1)
        
        cleared_count = system.clear_expired_permissions()
        
        assert cleared_count == 1
        assert len(system.list_permissions()) == 0

    @pytest.mark.asyncio
    async def test_get_audit_log(self):
        """Test get_audit_log function."""
        system = PermissionSystem()
        await system.start()
        
        # Mock audit entries
        mock_entry1 = MagicMock()
        mock_entry2 = MagicMock()
        system._audit_log = [mock_entry1, mock_entry2]
        
        log_entries = system.get_audit_log(limit=5)
        assert len(log_entries) == 2
        
        # Test with limit parameter
        log_entries_limited = system.get_audit_log(limit=1)
        assert len(log_entries_limited) == 1

    @pytest.mark.asyncio
    async def test_get_statistics(self):
        """Test get_statistics function."""
        system = PermissionSystem()
        await system.start()
        
        stats = system.get_statistics()
        assert isinstance(stats, dict)
        assert 'mode' in stats
        assert 'total_permissions' in stats
        assert 'active_permissions' in stats
        assert 'total_decisions' in stats

    @pytest.mark.asyncio
    async def test_get_permission_system_singleton(self):
        """Test that get_permission_system returns the same instance."""
        system1 = get_permission_system()
        system2 = get_permission_system()
        
        assert system1 is system2

    @pytest.mark.asyncio
    async def test_start_permission_system_singleton(self):
        """Test that start_permission_system returns the same instance."""
        system1 = await start_permission_system()
        system2 = get_permission_system()  # Should return the same one
        
        assert system1 is system2

    @pytest.mark.asyncio
    async def test_stop_permission_system(self):
        """Test that stop_permission_system works correctly."""
        await start_permission_system()
        system = get_permission_system()
        
        # Stop the system
        await stop_permission_system()
        
        assert system._is_running is False