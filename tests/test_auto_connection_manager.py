# [Ouroboros] Modified by Ouroboros (op=op-01a16db9-) at 2026-10-24 11:45 UTC
# Reason: `backend/proximity/auto_connection_manager.py` has no corresponding test module. CREATE `tests/test_auto_connection_mana

from __future__ import annotations
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from datetime import datetime, timedelta

from backend.proximity.auto_connection_manager import (
    DisplayMode,
    ConnectionResult,
    AutoConnectionManager,
    get_auto_connection_manager,
)
from backend.proximity.proximity_display_context import (
    ConnectionAction,
    ConnectionDecision,
    ConnectionState,
)

class _FakeConnectionDecision:
    def __init__(self, action=ConnectionAction.AUTO_CONNECT, should_auto_connect=True):
        self.display_id = 1
        self.display_name = "Test Display"
        self.action = action
        self.should_auto_connect = should_auto_connect
        self.proximity_distance = 2.0
        self.proximity_zone = MagicMock()
        self.proximity_zone.value = "near"

class _FakeConnectionResult:
    def __init__(self, success=True):
        self.success = success
        self.display_id = 1
        self.action = "connect_extend"
        self.message = "Success: Test connection"
        self.execution_time = 0.5
        self.timestamp = datetime.now()


def test_import_smoke_test():
    # This test ensures all imports work correctly
    assert DisplayMode is not None
    assert ConnectionResult is not None
    assert AutoConnectionManager is not None
    assert get_auto_connection_manager is not None


def test_get_auto_connection_manager_singleton():
    manager1 = get_auto_connection_manager()
    manager2 = get_auto_connection_manager()
    assert manager1 is manager2


def test_auto_connection_manager_init():
    manager = AutoConnectionManager(debounce_seconds=5.0, auto_connect_enabled=False)
    assert manager.debounce_seconds == 5.0
    assert manager.auto_connect_enabled is False
    assert manager.last_action_time == {}
    assert manager.connection_states == {}
    assert manager.user_overrides == {}
    assert manager.connection_history == []
    assert manager.total_connections == 0
    assert manager.successful_connections == 0
    assert manager.failed_connections == 0
    assert manager.user_override_count == 0






@pytest.mark.asyncio
async def test_evaluate_and_execute_prompt_user_returns_none():
    manager = AutoConnectionManager()
    decision = _FakeConnectionDecision(action=ConnectionAction.PROMPT_USER)
    
    result = await manager.evaluate_and_execute(decision)
    assert result is None


@pytest.mark.asyncio
async def test_evaluate_and_execute_auto_connect_low_confidence():
    manager = AutoConnectionManager()
    decision = _FakeConnectionDecision(action=ConnectionAction.AUTO_CONNECT, should_auto_connect=False)
    
    result = await manager.evaluate_and_execute(decision)
    assert result is None


@pytest.mark.asyncio
async def test_evaluate_and_execute_disabled_auto_connect():
    manager = AutoConnectionManager(auto_connect_enabled=False)
    decision = _FakeConnectionDecision(action=ConnectionAction.AUTO_CONNECT, should_auto_connect=True)
    
    result = await manager.evaluate_and_execute(decision)
    assert result is None


@pytest.mark.asyncio
async def test_evaluate_and_execute_user_override_active():
    manager = AutoConnectionManager()
    decision = _FakeConnectionDecision(action=ConnectionAction.AUTO_CONNECT, should_auto_connect=True)
    
    # Register a recent user override
    manager.register_user_override(1)
    
    result = await manager.evaluate_and_execute(decision)
    assert result is None


@pytest.mark.asyncio
async def test_evaluate_and_execute_debouncing_active():
    manager = AutoConnectionManager(debounce_seconds=10.0)
    decision = _FakeConnectionDecision(action=ConnectionAction.AUTO_CONNECT, should_auto_connect=True)
    
    # Simulate recent action
    manager.last_action_time[1] = datetime.now() - timedelta(seconds=1)
    
    result = await manager.evaluate_and_execute(decision)
    assert result is None




def test_register_user_override():
    manager = AutoConnectionManager()
    manager.register_user_override(1)
    
    assert 1 in manager.user_overrides
    assert manager.user_override_count == 1


def test_has_recent_user_override_true():
    manager = AutoConnectionManager()
    manager.register_user_override(1)
    
    assert manager._has_recent_user_override(1) is True


def test_has_recent_user_override_false():
    manager = AutoConnectionManager()
    # Register override but make it old
    manager.user_overrides[1] = datetime.now() - timedelta(minutes=6)
    
    assert manager._has_recent_user_override(1) is False


def test_should_execute_action_true():
    manager = AutoConnectionManager(debounce_seconds=5.0)
    
    # No previous action should return True
    assert manager._should_execute_action(1) is True


def test_should_execute_action_false():
    manager = AutoConnectionManager(debounce_seconds=5.0)
    
    # Recent action should return False
    manager.last_action_time[1] = datetime.now()
    assert manager._should_execute_action(1) is False


def test_update_action_time():
    manager = AutoConnectionManager()
    
    manager._update_action_time(1)
    assert 1 in manager.last_action_time
    assert isinstance(manager.last_action_time[1], datetime)


def test_get_connection_state():
    manager = AutoConnectionManager()
    
    # Default state should be AVAILABLE for non-existent displays
    state = manager.get_connection_state(1)
    assert state == ConnectionState.AVAILABLE
    
    # Set a state and verify
    manager.connection_states[1] = ConnectionState.CONNECTED
    state = manager.get_connection_state(1)
    assert state == ConnectionState.CONNECTED


def test_get_manager_stats():
    manager = AutoConnectionManager()
    
    stats = manager.get_manager_stats()
    assert "total_connections" in stats
    assert "successful_connections" in stats
    assert "failed_connections" in stats
    assert "user_override_count" in stats
