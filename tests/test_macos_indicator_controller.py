# [Ouroboros] Modified by Ouroboros (op=op-01a16e4e-) at 2026-10-24 14:30 UTC
# Reason: `backend/vision/macos_indicator_controller.py` has no corresponding test module. CREATE `tests/test_macos_indicator_cont

from __future__ import annotations
import asyncio
import logging
import os
import subprocess
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.vision.macos_indicator_controller import (
    MacOSIndicatorController,
    get_indicator_controller
)

class TestMacOSIndicatorController:
    
    def test_add_status_callback(self):
        """Test adding status callbacks."""
        controller = MacOSIndicatorController()
        callback = MagicMock()
        controller.add_status_callback(callback)
        assert len(controller.status_callbacks) == 1
        assert controller.status_callbacks[0] is callback
    
    @pytest.mark.asyncio
    async def test_activate_indicator_already_active(self):
        """Test activating when already active."""
        controller = MacOSIndicatorController()
        
        # Mock the process as running
        with patch.object(controller, '_is_process_running', return_value=True):
            controller.indicator_active = True
            result = await controller.activate_indicator()
            
            assert result['success'] is True
            assert result['already_active'] is True
            assert 'Purple indicator is already active' in result['message']
    
    @pytest.mark.asyncio
    async def test_activate_indicator_success(self):
        """Test successful activation."""
        controller = MacOSIndicatorController()
        
        # Mock subprocess
        with patch('subprocess.Popen') as mock_popen, \
             patch.object(controller, '_is_process_running', return_value=True), \
             patch.object(controller, '_cleanup_stale_processes', return_value=None):
            
            mock_process = MagicMock()
            mock_process.poll.return_value = None  # Process is running
            mock_popen.return_value = mock_process
            
            result = await controller.activate_indicator()
            
            assert result['success'] is True
            assert result['already_active'] is False
            assert 'Purple indicator activated' in result['message']
            assert controller.indicator_active is True
            
    @pytest.mark.asyncio
    async def test_activate_indicator_failure(self):
        """Test activation failure after max attempts."""
        controller = MacOSIndicatorController()
        
        # Mock subprocess to always fail
        with patch('subprocess.Popen') as mock_popen, \
             patch.object(controller, '_is_process_running', return_value=False), \
             patch.object(controller, '_cleanup_stale_processes', return_value=None):
            
            mock_process = MagicMock()
            mock_process.poll.return_value = 1  # Process failed
            mock_popen.return_value = mock_process
            
            result = await controller.activate_indicator()
            
            assert result['success'] is False
            assert 'Failed to activate purple indicator' in result['message']
            
    @pytest.mark.asyncio
    async def test_deactivate_indicator_already_inactive(self):
        """Test deactivating when already inactive."""
        controller = MacOSIndicatorController()
        controller.indicator_active = False
        
        result = await controller.deactivate_indicator()
        
        assert result['success'] is True
        assert result['was_active'] is False
        assert 'Purple indicator was not active' in result['message']
        
    @pytest.mark.asyncio
    async def test_deactivate_indicator_success(self):
        """Test successful deactivation."""
        controller = MacOSIndicatorController()
        controller.indicator_active = True
        
        # Mock subprocess
        with patch('subprocess.Popen') as mock_popen:
            mock_process = MagicMock()
            mock_process.poll.return_value = None  # Process is running
            mock_popen.return_value = mock_process
            
            # Set up the controller to have a process
            controller.capture_process = mock_process
            
            result = await controller.deactivate_indicator()
            
            assert result['success'] is True
            assert result['was_active'] is True
            assert 'Purple indicator deactivated' in result['message']
            assert controller.indicator_active is False
            assert controller.capture_process is None
            
    def test_get_indicator_status(self):
        """Test getting indicator status."""
        controller = MacOSIndicatorController()
        
        # Mock process running
        with patch.object(controller, '_is_process_running', return_value=True):
            controller.indicator_active = True
            controller.last_status_change = datetime.now()
            
            status = controller.get_indicator_status()
            
            assert status['active'] is True
            assert status['process_running'] is True
            assert status['last_change'] is not None
            
            
    @pytest.mark.asyncio
    async def test_ensure_permissions_granted(self):
        """Test permission check when granted."""
        controller = MacOSIndicatorController()
        
        with patch('subprocess.run') as mock_run:
            mock_run.return_value.stdout = 'Screen recording permission granted'
            
            result = await controller.ensure_permissions()
            
            assert result['granted'] is True
            assert 'Screen recording permission is granted' in result['message']
    
    @pytest.mark.asyncio
    async def test_ensure_permissions_not_granted(self):
        """Test permission check when not granted."""
        controller = MacOSIndicatorController()
        
        with patch('subprocess.run') as mock_run:
            mock_run.return_value.stdout = 'No permission'
            
            result = await controller.ensure_permissions()
            
            assert result['granted'] is False
            assert 'Screen recording permission required' in result['message']
            
    @pytest.mark.asyncio
    async def test_ensure_permissions_exception(self):
        """Test permission check when exception occurs."""
        controller = MacOSIndicatorController()
        
        with patch('subprocess.run', side_effect=Exception("test error")):
            result = await controller.ensure_permissions()
            
            assert result['granted'] is False
            assert 'Could not check permissions' in result['message']
            
    def test_get_indicator_controller_singleton(self):
        """Test that get_indicator_controller returns the same instance."""
        controller1 = get_indicator_controller()
        controller2 = get_indicator_controller()
        
        assert controller1 is controller2
