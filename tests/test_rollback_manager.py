#!/usr/bin/env python3
# [Ouroboros] Modified by Ouroboros (op=op-01a16d1a-) at 2026-10-24 08:52 UTC
# Reason: `backend/core/supervisor/rollback_manager.py` has no corresponding test module. CREATE `tests/test_rollback_manager.py` 

"""
Test suite for RollbackManager and DeadManSwitch.
"""

from __future__ import annotations
import asyncio
import json
import logging
import os
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.supervisor.rollback_manager import (
    BootMetrics,
    DeadManSwitch,
    HeartbeatResult,
    HeartbeatStatus,
    ProbationState,
    ProbationStatus,
    RollbackDecision,
    RollbackManager,
    VersionSnapshot,
)
from backend.core.supervisor.supervisor_config import SupervisorConfig


class TestRollbackManager:
    def test_import_smoke(self):
        """Ensure the module imports without errors."""
        assert RollbackManager is not None
        assert DeadManSwitch is not None
        assert ProbationState is not None

    @pytest.mark.asyncio
    async def test_rollback_manager_initialization(self):
        """Test basic initialization of RollbackManager."""
        with tempfile.TemporaryDirectory() as tmpdir:
            config = SupervisorConfig()
            manager = RollbackManager(config=config, repo_path=Path(tmpdir))
            assert manager is not None
            assert manager._initialized is False

    @pytest.mark.asyncio
    async def test_rollback_manager_initialize_already_initialized(self):
        """Test that initialize does nothing if already initialized."""
        with tempfile.TemporaryDirectory() as tmpdir:
            config = SupervisorConfig()
            manager = RollbackManager(config=config, repo_path=Path(tmpdir))
            await manager.initialize()
            assert manager._initialized is True
            # Call again - should not reinitialize
            await manager.initialize()
            assert manager._initialized is True




class TestProbationStatus:
    def test_success_rate_zero_heartbeats(self):
        """Test success rate calculation with zero heartbeats."""
        status = ProbationStatus()
        assert status.success_rate == 0.0

    def test_success_rate_with_heartbeats(self):
        """Test success rate calculation with some heartbeats."""
        status = ProbationStatus(
            total_heartbeats=5,
            successful_heartbeats=3
        )
        assert status.success_rate == 0.6

    def test_is_probation_active_false(self):
        """Test that probation is not active when in inactive state."""
        status = ProbationStatus(state=ProbationState.INACTIVE)
        assert status.is_probation_active is False

    def test_is_probation_active_true(self):
        """Test that probation is active when monitoring or failing."""
        status1 = ProbationStatus(state=ProbationState.MONITORING)
        status2 = ProbationStatus(state=ProbationState.FAILING)
        assert status1.is_probation_active is True
        assert status2.is_probation_active is True


class TestHeartbeatResult:
    def test_heartbeat_result_creation(self):
        """Test creating a heartbeat result."""
        result = HeartbeatResult(
            endpoint="http://test.com",
            status=HeartbeatStatus.ALIVE,
            response_time_ms=100.0,
            http_status=200
        )
        assert result.endpoint == "http://test.com"
        assert result.status == HeartbeatStatus.ALIVE
        assert result.response_time_ms == 100.0
        assert result.http_status == 200
        assert isinstance(result.timestamp, datetime)


class TestRollbackDecision:
    def test_rollback_decision_creation(self):
        """Test creating a rollback decision."""
        decision = RollbackDecision(
            should_rollback=True,
            reason="test reason",
            confidence=0.95,
            target_commit="abc123def456",
            is_emergency=True
        )
        assert decision.should_rollback is True
        assert decision.reason == "test reason"
        assert decision.confidence == 0.95
        assert decision.target_commit == "abc123def456"
        assert decision.is_emergency is True


class TestBootMetrics:
    def test_boot_metrics_creation(self):
        """Test creating boot metrics."""
        metrics = BootMetrics(
            commit="abc123",
            boot_time_seconds=5.0,
            components_ready=4,
            health_score_at_stability=0.9,
            was_post_update=True,
            succeeded=True
        )
        assert metrics.commit == "abc123"
        assert metrics.boot_time_seconds == 5.0
        assert metrics.components_ready == 4
        assert metrics.health_score_at_stability == 0.9
        assert metrics.was_post_update is True
        assert metrics.succeeded is True


class TestVersionSnapshot:
    def test_version_snapshot_to_dict(self):
        """Test converting version snapshot to dictionary."""
        snapshot = VersionSnapshot(
            id=1,
            git_commit="abc123",
            git_branch="main",
            pip_freeze="requests==2.28.0",
            is_stable=True,
            boot_count=5,
            crash_count=2
        )
        data = snapshot.to_dict()
        assert data["id"] == 1
        assert data["git_commit"] == "abc123"
        assert data["git_branch"] == "main"
        assert data["pip_freeze"] == "requests==2.28.0"
        assert data["is_stable"] is True
        assert data["boot_count"] == 5
        assert data["crash_count"] == 2

    def test_version_snapshot_from_dict(self):
        """Test creating version snapshot from dictionary."""
        data = {
            "id": 1,
            "git_commit": "abc123",
            "git_branch": "main",
            "timestamp": datetime.now().isoformat(),
            "pip_freeze": "requests==2.28.0",
            "is_stable": True,
            "boot_count": 5,
            "crash_count": 2,
            "notes": "test note"
        }
        snapshot = VersionSnapshot.from_dict(data)
        assert snapshot.id == 1
        assert snapshot.git_commit == "abc123"
        assert snapshot.git_branch == "main"
        assert snapshot.pip_freeze == "requests==2.28.0"
        assert snapshot.is_stable is True
        assert snapshot.boot_count == 5
        assert snapshot.crash_count == 2
        assert snapshot.notes == "test note"


class TestDeadManSwitch:
    def test_dms_initialization(self):
        """Test initializing DeadManSwitch."""
        config = SupervisorConfig()
        dms = DeadManSwitch(config=config)
        assert dms is not None

    @pytest.mark.asyncio
    async def test_dms_start_probation_disabled(self):
        """Test starting probation when DMS is disabled."""
        config = SupervisorConfig()
        config.dead_man_switch.enabled = False
        dms = DeadManSwitch(config=config)
        
        with patch('os.environ') as mock_env:
            await dms.start_probation(update_commit="abc123", previous_commit="def456")
            # Should not set environment variables
            assert not mock_env.__setitem__.called

    @pytest.mark.asyncio
    async def test_dms_start_probation_enabled(self):
        """Test starting probation when DMS is enabled."""
        config = SupervisorConfig()
        dms = DeadManSwitch(config=config)
        
        with patch('os.environ') as mock_env:
            await dms.start_probation(update_commit="abc123", previous_commit="def456")
            # Should set environment variables
            assert mock_env.__setitem__.called
            mock_env.__setitem__.assert_any_call("JARVIS_DMS_ACTIVE", "1")
            mock_env.__setitem__.assert_any_call("JARVIS_DMS_UPDATE_COMMIT", "abc123")

    @pytest.mark.asyncio
    async def test_dms_handle_crash(self):
        """Test handling a crash during probation."""
        config = SupervisorConfig()
        dms = DeadManSwitch(config=config)
        
        # Set up a status with previous commit
        dms._status = ProbationStatus(
            state=ProbationState.MONITORING,
            previous_commit="def456"
        )
        
        decision = await dms.handle_crash(127)
        assert decision.should_rollback is True
        assert "Process crashed" in decision.reason
        assert decision.confidence == 1.0
        assert decision.target_commit == "def456"
        assert decision.is_emergency is True

    @pytest.mark.asyncio
    async def test_dms_handle_crash_not_in_probation(self):
        """Test handling a crash when not in probation period."""
        config = SupervisorConfig()
        dms = DeadManSwitch(config=config)
        
        # Set up status with inactive state
        dms._status = ProbationStatus(state=ProbationState.INACTIVE)
        
        decision = await dms.handle_crash(127)
        assert decision.should_rollback is False
        assert "Not in probation period" in decision.reason
