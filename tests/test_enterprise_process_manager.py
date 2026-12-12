# [Ouroboros] Modified by Ouroboros (op=op-01a1694b-) at 2026-10-23 15:12 UTC
# [Ouroboros] Modified by Ouroboros (op=op-01a16bb4-) at 2026-10-24 02:20 UTC
# Reason: `backend/core/enterprise_process_manager.py` has no corresponding test module. CREATE `tests/test_enterprise_process_man

# Reason: `backend/core/enterprise_process_manager.py` has no corresponding test module. CREATE `tests/test_enterprise_process_man
import pytest


import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.enterprise_process_manager import (
    ProcessState,
    PortValidationResult,
    ProcessStartupResult,
    EnterpriseProcessManager,
    get_process_manager,
)


class TestEnterpriseProcessManager:
    async def test_get_process_manager_smoke(self):
        # Test that get_process_manager returns an instance
        manager = get_process_manager()
        assert isinstance(manager, EnterpriseProcessManager)

    async def test_validate_port_not_occupied(self):
        # Test validate_port when port is not occupied
        manager = EnterpriseProcessManager()
        
        with patch.object(manager, '_check_socket_state', return_value={
            'occupied': False,
            'state': 'available',
            'blocking': False,
            'details': ''
        }):
            result = await manager.validate_port(8010)
            
        assert result.is_occupied is False
        assert result.can_proceed is True
        assert result.needs_cleanup is False

    async def test_validate_port_time_wait_state(self):
        # Test validate_port when port is in TIME_WAIT state
        manager = EnterpriseProcessManager()
        
        with patch.object(manager, '_check_socket_state', return_value={
            'occupied': True,
            'state': 'TIME_WAIT',
            'blocking': True,
            'details': 'TIME_WAIT connection'
        }):
            result = await manager.validate_port(8010)
            
        assert result.is_occupied is True
        assert result.socket_state == 'TIME_WAIT'
        assert result.can_proceed is False
        assert result.needs_cleanup is True
        assert result.recommendation == 'wait'

    async def test_validate_port_close_wait_state(self):
        # Test validate_port when port is in CLOSE_WAIT state
        manager = EnterpriseProcessManager()
        
        with patch.object(manager, '_check_socket_state', return_value={
            'occupied': True,
            'state': 'CLOSE_WAIT',
            'blocking': True,
            'details': 'CLOSE_WAIT connection'
        }):
            result = await manager.validate_port(8010)
            
        assert result.is_occupied is True
        assert result.socket_state == 'CLOSE_WAIT'
        assert result.can_proceed is False
        assert result.needs_cleanup is True
        assert result.recommendation == 'kill_and_retry'

    async def test_validate_port_healthy_expected_process(self):
        # Test validate_port with healthy expected process
        manager = EnterpriseProcessManager()
        
        with patch.object(manager, '_check_socket_state', return_value={
            'occupied': True,
            'state': 'LISTEN',
            'blocking': True,
            'details': ''
        }):
        
            with patch.object(manager, '_get_port_pid', return_value={'pid': 1234, 'name': 'python'}):
                with patch.object(manager, '_check_port_health', return_value={
                    'healthy': True,
                    'service_name': 'test_service'
                }):
                    result = await manager.validate_port(8010, expected_service='test_service')
                    
        assert result.is_occupied is True
        assert result.is_healthy is True
        assert result.is_expected_process is True
        assert result.can_proceed is False  # Should skip startup
        assert result.needs_cleanup is False
        assert result.recommendation == 'skip'

    async def test_validate_port_unhealthy_process(self):
        # Test validate_port with unhealthy process
        manager = EnterpriseProcessManager()
        
        with patch.object(manager, '_check_socket_state', return_value={
            'occupied': True,
            'state': 'LISTEN',
            'blocking': True,
            'details': ''
        }):
        
            with patch.object(manager, '_get_port_pid', return_value={'pid': 1234, 'name': 'python'}):
                with patch.object(manager, '_check_port_health', return_value={
                    'healthy': False,
                    'service_name': 'test_service'
                }):
                    result = await manager.validate_port(8010)
                    
        assert result.is_occupied is True
        assert result.is_healthy is False
        assert result.can_proceed is False
        assert result.needs_cleanup is True
        assert result.recommendation == 'kill_and_retry'

    async def test_cleanup_port_already_clean(self):
        # Test cleanup_port when port is already clean
        manager = EnterpriseProcessManager()
        
        with patch.object(manager, 'validate_port', return_value=PortValidationResult(port=8010, is_occupied=False)):
            result = await manager.cleanup_port(8010)
            
        assert result is True

    async def test_cleanup_port_time_wait_no_wait(self):
        # Test cleanup_port when port is in TIME_WAIT but not waiting
        manager = EnterpriseProcessManager()
        
        with patch.object(manager, 'validate_port', return_value=PortValidationResult(
            port=8010,
            is_occupied=True,
            socket_state='TIME_WAIT'
        )):
            result = await manager.cleanup_port(8010, wait_for_time_wait=False)
            
        assert result is False  # Should not attempt cleanup


    async def test_is_process_running(self):
        # Test is_process_running with running process
        manager = EnterpriseProcessManager()
        
        with patch.object(manager, '_managed_processes', {'test_service': MagicMock(returncode=None)}):
            result = manager.is_process_running('test_service')
            
        assert result is True

    async def test_is_process_running_not_running(self):
        # Test is_process_running with stopped process
        manager = EnterpriseProcessManager()
        
        with patch.object(manager, '_managed_processes', {'test_service': MagicMock(returncode=0)}):
            result = manager.is_process_running('test_service')
            
        assert result is False

    async def test_get_process_exit_code(self):
        # Test get_process_exit_code
        manager = EnterpriseProcessManager()
        
        with patch.object(manager, '_managed_processes', {'test_service': MagicMock(returncode=123)}):
            result = manager.get_process_exit_code('test_service')
            
        assert result == 123

    async def test_get_process_exit_code_no_process(self):
        # Test get_process_exit_code when process not found
        manager = EnterpriseProcessManager()
        
        with patch.object(manager, '_managed_processes', {}):
            result = manager.get_process_exit_code('test_service')
            
        assert result is None


    async def test_validate_port_unknown_bind_failure(self):
        # Test validate_port when bind fails with unknown reason
        manager = EnterpriseProcessManager()

        with patch.object(manager, '_check_socket_state', return_value={
            'occupied': True,
            'state': 'unknown_bind_failure',
            'blocking': True,
            'details': 'Unknown bind failure'
        }):
            result = await manager.validate_port(8010)

        assert result.is_occupied is True
        assert result.socket_state == 'unknown_bind_failure'
        assert result.can_proceed is False
        assert result.needs_cleanup is True
        assert result.recommendation == 'kill_and_retry'
        assert 'Port 8010 has LISTEN socket but process unhealthy (PID: None)' in result.error

        with patch.object(manager, '_check_socket_state', return_value={
            'occupied': True,
            'state': 'LISTEN',
            'blocking': True,
            'details': ''
        }):

            with patch.object(manager, '_get_port_pid', return_value={'pid': None, 'name': None}):
                result = await manager.validate_port(8010)

        assert result.is_occupied is True
        assert result.pid is None
        assert result.can_proceed is False
        assert result.needs_cleanup is True
        assert result.recommendation == 'kill_and_retry'

