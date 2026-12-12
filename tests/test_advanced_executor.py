# [Ouroboros] Modified by Ouroboros (op=op-01a1576b-) at 2026-10-20 04:05 UTC
# Reason: `backend/macos_helper/autonomy/advanced_executor.py` has no corresponding test module. CREATE `tests/test_advanced_execu

import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from typing import Any, Dict, Optional

from backend.macos_helper.autonomy.advanced_executor import (
    ExecutionStatus,
    RetryStrategy,
    CircuitBreakerState,
    FailureType,
    ExecutionContext,
    ExecutionResult,
    CircuitBreaker,
    RollbackEntry,
    AdvancedExecutorConfig,
    RollbackManager,
    AdvancedActionExecutor,
)


class TestCircuitBreaker:
    def test_can_execute_closed(self):
        cb = CircuitBreaker(action_type=MagicMock(), threshold=5, reset_timeout_seconds=60.0)
        cb.state = CircuitBreakerState.CLOSED
        allowed, msg = cb.can_execute()
        assert allowed is True
        assert msg == ""


    def test_can_execute_open_ready(self):
        cb = CircuitBreaker(action_type=MagicMock(), threshold=5, reset_timeout_seconds=0.1)
        cb.state = CircuitBreakerState.OPEN
        cb.last_state_change = asyncio.get_event_loop().time() - 1.0  # Make it old
        # Manually set the time to simulate reset
        import datetime
        cb.last_state_change = datetime.datetime.now() - datetime.timedelta(seconds=1)
        allowed, msg = cb.can_execute()
        assert allowed is True
        assert msg == ""


    def test_record_failure_threshold_reached(self):
        cb = CircuitBreaker(action_type=MagicMock(), threshold=2, reset_timeout_seconds=60.0)
        cb.failure_count = 1
        cb.record_failure()
        assert cb.failure_count == 2
        assert cb.state == CircuitBreakerState.OPEN

    def test_reset(self):
        cb = CircuitBreaker(action_type=MagicMock(), threshold=5, reset_timeout_seconds=60.0)
        cb.failure_count = 3
        cb.record_failure()
        cb.reset()
        assert cb.state == CircuitBreakerState.CLOSED
        assert cb.failure_count == 0


class TestRollbackManager:
    @pytest.mark.asyncio
    async def test_push_and_rollback_last(self):
        rm = RollbackManager(max_stack_size=5, expiry_minutes=10)
        mock_handler = AsyncMock(return_value=True)
        await rm.push(MagicMock(), "test_id", mock_handler, {"data": "value"})
        success, msg = await rm.rollback_last()
        assert success is True
        assert "Rolled back" in msg

    @pytest.mark.asyncio
    async def test_rollback_by_id(self):
        rm = RollbackManager(max_stack_size=5, expiry_minutes=10)
        mock_handler = AsyncMock(return_value=True)
        await rm.push(MagicMock(), "test_id", mock_handler, {"data": "value"})
        success, msg = await rm.rollback_by_id("test_id")
        assert success is True
        assert "Rolled back execution test_id" in msg

    @pytest.mark.asyncio
    async def test_rollback_last_empty(self):
        rm = RollbackManager(max_stack_size=5, expiry_minutes=10)
        success, msg = await rm.rollback_last()
        assert success is False
        assert "No actions to rollback" in msg

    @pytest.mark.asyncio
    async def test_rollback_by_id_not_found(self):
        rm = RollbackManager(max_stack_size=5, expiry_minutes=10)
        success, msg = await rm.rollback_by_id("nonexistent")
        assert success is False
        assert "No rollback available" in msg


class TestAdvancedExecutorConfig:
    def test_from_env(self):
        with patch.dict('os.environ', {
            'JARVIS_EXECUTOR_TIMEOUT': '60',
            'JARVIS_EXECUTOR_MAX_RETRIES': '5',
            'JARVIS_EXECUTOR_CIRCUIT_THRESHOLD': '10',
            'JARVIS_EXECUTOR_CIRCUIT_RESET': '120',
            'JARVIS_EXECUTOR_CIRCUIT_ENABLED': 'false',
            'JARVIS_EXECUTOR_DRY_RUN': 'true',
            'JARVIS_EXECUTOR_VALIDATION': 'false',
            'JARVIS_EXECUTOR_PERMISSION_CHECK': 'false',
            'JARVIS_EXECUTOR_MAX_CONCURRENT': '20',
        }):
            config = AdvancedExecutorConfig.from_env()
            assert config.default_timeout_seconds == 60.0
            assert config.max_retries == 5
            assert config.circuit_breaker_threshold == 10
            assert config.circuit_breaker_reset_seconds == 120.0
            assert config.circuit_breaker_enabled is False
            assert config.dry_run_mode is True
            assert config.validation_enabled is False
            assert config.permission_check_enabled is False
            assert config.max_concurrent_executions == 20


class TestAdvancedActionExecutor:
    def test_init(self):
        executor = AdvancedActionExecutor()
        assert executor._is_running is False



    @pytest.mark.asyncio
    async def test_execute_failure(self):
        executor = AdvancedActionExecutor()
        with patch.object(executor, '_execute_with_retry', return_value=MagicMock(success=False)):
            result = await executor.execute(
                action_type=MagicMock(),
                params={"test": "data"}
            )
            assert result.success is False





class TestRollbackEntry:
    def test_is_expired(self):
        entry = RollbackEntry(
            action_type=MagicMock(),
            execution_id="test_id",
            rollback_handler=AsyncMock(),
            rollback_data={"data": "value"},
            expires_at=None
        )
        assert entry.is_expired is False

    def test_is_expired_with_expiry(self):
        import datetime
        entry = RollbackEntry(
            action_type=MagicMock(),
            execution_id="test_id",
            rollback_handler=AsyncMock(),
            rollback_data={"data": "value"},
            expires_at=datetime.datetime.now() - datetime.timedelta(minutes=1)
        )
        assert entry.is_expired is True
