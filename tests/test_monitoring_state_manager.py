# [Ouroboros] Modified by Ouroboros (op=op-01a16e20-) at 2026-10-24 13:38 UTC
# Reason: `backend/vision/monitoring_state_manager.py` has no corresponding test module. CREATE `tests/test_monitoring_state_manag

from __future__ import annotations
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from backend.vision.monitoring_state_manager import (
    MonitoringState,
    MonitoringCapability,
    MonitoringStateManager,
    get_state_manager,
)

class _FakeCallback:
    def __init__(self):
        self.call_count = 0
        self.last_call_args = None
    
    async def __call__(self, state, context):
        self.call_count += 1
        self.last_call_args = (state, context)


@pytest.mark.asyncio
async def test_transition_to_valid_transition():
    manager = MonitoringStateManager()
    
    # Test valid transition from INACTIVE to ACTIVATING
    await manager.transition_to(MonitoringState.ACTIVATING)
    assert manager.current_state == MonitoringState.ACTIVATING
    assert manager.last_state_change is not None


@pytest.mark.asyncio
async def test_transition_to_invalid_transition():
    manager = MonitoringStateManager()
    
    # Test invalid transition from INACTIVE to ACTIVE (should be blocked)
    await manager.transition_to(MonitoringState.ACTIVE)
    assert manager.current_state == MonitoringState.INACTIVE


@pytest.mark.asyncio
async def test_transition_to_with_details():
    manager = MonitoringStateManager()
    
    # Test transition with details
    details = {'reason': 'user_request', 'source': 'ui'}
    await manager.transition_to(MonitoringState.ACTIVATING, details)
    
    state_info = manager.get_state_info()
    assert state_info['current_state'] == 'activating'
    



@pytest.mark.asyncio
async def test_update_component_status_critical_components():
    manager = MonitoringStateManager()
    
    # Set up initial state to ACTIVATING
    await manager.transition_to(MonitoringState.ACTIVATING)
    
    # Update critical components to make monitoring active
    manager.update_component_status('vision_intelligence', True)
    manager.update_component_status('macos_indicator', True)
    
    # Should automatically transition to ACTIVE
    await asyncio.sleep(0.01)  # Allow async task to complete
    assert manager.current_state == MonitoringState.ACTIVE


@pytest.mark.asyncio
async def test_add_remove_capability():
    manager = MonitoringStateManager()
    
    # Test adding capability
    manager.add_capability(MonitoringCapability.BASIC_SCREEN)
    assert MonitoringCapability.BASIC_SCREEN in manager.active_capabilities
    
    # Test removing capability
    manager.remove_capability(MonitoringCapability.BASIC_SCREEN)
    assert MonitoringCapability.BASIC_SCREEN not in manager.active_capabilities


@pytest.mark.asyncio
async def test_get_state_info():
    manager = MonitoringStateManager()
    
    # Test initial state info
    info = manager.get_state_info()
    assert info['current_state'] == 'inactive'
    assert info['is_active'] is False
    assert info['is_transitioning'] is False
    assert info['active_capabilities'] == []
    assert info['component_status'] == {
        'vision_intelligence': False,
        'macos_indicator': False,
        'multi_space': False,
        'proactive_monitor': False,
        'websocket_connected': False
    }


@pytest.mark.asyncio
async def test_is_monitoring_active():
    manager = MonitoringStateManager()
    
    # Test when inactive
    assert manager.is_monitoring_active() is False
    
    # Test when active
    await manager.transition_to(MonitoringState.ACTIVATING)
    manager.update_component_status('vision_intelligence', True)
    manager.update_component_status('macos_indicator', True)
    await asyncio.sleep(0.01)  # Allow async task to complete
    assert manager.is_monitoring_active() is True


@pytest.mark.asyncio
async def test_can_start_monitoring():
    manager = MonitoringStateManager()
    
    # Test can start when inactive
    can_start, reason = manager.can_start_monitoring()
    assert can_start is True
    assert reason is None
    
    # Test cannot start when already active
    await manager.transition_to(MonitoringState.ACTIVATING)
    manager.update_component_status('vision_intelligence', True)
    manager.update_component_status('macos_indicator', True)
    await asyncio.sleep(0.01)  # Allow async task to complete
    can_start, reason = manager.can_start_monitoring()
    assert can_start is False
    assert reason == 'Monitoring is already active'


@pytest.mark.asyncio
async def test_can_stop_monitoring():
    manager = MonitoringStateManager()
    
    # Test cannot stop when inactive
    can_stop, reason = manager.can_stop_monitoring()
    assert can_stop is False
    assert reason == 'Monitoring is not active'
    
    # Test can stop when active
    await manager.transition_to(MonitoringState.ACTIVATING)
    manager.update_component_status('vision_intelligence', True)
    manager.update_component_status('macos_indicator', True)
    await asyncio.sleep(0.01)  # Allow async task to complete
    can_stop, reason = manager.can_stop_monitoring()
    assert can_stop is True
    assert reason is None


def test_get_state_manager_singleton():
    manager1 = get_state_manager()
    manager2 = get_state_manager()
    assert manager1 is manager2


@pytest.mark.asyncio
async def test_error_state_handling():
    manager = MonitoringStateManager()
    
    # Test entering error state with details
    error_details = {'error_code': 'TEST_ERROR', 'message': 'Test error'}
    await manager.transition_to(MonitoringState.ERROR, error_details)
    
    assert manager.current_state == MonitoringState.ERROR
    assert manager.error_details == error_details


@pytest.mark.asyncio
async def test_load_state_with_active_session():
    # Mock the persistence file to simulate previous active session
    with patch('backend.vision.monitoring_state_manager.Path') as mock_path:
        mock_file = MagicMock()
        mock_file.exists.return_value = True
        mock_file.open.return_value.__enter__.return_value.read.return_value = '{"current_state": "active", "active_capabilities": [], "last_state_change": null, "component_status": {}}'
        mock_path.return_value = mock_file
        
        manager = MonitoringStateManager()
        # Should be set to INACTIVE after loading (as per logic in _load_state)
        assert manager.current_state == MonitoringState.INACTIVE
