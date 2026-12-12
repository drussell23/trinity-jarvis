# [Ouroboros] Modified by Ouroboros (op=op-01a16c0c-) at 2026-10-24 03:57 UTC
# Reason: `backend/core/proxy/distributed_leader.py` has no corresponding test module. CREATE `tests/test_distributed_leader.py` c

from __future__ import annotations
import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, Optional
import pytest
from unittest.mock import patch, MagicMock, AsyncMock

from backend.core.proxy.distributed_leader import (
    LeaderElectionConfig,
    LeaderState,
    ElectionResult,
    LeaderIdentity,
    LeaderHeartbeat,
    ElectionOutcome,
    FileLock,
    DistributedProxyLeader,
    cleanup_stale_files,
    get_distributed_leader,
    run_leader_election,
    create_proxy_leader,
)


class TestDistributedLeader:
    """Test DistributedProxyLeader class."""

    @pytest.mark.asyncio
    async def test_import_smoke(self) -> None:
        """Ensure all public imports work correctly."""
        # This test ensures no import errors in the module
        assert LeaderElectionConfig is not None
        assert LeaderState is not None
        assert ElectionResult is not None
        assert LeaderIdentity is not None
        assert LeaderHeartbeat is not None
        assert ElectionOutcome is not None
        assert FileLock is not None
        assert DistributedProxyLeader is not None
        assert cleanup_stale_files is not None
        assert get_distributed_leader is not None
        assert run_leader_election is not None
        assert create_proxy_leader is not None

    @pytest.mark.asyncio
    async def test_leader_identity_creation(self) -> None:
        """Test LeaderIdentity creation and serialization."""
        identity = LeaderIdentity.create(repo_name="test_repo")
        assert identity.hostname != ""
        assert identity.pid > 0
        assert identity.start_time > 0
        assert identity.instance_uuid != ""
        assert identity.repo_name == "test_repo"

        # Test to_dict and from_dict
        data = identity.to_dict()
        restored = LeaderIdentity.from_dict(data)
        assert restored == identity

        # Test id_string
        assert identity.id_string != ""
        assert ":" in identity.id_string



    @pytest.mark.asyncio
    async def test_file_lock_context_manager(self, tmp_path: Path) -> None:
        """Test FileLock context manager."""
        lock_path = tmp_path / "test.lock"
        lock = FileLock(lock_path, timeout=1.0)

        # Test context manager
        with lock.locked(blocking=True) as acquired:
            assert acquired is True

        # Should be able to acquire again after exit
        assert lock.acquire(blocking=True) is True
        lock.release()

    @pytest.mark.asyncio
    async def test_leader_election_config_defaults(self) -> None:
        """Test LeaderElectionConfig default values."""
        config = LeaderElectionConfig()
        assert config.heartbeat_interval == 5.0
        assert config.election_timeout_min == 3.0
        assert config.election_timeout_max == 10.0
        assert config.lease_duration == 15.0
        assert config.lock_timeout == 5.0
        assert config.max_election_attempts == 5

    @pytest.mark.asyncio
    async def test_leader_election_config_from_env(self, tmp_path: Path) -> None:
        """Test LeaderElectionConfig from environment variables."""
        with patch.dict(os.environ, {
            "PROXY_LEADER_HEARTBEAT_INTERVAL": "10.0",
            "PROXY_LEADER_ELECTION_TIMEOUT_MIN": "5.0",
            "PROXY_LEADER_ELECTION_TIMEOUT_MAX": "20.0",
            "PROXY_LEADER_LEASE_DURATION": "30.0",
            "PROXY_LEADER_LOCK_TIMEOUT": "10.0",
            "PROXY_LEADER_MAX_ELECTION_ATTEMPTS": "10",
            "PROXY_LEADER_STATE_DIR": str(tmp_path / "custom_state"),
        }):
            config = LeaderElectionConfig()
            assert config.heartbeat_interval == 10.0
            assert config.election_timeout_min == 5.0
            assert config.election_timeout_max == 20.0
            assert config.lease_duration == 30.0
            assert config.lock_timeout == 10.0
            assert config.max_election_attempts == 10
            assert config.state_dir == tmp_path / "custom_state"

    @pytest.mark.asyncio
    async def test_leader_election_config_paths(self, tmp_path: Path) -> None:
        """Test LeaderElectionConfig path properties."""
        with patch.dict(os.environ, {"PROXY_LEADER_STATE_DIR": str(tmp_path)}):
            config = LeaderElectionConfig()
            assert config.lock_file_path == tmp_path / "proxy_leader.lock"
            assert config.state_file_path == tmp_path / "proxy_leader_state.json"
            assert config.heartbeat_file_path == tmp_path / "proxy_leader_heartbeat.json"



    @pytest.mark.asyncio
    async def test_election_outcome_serialization(self) -> None:
        """Test ElectionOutcome serialization."""
        identity = LeaderIdentity.create()
        outcome = ElectionOutcome(
            result=ElectionResult.WON,
            is_leader=True,
            leader_id=identity,
            term=1,
            message="Election won",
            election_duration_ms=100.0
        )

        data = outcome.to_dict()
        restored = ElectionOutcome(
            result=ElectionResult(data["result"]),
            is_leader=data["is_leader"],
            leader_id=LeaderIdentity.from_dict(data["leader_id"]) if data["leader_id"] else None,
            term=data["term"],
            message=data["message"],
            election_duration_ms=data["election_duration_ms"]
        )

        assert restored.result == outcome.result
        assert restored.is_leader == outcome.is_leader
        assert restored.term == outcome.term
        assert restored.message == outcome.message
        assert restored.election_duration_ms == outcome.election_duration_ms


    @pytest.mark.asyncio
    async def test_get_distributed_leader(self, tmp_path: Path) -> None:
        """Test get_distributed_leader function."""
        with patch.dict(os.environ, {"PROXY_LEADER_STATE_DIR": str(tmp_path)}):
            leader1 = get_distributed_leader()
            leader2 = get_distributed_leader()
            assert leader1 is leader2  # Should return same instance


    @pytest.mark.asyncio
    async def test_run_leader_election(self, tmp_path: Path) -> None:
        """Test run_leader_election function."""
        with patch.dict(os.environ, {"PROXY_LEADER_STATE_DIR": str(tmp_path)}):
            leader = create_proxy_leader()
            outcome = await run_leader_election(leader)
            assert isinstance(outcome, ElectionOutcome)
            # The first election should result in winning the election
            assert outcome.is_leader is True
