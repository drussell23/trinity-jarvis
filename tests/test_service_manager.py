# [Ouroboros] Modified by Ouroboros (op=op-01a135c7-) at 2026-10-13 15:10 UTC
# Reason: [auto] uncovered_module: test_service_manager.py  `backend/macos_helper/launchd/service_manager.py` has no corresponding

"""
JARVIS macOS Helper - LaunchAgent Service Manager Tests

Tests for the service manager functionality including:
- Import smoke tests
- Public function behavior
- Edge cases in service management
"""
from __future__ import annotations
import asyncio
import logging
import os
import plistlib
import subprocess
from pathlib import Path
from unittest.mock import patch, MagicMock, call

import pytest

# Import the module under test
from backend.macos_helper.launchd import service_manager as SM


@pytest.fixture(autouse=True)
async def setup_logging():
    # Ensure logging is configured for tests
    logging.basicConfig(level=logging.INFO)


def test_import_smoke_test():
    """Verify that the module can be imported without errors."""
    assert SM is not None
    assert hasattr(SM, 'ServiceStatus')
    assert hasattr(SM, 'ServiceInfo')
    assert hasattr(SM, 'generate_plist')
    assert hasattr(SM, 'save_plist')
    assert hasattr(SM, 'LaunchAgentManager')
    assert hasattr(SM, 'install_service')
    assert hasattr(SM, 'uninstall_service')
    assert hasattr(SM, 'get_service_status')
    assert hasattr(SM, 'start_service')
    assert hasattr(SM, 'stop_service')
    assert hasattr(SM, 'restart_service')
    assert hasattr(SM, 'main')


def test_service_status_enum():
    """Test that ServiceStatus enum has expected values."""
    assert SM.ServiceStatus.RUNNING == "running"
    assert SM.ServiceStatus.STOPPED == "stopped"
    assert SM.ServiceStatus.NOT_INSTALLED == "not_installed"
    assert SM.ServiceStatus.ERROR == "error"
    assert SM.ServiceStatus.UNKNOWN == "unknown"


def test_service_info_dataclass():
    """Test ServiceInfo dataclass initialization."""
    info = SM.ServiceInfo(status=SM.ServiceStatus.RUNNING)
    assert info.status == SM.ServiceStatus.RUNNING
    assert info.pid is None
    assert info.label == SM.SERVICE_LABEL
    assert info.plist_path is None
    assert info.last_exit_status is None
    assert info.loaded is False


def test_generate_plist_default_values():
    """Test generate_plist with default values."""
    plist = SM.generate_plist()
    
    assert plist['Label'] == SM.SERVICE_LABEL
    assert 'macos_helper.macos_helper_coordinator' in plist['ProgramArguments']
    assert plist['RunAtLoad'] is True
    assert plist['KeepAlive'] is not False  # Should be dict, not False
    assert plist['ThrottleInterval'] == 10
    assert 'StandardOutPath' in plist
    assert 'StandardErrorPath' in plist
    assert 'EnvironmentVariables' in plist
    assert plist['Nice'] == 5
    assert plist['ProcessType'] == 'Background'
    assert plist['LegacyTimers'] is True




def test_save_plist(tmp_path):
    """Test save_plist function."""
    mock_plist = {'Label': SM.SERVICE_LABEL, 'ProgramArguments': ['python', '-m', 'test']}
    
    with patch('backend.macos_helper.launchd.service_manager.LAUNCH_AGENTS_DIR', tmp_path):
        path = SM.save_plist(mock_plist)
        
        assert path.exists()
        assert path == tmp_path / f'{SM.SERVICE_LABEL}.plist'
        
        # Verify content
        with open(path, 'rb') as f:
            saved_plist = plistlib.load(f)
            assert saved_plist == mock_plist


def test_launch_agent_manager_init():
    """Test LaunchAgentManager initialization."""
    manager = SM.LaunchAgentManager()
    
    assert manager.label == SM.SERVICE_LABEL
    assert manager.plist_path == SM.LAUNCH_AGENTS_DIR / SM.PLIST_FILENAME


def test_is_installed_not_installed(tmp_path):
    """Test is_installed when plist is not installed."""
    manager = SM.LaunchAgentManager()
    
    with patch('backend.macos_helper.launchd.service_manager.LAUNCH_AGENTS_DIR', tmp_path):
        # Make sure the plist file doesn't exist
        manager.plist_path = tmp_path / 'nonexistent.plist'
        assert manager.is_installed() is False


def test_is_installed_installed(tmp_path):
    """Test is_installed when plist is installed."""
    manager = SM.LaunchAgentManager()
    
    with patch('backend.macos_helper.launchd.service_manager.LAUNCH_AGENTS_DIR', tmp_path):
        # Create a mock plist file
        manager.plist_path = tmp_path / f'{SM.SERVICE_LABEL}.plist'
        manager.plist_path.touch()
        assert manager.is_installed() is True


def test_get_status_not_installed():
    """Test get_status when service is not installed."""
    manager = SM.LaunchAgentManager()
    
    with patch.object(manager, 'is_installed', return_value=False):
        status = manager.get_status()
        assert status.status == SM.ServiceStatus.NOT_INSTALLED


def test_get_status_installed_no_launchctl(tmp_path):
    """Test get_status when service is installed but not loaded."""
    manager = SM.LaunchAgentManager()
    
    with patch.object(manager, 'is_installed', return_value=True), \
         patch('subprocess.run', return_value=MagicMock(returncode=1, stdout='', stderr='')):
        status = manager.get_status()
        assert status.status == SM.ServiceStatus.STOPPED
        assert status.loaded is False


def test_get_status_installed_running(tmp_path):
    """Test get_status when service is installed and running."""
    manager = SM.LaunchAgentManager()
    
    with patch.object(manager, 'is_installed', return_value=True), \
         patch('subprocess.run', return_value=MagicMock(returncode=0, stdout='12345\t0\tcom.jarvis.macos-helper\n', stderr='')):
        status = manager.get_status()
        assert status.status == SM.ServiceStatus.RUNNING
        assert status.pid == 12345
        assert status.loaded is True


def test_get_status_installed_stopped(tmp_path):
    """Test get_status when service is installed but stopped."""
    manager = SM.LaunchAgentManager()
    
    with patch.object(manager, 'is_installed', return_value=True), \
         patch('subprocess.run', return_value=MagicMock(returncode=0, stdout='-\t0\tcom.jarvis.macos-helper\n', stderr='')):
        status = manager.get_status()
        assert status.status == SM.ServiceStatus.STOPPED
        assert status.pid is None
        assert status.loaded is True


def test_get_status_error_handling(tmp_path):
    """Test get_status error handling."""
    manager = SM.LaunchAgentManager()
    
    with patch.object(manager, 'is_installed', return_value=True), \
         patch('subprocess.run', side_effect=Exception("test error")):
        status = manager.get_status()
        assert status.status == SM.ServiceStatus.ERROR


def test_install_success(tmp_path):
    """Test successful install."""
    manager = SM.LaunchAgentManager()
    
    with patch.object(manager, 'is_installed', return_value=True), \
         patch.object(manager, 'unload'), \
         patch.object(manager, 'load', return_value=True), \
         patch('backend.macos_helper.launchd.service_manager.generate_plist', return_value={'Label': SM.SERVICE_LABEL}), \
         patch('backend.macos_helper.launchd.service_manager.save_plist'):
        result = manager.install()
        assert result is True


def test_install_failure(tmp_path):
    """Test install failure."""
    manager = SM.LaunchAgentManager()
    
    with patch.object(manager, 'is_installed', return_value=True), \
         patch.object(manager, 'unload', side_effect=Exception("test error")):
        result = manager.install()
        assert result is False


def test_uninstall_success(tmp_path):
    """Test successful uninstall."""
    manager = SM.LaunchAgentManager()
    
    with patch.object(manager, 'unload'), \
         patch('pathlib.Path.exists', return_value=True), \
         patch('pathlib.Path.unlink'):
        result = manager.uninstall()
        assert result is True


def test_uninstall_failure(tmp_path):
    """Test uninstall failure."""
    manager = SM.LaunchAgentManager()
    
    with patch.object(manager, 'unload', side_effect=Exception("test error")):
        result = manager.uninstall()
        assert result is False


def test_load_success(tmp_path):
    """Test successful load."""
    manager = SM.LaunchAgentManager()
    
    with patch('subprocess.run', return_value=MagicMock(returncode=0, stdout='', stderr='')):
        result = manager.load()
        assert result is True


def test_load_failure(tmp_path):
    """Test load failure."""
    manager = SM.LaunchAgentManager()
    
    with patch('subprocess.run', return_value=MagicMock(returncode=1, stdout='', stderr='error')):
        result = manager.load()
        assert result is False


def test_unload_success(tmp_path):
    """Test successful unload."""
    manager = SM.LaunchAgentManager()
    
    with patch('subprocess.run', return_value=MagicMock(returncode=0, stdout='', stderr='')):
        result = manager.unload()
        assert result is True


def test_unload_not_found(tmp_path):
    """Test unload when service not found (should succeed)."""
    manager = SM.LaunchAgentManager()
    
    with patch('subprocess.run', return_value=MagicMock(returncode=1, stdout='', stderr='not find')):
        result = manager.unload()
        assert result is True


def test_unload_failure(tmp_path):
    """Test unload failure."""
    manager = SM.LaunchAgentManager()
    
    with patch('subprocess.run', return_value=MagicMock(returncode=1, stdout='', stderr='error')):
        result = manager.unload()
        assert result is False


def test_start_success(tmp_path):
    """Test successful start."""
    manager = SM.LaunchAgentManager()
    
    with patch('subprocess.run', return_value=MagicMock(returncode=0, stdout='', stderr='')):
        result = manager.start()
        assert result is True


def test_start_failure(tmp_path):
    """Test start failure."""
    manager = SM.LaunchAgentManager()
    
    with patch('subprocess.run', return_value=MagicMock(returncode=1, stdout='', stderr='error')):
        result = manager.start()
        assert result is False


def test_stop_success(tmp_path):
    """Test successful stop."""
    manager = SM.LaunchAgentManager()
    
    with patch('subprocess.run', return_value=MagicMock(returncode=0, stdout='', stderr='')):
        result = manager.stop()
        assert result is True


def test_stop_failure(tmp_path):
    """Test stop failure."""
    manager = SM.LaunchAgentManager()
    
    with patch('subprocess.run', return_value=MagicMock(returncode=1, stdout='', stderr='error')):
        result = manager.stop()
        assert result is False


def test_restart(tmp_path):
    """Test restart functionality."""
    manager = SM.LaunchAgentManager()
    
    with patch.object(manager, 'stop', return_value=True), \
         patch.object(manager, 'start', return_value=True):
        result = manager.restart()
        assert result is True


def test_get_logs_success(tmp_path):
    """Test successful get_logs."""
    manager = SM.LaunchAgentManager()
    
    # Create mock log files
    stdout_path = tmp_path / 'macos_helper.log'
    stderr_path = tmp_path / 'macos_helper.error.log'
    stdout_path.write_text('stdout content')
    stderr_path.write_text('stderr content')
    
    with patch('backend.macos_helper.launchd.service_manager.LOGS_DIR', tmp_path), \
         patch('subprocess.run', return_value=MagicMock(returncode=0, stdout='tail output', stderr='')):
        logs = manager.get_logs()
        assert 'stdout' in logs
        assert 'stderr' in logs


def test_get_logs_no_files(tmp_path):
    """Test get_logs when log files don't exist."""
    manager = SM.LaunchAgentManager()
    
    with patch('backend.macos_helper.launchd.service_manager.LOGS_DIR', tmp_path):
        logs = manager.get_logs()
        assert logs == {'stdout': '', 'stderr': ''}


def test_install_service_function():
    """Test install_service convenience function."""
    with patch('backend.macos_helper.launchd.service_manager._get_manager') as mock_manager:
        mock_instance = MagicMock()
        mock_manager.return_value = mock_instance
        mock_instance.install.return_value = True
        
        result = SM.install_service()
        assert result is True
        mock_instance.install.assert_called_once()


def test_uninstall_service_function():
    """Test uninstall_service convenience function."""
    with patch('backend.macos_helper.launchd.service_manager._get_manager') as mock_manager:
        mock_instance = MagicMock()
        mock_manager.return_value = mock_instance
        mock_instance.uninstall.return_value = True
        
        result = SM.uninstall_service()
        assert result is True
        mock_instance.uninstall.assert_called_once()


def test_get_service_status_function():
    """Test get_service_status convenience function."""
    with patch('backend.macos_helper.launchd.service_manager._get_manager') as mock_manager:
        mock_instance = MagicMock()
        mock_manager.return_value = mock_instance
        mock_instance.get_status.return_value = SM.ServiceInfo(status=SM.ServiceStatus.RUNNING)
        
        result = SM.get_service_status()
        assert result.status == SM.ServiceStatus.RUNNING
        mock_instance.get_status.assert_called_once()


def test_start_service_function():
    """Test start_service convenience function."""
    with patch('backend.macos_helper.launchd.service_manager._get_manager') as mock_manager:
        mock_instance = MagicMock()
        mock_manager.return_value = mock_instance
        mock_instance.start.return_value = True
        
        result = SM.start_service()
        assert result is True
        mock_instance.start.assert_called_once()


def test_stop_service_function():
    """Test stop_service convenience function."""
    with patch('backend.macos_helper.launchd.service_manager._get_manager') as mock_manager:
        mock_instance = MagicMock()
        mock_manager.return_value = mock_instance
        mock_instance.stop.return_value = True
        
        result = SM.stop_service()
        assert result is True
        mock_instance.stop.assert_called_once()


def test_restart_service_function():
    """Test restart_service convenience function."""
    with patch('backend.macos_helper.launchd.service_manager._get_manager') as mock_manager:
        mock_instance = MagicMock()
        mock_manager.return_value = mock_instance
        mock_instance.restart.return_value = True
        
        result = SM.restart_service()
        assert result is True
        mock_instance.restart.assert_called_once()
