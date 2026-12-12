# [Ouroboros] Modified by Ouroboros (op=op-01a16d16-) at 2026-10-24 08:48 UTC
# Reason: `backend/core/supervisor/intelligent_port_manager.py` has no corresponding test module. CREATE `tests/test_intelligent_p

import pytest
import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.supervisor.intelligent_port_manager import (
    ProcessType,
    ProcessInfo,
    CleanupResult,
    IntelligentPortManager,
    get_intelligent_port_manager,
    ensure_port_available,
)


class TestIntelligentPortManager:
    async def test_get_intelligent_port_manager_smoke(self):
        # Test that get_intelligent_port_manager returns an instance
        manager = get_intelligent_port_manager()
        assert isinstance(manager, IntelligentPortManager)

    async def test_ensure_port_available_no_conflict(self):
        # Test ensure_port_available when port is available
        manager = IntelligentPortManager(primary_port=8010)
        
        with patch.object(manager, '_get_pid_on_port', return_value=None):
            result = await manager.ensure_port_available()
            
        assert result == (8010, None)
        assert manager.effective_port == 8010

    async def test_ensure_port_available_with_conflict_healthy_jarvis(self):
        # Test ensure_port_available with healthy JARVIS Prime process
        manager = IntelligentPortManager(primary_port=8010)
        
        with patch.object(manager, '_get_pid_on_port', return_value=1234):
            with patch.object(manager, '_classify_process', return_value=ProcessInfo(
                pid=1234,
                port=8010,
                process_type=ProcessType.HEALTHY_JARVIS,
                is_jarvis_prime=True,
                is_healthy=True
            )):
                with patch.object(manager, '_handle_classified_process', return_value=CleanupResult(
                    success=True,
                    method='adopt',
                    elapsed_ms=100,
                    adopted_process=True
                )):
                    result = await manager.ensure_port_available()
                    
        assert result[0] == 8010
        assert result[1] is not None
        assert result[1].process_type == ProcessType.HEALTHY_JARVIS

    async def test_ensure_port_available_with_conflict_unresponsive(self):
        # Test ensure_port_available with unresponsive process
        manager = IntelligentPortManager(primary_port=8010)
        
        with patch.object(manager, '_get_pid_on_port', return_value=1234):
            with patch.object(manager, '_classify_process', return_value=ProcessInfo(
                pid=1234,
                port=8010,
                process_type=ProcessType.UNRESPONSIVE,
                is_jarvis_prime=False,
                is_healthy=False
            )):
                with patch.object(manager, '_handle_classified_process', return_value=CleanupResult(
                    success=True,
                    method='kill',
                    elapsed_ms=150,
                    port_freed=True
                )):
                    result = await manager.ensure_port_available()
                    
        assert result == (8010, None)
        assert manager.effective_port == 8010

    async def test_ensure_port_available_with_conflict_system_protected(self):
        # Test ensure_port_available with system protected process
        manager = IntelligentPortManager(primary_port=8010)
        
        with patch.object(manager, '_get_pid_on_port', return_value=1):
            with patch.object(manager, '_classify_process', return_value=ProcessInfo(
                pid=1,
                port=8010,
                process_type=ProcessType.SYSTEM_PROTECTED,
                is_jarvis_prime=False,
                is_healthy=False
            )):
                with patch.object(manager, '_handle_classified_process', return_value=CleanupResult(
                    success=True,
                    method='fallback',
                    elapsed_ms=50,
                    used_fallback=True,
                    fallback_port=8014
                )):
                    result = await manager.ensure_port_available()
                    
        assert result[0] == 8014
        assert result[1] is None
        assert manager.effective_port == 8014

    async def test_ensure_port_available_with_conflict_killable(self):
        # Test ensure_port_available with killable process
        manager = IntelligentPortManager(primary_port=8010)
        
        with patch.object(manager, '_get_pid_on_port', return_value=1234):
            with patch.object(manager, '_classify_process', return_value=ProcessInfo(
                pid=1234,
                port=8010,
                process_type=ProcessType.KILLABLE,
                is_jarvis_prime=False,
                is_healthy=False
            )):
                with patch.object(manager, '_handle_classified_process', return_value=CleanupResult(
                    success=True,
                    method='kill',
                    elapsed_ms=200,
                    port_freed=True
                )):
                    result = await manager.ensure_port_available()
                    
        assert result == (8010, None)
        assert manager.effective_port == 8010

    async def test_ensure_port_available_failure(self):
        # Test ensure_port_available when all cleanup strategies fail
        manager = IntelligentPortManager(primary_port=8010)
        
        with patch.object(manager, '_get_pid_on_port', return_value=1234):
            with patch.object(manager, '_classify_process', return_value=ProcessInfo(
                pid=1234,
                port=8010,
                process_type=ProcessType.KILLABLE,
                is_jarvis_prime=False,
                is_healthy=False
            )):
                with patch.object(manager, '_handle_classified_process', return_value=CleanupResult(
                    success=False,
                    method='kill',
                    elapsed_ms=1000,
                    error='Failed to kill process'
                )):
                    with pytest.raises(RuntimeError) as exc_info:
                        await manager.ensure_port_available()
                        
        assert 'Cannot obtain port for JARVIS Prime' in str(exc_info.value)

    async def test_handle_classified_process_healthy_jarvis(self):
        # Test _handle_classified_process with healthy JARVIS
        manager = IntelligentPortManager()
        process_info = ProcessInfo(
            pid=1234,
            port=8010,
            process_type=ProcessType.HEALTHY_JARVIS,
            is_jarvis_prime=True,
            is_healthy=True
        )
        
        result = await manager._handle_classified_process(process_info)
        
        assert result.success is True
        assert result.adopted_process is True

    async def test_handle_classified_process_system_protected(self):
        # Test _handle_classified_process with system protected process
        manager = IntelligentPortManager()
        process_info = ProcessInfo(
            pid=1,
            port=8010,
            process_type=ProcessType.SYSTEM_PROTECTED,
            is_jarvis_prime=False,
            is_healthy=False
        )
        
        with patch.object(manager, '_use_fallback_port', return_value=CleanupResult(
            success=True,
            method='fallback',
            elapsed_ms=50,
            used_fallback=True,
            fallback_port=8014
        )):
            result = await manager._handle_classified_process(process_info)
            
        assert result.success is True
        assert result.used_fallback is True

    async def test_handle_classified_process_killable(self):
        # Test _handle_classified_process with killable process
        manager = IntelligentPortManager()
        process_info = ProcessInfo(
            pid=1234,
            port=8010,
            process_type=ProcessType.KILLABLE,
            is_jarvis_prime=False,
            is_healthy=False
        )
        
        with patch.object(manager, '_parallel_cleanup', return_value=CleanupResult(
            success=True,
            method='kill',
            elapsed_ms=100,
            port_freed=True
        )):
            result = await manager._handle_classified_process(process_info)
            
        assert result.success is True
        assert result.port_freed is True

    async def test_is_killable_property(self):
        # Test ProcessInfo.is_killable property
        process_info = ProcessInfo(
            pid=1234,
            port=8010,
            process_type=ProcessType.KILLABLE
        )
        
        assert process_info.is_killable is True
        
        process_info.process_type = ProcessType.HEALTHY_JARVIS
        assert process_info.is_killable is False

    async def test_should_adopt_property(self):
        # Test ProcessInfo.should_adopt property
        process_info = ProcessInfo(
            pid=1234,
            port=8010,
            process_type=ProcessType.HEALTHY_JARVIS
        )
        
        assert process_info.should_adopt is True
        
        process_info.process_type = ProcessType.KILLABLE
        assert process_info.should_adopt is False

    async def test_needs_fallback_property(self):
        # Test ProcessInfo.needs_fallback property
        process_info = ProcessInfo(
            pid=1234,
            port=8010,
            process_type=ProcessType.SYSTEM_PROTECTED
        )
        
        assert process_info.needs_fallback is True
        
        process_info.process_type = ProcessType.KILLABLE
        assert process_info.needs_fallback is False

    async def test_ensure_port_available_convenience_function(self):
        # Test ensure_port_available convenience function
        with patch('backend.core.supervisor.intelligent_port_manager.get_intelligent_port_manager') as mock_get_manager:
            mock_manager = AsyncMock()
            mock_manager.ensure_port_available = AsyncMock(return_value=(8010, None))
            mock_get_manager.return_value = mock_manager
            
            result = await ensure_port_available(port=8010)
            
        assert result == (8010, None)
        mock_manager.ensure_port_available.assert_called_once()
