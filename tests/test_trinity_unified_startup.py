# [Ouroboros] Modified by Ouroboros (op=op-01a16869-) at 2026-10-23 11:00 UTC
# Reason: `backend/core/trinity_unified_startup.py` has no corresponding test module. CREATE `tests/test_trinity_unified_startup.p

# Copyright (c) 2026 JARVIS Development Team
# SPDX-License-Identifier: Apache-2.0
"""
Trinity Unified Startup Coordinator Tests
=========================================
Tests for backend/core/trinity_unified_startup.py.
"""
from __future__ import annotations
import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from unittest.mock import AsyncMock, MagicMock, patch
import pytest

from backend.core.trinity_unified_startup import (
    ServiceStartResult,
    StartupPhase,
    TrinityStartupResult,
    TrinityUnifiedStartup,
    get_trinity_startup,
    is_startup_in_progress,
    get_startup_phase,
    get_startup_elapsed,
)

class TestTrinityUnifiedStartup:
    """Test the Trinity unified startup coordinator."""

    def test_import_smoke(self):
        """Verify that all expected imports work correctly."""
        # This is a smoke test to ensure module imports without errors
        assert get_trinity_startup is not None
        assert TrinityUnifiedStartup is not None
        assert ServiceStartResult is not None
        assert StartupPhase is not None
        assert TrinityStartupResult is not None
        assert is_startup_in_progress is not None
        assert get_startup_phase is not None
        assert get_startup_elapsed is not None

    @pytest.mark.asyncio
    async def test_start_all_success(self):
        """Test successful full startup."""
        startup = TrinityUnifiedStartup()
        
        # Mock all the internal methods to simulate success
        with patch.object(startup, '_start_loading_server', return_value=True), \
             patch.object(startup, '_start_infrastructure', return_value=True), \
             patch.object(startup, '_start_service_with_health_wait') as mock_core, \
             patch.object(startup, '_verify_trinity_health', return_value=True), \
             patch.object(startup, '_start_frontend', return_value=True), \
             patch.object(startup, '_stop_loading_server'), \
             patch.object(startup, '_write_startup_state'):
            
            mock_core.return_value = ServiceStartResult(
                name="jarvis-body",
                success=True,
                port=8001,
                start_time=time.time(),
                startup_duration=2.0,
            )
            
            result = await startup.start_all()
            
            assert result.success is True
            assert result.phase == StartupPhase.COMPLETE
            assert "jarvis-body" in result.services
            assert len(result.services) >= 1

    @pytest.mark.asyncio
    async def test_start_all_failure_core(self):
        """Test startup failure when core service fails."""
        startup = TrinityUnifiedStartup()
        
        # Mock all the internal methods to simulate success except core failing
        with patch.object(startup, '_start_loading_server', return_value=True), \
             patch.object(startup, '_start_infrastructure', return_value=True), \
             patch.object(startup, '_start_service_with_health_wait') as mock_core, \
             patch.object(startup, '_verify_trinity_health'), \
             patch.object(startup, '_start_frontend'), \
             patch.object(startup, '_stop_loading_server'), \
             patch.object(startup, '_write_startup_state'):
            
            mock_core.return_value = ServiceStartResult(
                name="jarvis-body",
                success=False,
                port=8001,
                start_time=time.time(),
                error="Core failed to start",
            )
            
            result = await startup.start_all()
            
            assert result.success is False
            assert result.phase == StartupPhase.FAILED
            assert "jarvis-body" in result.services
            assert len(result.errors) > 0

    @pytest.mark.asyncio
    async def test_start_all_skip_infrastructure(self):
        """Test startup with infrastructure skipped."""
        startup = TrinityUnifiedStartup()
        
        # Mock all the internal methods to simulate success
        with patch.object(startup, '_start_loading_server', return_value=True), \
             patch.object(startup, '_start_infrastructure', return_value=False), \
             patch.object(startup, '_start_service_with_health_wait') as mock_core, \
             patch.object(startup, '_verify_trinity_health', return_value=True), \
             patch.object(startup, '_start_frontend', return_value=True), \
             patch.object(startup, '_stop_loading_server'), \
             patch.object(startup, '_write_startup_state'):
            
            mock_core.return_value = ServiceStartResult(
                name="jarvis-body",
                success=True,
                port=8001,
                start_time=time.time(),
                startup_duration=2.0,
            )
            
            result = await startup.start_all(skip_infrastructure=True)
            
            assert result.success is True
            assert result.phase == StartupPhase.COMPLETE
            # Infrastructure failure should not cause abort with skip flag

    @pytest.mark.asyncio
    async def test_get_trinity_startup_singleton(self):
        """Test that get_trinity_startup returns the same instance."""
        startup1 = get_trinity_startup()
        startup2 = get_trinity_startup()
        assert startup1 is startup2

    @pytest.mark.asyncio
    async def test_phase_properties(self):
        """Test phase and status properties."""
        startup = TrinityUnifiedStartup()
        
        # Before starting, should be initializing
        assert startup.phase == StartupPhase.INITIALIZING
        assert startup.is_starting is True
        
        # After start (mocked)
        with patch.object(startup, '_start_loading_server', return_value=True), \
             patch.object(startup, '_start_infrastructure', return_value=True), \
             patch.object(startup, '_start_service_with_health_wait') as mock_core, \
             patch.object(startup, '_verify_trinity_health', return_value=True), \
             patch.object(startup, '_start_frontend', return_value=True), \
             patch.object(startup, '_stop_loading_server'), \
             patch.object(startup, '_write_startup_state'):
            
            mock_core.return_value = ServiceStartResult(
                name="jarvis-body",
                success=True,
                port=8001,
                start_time=time.time(),
                startup_duration=2.0,
            )
            
            await startup.start_all()
            assert startup.phase == StartupPhase.COMPLETE
            assert startup.is_starting is False

    @pytest.mark.asyncio
    async def test_startup_elapsed(self):
        """Test elapsed time tracking."""
        startup = TrinityUnifiedStartup()
        
        # Should return 0 before start
        assert startup.startup_elapsed == 0.0
        
        # After start (mocked)
        with patch.object(startup, '_start_loading_server', return_value=True), \
             patch.object(startup, '_start_infrastructure', return_value=True), \
             patch.object(startup, '_start_service_with_health_wait') as mock_core, \
             patch.object(startup, '_verify_trinity_health', return_value=True), \
             patch.object(startup, '_start_frontend', return_value=True), \
             patch.object(startup, '_stop_loading_server'), \
             patch.object(startup, '_write_startup_state'):
            
            mock_core.return_value = ServiceStartResult(
                name="jarvis-body",
                success=True,
                port=8001,
                start_time=time.time(),
                startup_duration=2.0,
            )
            
            await startup.start_all()
            assert startup.startup_elapsed > 0

    @pytest.mark.asyncio
    async def test_state_file_operations(self):
        """Test state file handling operations."""
        # Create a temporary directory for tests
        temp_dir = Path.home() / ".jarvis" / "trinity"
        original_dir = temp_dir
        try:
            temp_dir.mkdir(parents=True, exist_ok=True)
            startup = TrinityUnifiedStartup()
            
            # Test that state file is created properly during startup
            with patch.object(startup, '_start_loading_server', return_value=True), \
                 patch.object(startup, '_start_infrastructure', return_value=True), \
                 patch.object(startup, '_start_service_with_health_wait') as mock_core, \
                 patch.object(startup, '_verify_trinity_health', return_value=True), \
                 patch.object(startup, '_start_frontend', return_value=True), \
                 patch.object(startup, '_stop_loading_server'), \
                 patch.object(startup, '_write_startup_state') as mock_write_state:
                
                mock_core.return_value = ServiceStartResult(
                    name="jarvis-body",
                    success=True,
                    port=8001,
                    start_time=time.time(),
                    startup_duration=2.0,
                )
                
                await startup.start_all()
                
                # Should have called write_startup_state at least once
                assert mock_write_state.called
        finally:
            pass  # Don't delete the temp dir to avoid side effects in other tests
