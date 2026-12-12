# [Ouroboros] Modified by Ouroboros (op=op-01a1577e-) at 2026-10-20 04:25 UTC
# Reason: `backend/macos_helper/autonomy/action_registry.py` has no corresponding test module. CREATE `tests/test_action_registry.

from __future__ import annotations
import asyncio
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
import pytest
from unittest.mock import AsyncMock, MagicMock, patch, call
from backend.macos_helper.autonomy.action_registry import (
    ActionCategory,
    ActionRiskLevel,
    ActionType,
    ActionParameter,
    ActionMetadata,
    RegisteredAction,
    ActionRegistryConfig,
    ActionRegistry,
    get_action_registry,
    start_action_registry,
    stop_action_registry,
)


class TestActionRegistry:


    @pytest.mark.asyncio
    async def test_start_already_running(self):
        """Test start when already running."""
        registry = ActionRegistry()
        registry._is_running = True
        
        await registry.start()
        
        assert registry._is_running is True

    @pytest.mark.asyncio
    async def test_start_success(self):
        """Test successful start."""
        registry = ActionRegistry()
        
        await registry.start()
        
        assert registry._is_running is True

    @pytest.mark.asyncio
    async def test_stop_not_running(self):
        """Test stop when not running."""
        registry = ActionRegistry()
        
        await registry.stop()
        
        assert registry._is_running is False

    @pytest.mark.asyncio
    async def test_stop_success(self):
        """Test successful stop."""
        registry = ActionRegistry()
        registry._is_running = True
        
        await registry.stop()
        
        assert registry._is_running is False




    @pytest.mark.asyncio
    async def test_unregister_action_success(self):
        """Test unregister_action success."""
        registry = ActionRegistry()
        
        # Register an action first
        metadata = MagicMock()
        metadata.action_type = ActionType.APP_OPEN
        handler = AsyncMock()
        registry.register_action(metadata, handler)
        
        result = registry.unregister_action(ActionType.APP_OPEN)
        assert result is True
        assert ActionType.APP_OPEN not in registry._actions








    @pytest.mark.asyncio
    async def test_lookup_by_name_success(self):
        """Test lookup_by_name success."""
        registry = ActionRegistry()
        
        # Register an action first
        metadata = MagicMock()
        metadata.action_type = ActionType.APP_OPEN
        metadata.name = "Open Application"
        handler = AsyncMock()
        registry.register_action(metadata, handler)
        
        action_type = registry.lookup_by_name("Open Application")
        assert action_type is ActionType.APP_OPEN

    @pytest.mark.asyncio
    async def test_lookup_by_name_not_found(self):
        """Test lookup_by_name when not found."""
        registry = ActionRegistry()
        
        action_type = registry.lookup_by_name("Nonexistent Action")
        assert action_type is None






    @pytest.mark.asyncio
    async def test_get_by_tag_empty(self):
        """Test get_by_tag when no actions with tag."""
        registry = ActionRegistry()
        
        actions = registry.get_by_tag("nonexistent")
        assert actions == []





    @pytest.mark.asyncio
    async def test_get_action_registry_singleton(self):
        """Test that get_action_registry returns the same instance."""
        registry1 = get_action_registry()
        registry2 = get_action_registry()
        
        assert registry1 is registry2


