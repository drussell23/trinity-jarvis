# [Ouroboros] Modified by Ouroboros (op=op-01a168a5-) at 2026-10-23 12:07 UTC
# Reason: `backend/core/trinity_ipc.py` has no corresponding test module. CREATE `tests/test_trinity_ipc.py` containing focused te

from __future__ import annotations
import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Any
import pytest
from unittest.mock import patch, MagicMock

# Import the module under test
from backend.core.trinity_ipc import (
    ComponentType,
    CommandPriority,
    TrinityIPCConfig,
    HeartbeatData,
    TrinityCommand,
    CommandResponse,
    stamp_ipc_message,
    validate_ipc_message,
    is_pid_alive,
    generate_id,
    AtomicIPCFile,
    TrinityIPCBus,
    get_trinity_ipc_bus,
    get_trinity_ipc_bus_sync,
    close_trinity_ipc_bus,
)


@pytest.fixture
async def ipc_config(tmp_path: Path) -> TrinityIPCConfig:
    """Provide a test IPC config with temporary directories."""
    # Set environment variables for testing
    with patch.dict(os.environ, {
        "TRINITY_DIR": str(tmp_path / "trinity"),
        "TRINITY_LOCK_TIMEOUT": "5.0",
        "TRINITY_LOCK_STALE_TIMEOUT": "60.0",
        "TRINITY_FILE_OPERATION_TIMEOUT": "2.0",
        "TRINITY_IPC_POLL_INTERVAL": "0.05",
    }):
        config = TrinityIPCConfig()
        yield config


@pytest.fixture
async def ipc_bus(ipc_config: TrinityIPCConfig) -> TrinityIPCBus:
    """Provide a test IPC bus."""
    bus = get_trinity_ipc_bus(ipc_config)
    yield bus
    close_trinity_ipc_bus(bus)


def test_import_smoke() -> None:
    """Ensure all public imports work correctly."""
    # This test ensures no import errors in the module
    assert ComponentType is not None
    assert CommandPriority is not None
    assert TrinityIPCConfig is not None
    assert HeartbeatData is not None
    assert TrinityCommand is not None
    assert CommandResponse is not None
    assert stamp_ipc_message is not None
    assert validate_ipc_message is not None
    assert is_pid_alive is not None
    assert generate_id is not None
    assert AtomicIPCFile is not None
    assert TrinityIPCBus is not None
    assert get_trinity_ipc_bus is not None
    assert get_trinity_ipc_bus_sync is not None
    assert close_trinity_ipc_bus is not None


def test_component_type_enum() -> None:
    """Test ComponentType enum values."""
    assert ComponentType.JARVIS_BODY.value == "jarvis_body"
    assert ComponentType.JARVIS_PRIME.value == "jarvis_prime"
    assert ComponentType.REACTOR_CORE.value == "reactor_core"
    assert ComponentType.CODING_COUNCIL.value == "coding_council"


def test_command_priority_enum() -> None:
    """Test CommandPriority enum values."""
    assert CommandPriority.CRITICAL.value == 0
    assert CommandPriority.HIGH.value == 1
    assert CommandPriority.NORMAL.value == 2
    assert CommandPriority.LOW.value == 3


def test_trinity_ipc_config_defaults() -> None:
    """Test default configuration values."""
    config = TrinityIPCConfig()
    from backend.core.state_dirs import get as _state_dirs
    assert config.trinity_dir == _state_dirs().data_dir / "trinity"      # under the data folder
    assert config.lock_timeout == 30.0
    assert config.lock_stale_timeout == 300.0
    assert config.file_operation_timeout == 10.0
    assert config.poll_interval == 0.1




def test_heartbeat_data_creation() -> None:
    """Test HeartbeatData creation and basic properties."""
    heartbeat = HeartbeatData(
        component_type=ComponentType.JARVIS_BODY,
        component_id="test-body-1",
        timestamp=1234567890.0,
        pid=1234,
        host="localhost",
        status="ready",
        uptime_seconds=3600.0,
        version="81.0",
        metrics={"cpu": 50, "mem": 25},
        dependencies_ready={"db": True, "cache": False},
        startup_phase=True,
        startup_progress_pct=75.0,
        startup_step="initializing",
        registered_at=1234567800.0,
    )

    assert heartbeat.component_type == ComponentType.JARVIS_BODY
    assert heartbeat.component_id == "test-body-1"
    assert heartbeat.timestamp == 1234567890.0
    assert heartbeat.pid == 1234
    assert heartbeat.host == "localhost"
    assert heartbeat.status == "ready"
    assert heartbeat.uptime_seconds == 3600.0
    assert heartbeat.version == "81.0"
    assert heartbeat.metrics["cpu"] == 50
    assert heartbeat.dependencies_ready["db"] is True
    assert heartbeat.startup_phase is True
    assert heartbeat.startup_progress_pct == 75.0
    assert heartbeat.startup_step == "initializing"
    assert heartbeat.registered_at == 1234567800.0


def test_heartbeat_data_from_dict() -> None:
    """Test HeartbeatData.from_dict method."""
    data = {
        "component_type": "jarvis_body",
        "component_id": "test-body-1",
        "timestamp": 1234567890.0,
        "pid": 1234,
        "host": "localhost",
        "status": "ready",
        "uptime_seconds": 3600.0,
        "version": "81.0",
        "metrics": {"cpu": 50, "mem": 25},
        "dependencies_ready": {"db": True, "cache": False},
        "startup_phase": True,
        "startup_progress_pct": 75.0,
        "startup_step": "initializing",
        "registered_at": 1234567800.0,
    }

    heartbeat = HeartbeatData.from_dict(data)
    assert heartbeat.component_type == ComponentType.JARVIS_BODY
    assert heartbeat.component_id == "test-body-1"
    assert heartbeat.timestamp == 1234567890.0
    assert heartbeat.pid == 1234
    assert heartbeat.host == "localhost"
    assert heartbeat.status == "ready"
    assert heartbeat.uptime_seconds == 3600.0
    assert heartbeat.version == "81.0"
    assert heartbeat.metrics["cpu"] == 50
    assert heartbeat.dependencies_ready["db"] is True
    assert heartbeat.startup_phase is True
    assert heartbeat.startup_progress_pct == 75.0
    assert heartbeat.startup_step == "initializing"
    assert heartbeat.registered_at == 1234567800.0


def test_heartbeat_data_from_dict_invalid() -> None:
    """Test HeartbeatData.from_dict with invalid data."""
    # Test with non-dict input
    with pytest.raises(TypeError):
        HeartbeatData.from_dict("not a dict")

    # Test with missing required fields
    data = {}
    heartbeat = HeartbeatData.from_dict(data)
    assert heartbeat.component_type == ComponentType.JARVIS_BODY
    assert heartbeat.component_id == "unknown"
    assert heartbeat.timestamp == 0.0
    assert heartbeat.pid == 0
    assert heartbeat.host == "unknown"
    assert heartbeat.status == "unknown"
    assert heartbeat.uptime_seconds == 0.0
    assert heartbeat.version == "unknown"
    assert heartbeat.metrics == {}
    assert heartbeat.dependencies_ready == {}
    assert heartbeat.startup_phase is True
    assert heartbeat.startup_progress_pct == 0.0
    assert heartbeat.startup_step == ""
    assert heartbeat.registered_at == 0.0


def test_trinity_command_creation() -> None:
    """Test TrinityCommand creation."""
    command = TrinityCommand(
        command_id="cmd-123",
        source=ComponentType.JARVIS_BODY,
        target=ComponentType.JARVIS_PRIME,
        action="test_action",
        payload={"key": "value"},
        priority=CommandPriority.HIGH,
        timeout_seconds=60.0,
        correlation_id="corr-456",
    )

    assert command.command_id == "cmd-123"
    assert command.source == ComponentType.JARVIS_BODY
    assert command.target == ComponentType.JARVIS_PRIME
    assert command.action == "test_action"
    assert command.payload["key"] == "value"
    assert command.priority == CommandPriority.HIGH
    assert command.timeout_seconds == 60.0
    assert command.correlation_id == "corr-456"


def test_command_response_creation() -> None:
    """Test CommandResponse creation."""
    response = CommandResponse(
        response_id="resp-123",
        command_id="cmd-123",
        source=ComponentType.JARVIS_PRIME,
        success=True,
        result={"data": "success"},
        error=None,
    )

    assert response.response_id == "resp-123"
    assert response.command_id == "cmd-123"
    assert response.source == ComponentType.JARVIS_PRIME
    assert response.success is True
    assert response.result["data"] == "success"
    assert response.error is None


def test_stamp_ipc_message() -> None:
    """Test stamp_ipc_message function."""
    data = {"test": "data"}
    stamped = stamp_ipc_message(data)

    assert "_v" in stamped
    assert "_msg_id" in stamped
    assert "_ts" in stamped
    assert stamped["test"] == "data"


def test_validate_ipc_message_valid() -> None:
    """Test validate_ipc_message with valid message."""
    data = {
        "_v": 1,
        "_msg_id": "msg-123",
        "_ts": 1234567890.0,
        "test": "data"
    }

    # Should pass validation
    assert validate_ipc_message(data) is True


def test_validate_ipc_message_invalid() -> None:
    """Test validate_ipc_message with invalid message."""
    # Test with old message (older than 60 seconds)
    data = {
        "_v": 1,
        "_msg_id": "msg-123",
        "_ts": 1234567800.0,  # 90 seconds old
        "test": "data"
    }

    # Should fail validation due to age
    assert validate_ipc_message(data, max_age=60.0) is False


def test_validate_ipc_message_deduplication() -> None:
    """Test validate_ipc_message deduplication."""
    data = {
        "_v": 1,
        "_msg_id": "msg-123",
        "_ts": 1234567890.0,
        "test": "data"
    }

    # First time should pass
    assert validate_ipc_message(data, deduplicate=True) is True

    # Second time should fail due to deduplication
    assert validate_ipc_message(data, deduplicate=True) is False


def test_is_pid_alive() -> None:
    """Test is_pid_alive function."""
    # Test with invalid PID
    assert is_pid_alive(0) is False
    assert is_pid_alive(-1) is False

    # Test with valid PID (should be False in test environment)
    assert is_pid_alive(999999) is False  # Assuming this PID doesn't exist


def test_generate_id() -> None:
    """Test generate_id function."""
    id1 = generate_id()
    id2 = generate_id()

    assert isinstance(id1, str)
    assert isinstance(id2, str)
    assert len(id1) > 0
    assert len(id2) > 0
    assert id1 != id2  # Should be unique


class TestAtomicIPCFile:
    """Test AtomicIPCFile class."""


    @pytest.mark.asyncio
    async def test_atomic_ipc_file_read_write(self, tmp_path: Path) -> None:
        """Test read/write operations on AtomicIPCFile."""
        file_path = tmp_path / "test_file.json"
        config = TrinityIPCConfig()
        atomic_file = AtomicIPCFile(file_path, config)

        # Test write
        data_to_write = {"key": "value", "number": 42}
        await atomic_file.write_atomic(data_to_write)

        # Test read
        result = await atomic_file.read_atomic()
        assert result is not None
        assert result["key"] == "value"
        assert result["number"] == 42

        # Test read non-existent file
        non_existent_path = tmp_path / "non_existent.json"
        non_existent_file = AtomicIPCFile(non_existent_path, config)
        result = await non_existent_file.read_atomic()
        assert result is None

    @pytest.mark.asyncio
    async def test_atomic_ipc_file_update(self, tmp_path: Path) -> None:
        """Test update operations on AtomicIPCFile."""
        file_path = tmp_path / "test_file.json"
        config = TrinityIPCConfig()
        atomic_file = AtomicIPCFile(file_path, config)

        # Test initial write
        data_to_write = {"key": "value", "number": 42}
        await atomic_file.write_atomic(data_to_write)

        # Test update
        def update_func(current_data: dict) -> dict:
            current_data["updated"] = True
            return current_data

        await atomic_file.update_atomic(update_func)

        # Verify update
        result = await atomic_file.read_atomic()
        assert result is not None
        assert result["key"] == "value"
        assert result["number"] == 42
        assert result["updated"] is True
