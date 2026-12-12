# [Ouroboros] Modified by Ouroboros (op=op-01a16c36-) at 2026-10-24 04:43 UTC
# Reason: `backend/core/resilience/distributed_circuit_breaker.py` has no corresponding test module. CREATE `tests/test_distribute

from __future__ import annotations
import asyncio
import json
import logging
import time
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.resilience.distributed_circuit_breaker import (
    CircuitBreaker,
    CircuitConfig,
    CircuitOpenError,
    CircuitState,
    DistributedCircuitBreakerManager,
    FailureCategory,
    get_distributed_circuit_breaker,
    shutdown_distributed_circuit_breaker,
)


def test_import_smoke_test():
    """Verify the module can be imported without errors."""
    assert CircuitBreaker is not None
    assert CircuitConfig is not None
    assert CircuitOpenError is not None
    assert CircuitState is not None
    assert DistributedCircuitBreakerManager is not None
    assert FailureCategory is not None
    assert get_distributed_circuit_breaker is not None
    assert shutdown_distributed_circuit_breaker is not None


def test_circuit_breaker_initialization():
    """Test circuit breaker initialization with default and custom configs."""
    # Default config
    cb = CircuitBreaker("test-service")
    assert cb.service_name == "test-service"
    assert cb.state == CircuitState.CLOSED
    assert cb.is_closed is True
    assert cb.is_open is False
    assert cb.is_half_open is False

    # Custom config
    config = CircuitConfig(
        failure_threshold=10,
        success_threshold=5,
        timeout_seconds=30.0,
        half_open_max_calls=2,
        sliding_window_size=30,
        min_recovery_time=2.0,
        max_recovery_time=60.0,
        recovery_multiplier=3.0,
    )
    cb_custom = CircuitBreaker("test-service-2", config=config)
    assert cb_custom._config.failure_threshold == 10
    assert cb_custom._config.success_threshold == 5
    assert cb_custom._config.timeout_seconds == 30.0
    assert cb_custom._config.half_open_max_calls == 2
    assert cb_custom._config.sliding_window_size == 30
    assert cb_custom._config.min_recovery_time == 2.0
    assert cb_custom._config.max_recovery_time == 60.0
    assert cb_custom._config.recovery_multiplier == 3.0


def test_allow_request_behavior():
    """Test the allow_request method behavior in different states."""
    cb = CircuitBreaker("test-service")
    
    # CLOSED state should allow requests
    assert asyncio.run(cb.allow_request()) is True
    
    # Simulate opening the circuit
    for _ in range(5):  # failure_threshold = 5
        asyncio.run(cb.record_failure())
    
    # OPEN state should block requests
    assert asyncio.run(cb.allow_request()) is False
    
    # Simulate time passing to enter HALF_OPEN
    with patch("time.time", return_value=time.time() + 61):  # timeout_seconds = 60
        assert asyncio.run(cb.allow_request()) is True
        # First call in half-open should be allowed
        assert cb._half_open_permits == 1
        # Second call should also be allowed (half_open_max_calls = 3)
        assert asyncio.run(cb.allow_request()) is True
        assert cb._half_open_permits == 2
        # Third call should be allowed
        assert asyncio.run(cb.allow_request()) is True
        assert cb._half_open_permits == 3
        # Fourth call should be blocked
        assert asyncio.run(cb.allow_request()) is False
        assert cb._half_open_permits == 3




def test_record_failure_behavior():
    """Test record_failure behavior and state transitions."""
    cb = CircuitBreaker("test-service")
    
    # Record failures until threshold is met (5)
    for i in range(4):
        asyncio.run(cb.record_failure())
        assert cb.state == CircuitState.CLOSED
        
    # Fifth failure should open circuit
    asyncio.run(cb.record_failure())
    assert cb.state == CircuitState.OPEN
    assert cb._metrics.failed_calls == 5
    assert cb._metrics.consecutive_failures == 5
    
    # Record another failure while OPEN should not change state but increase metrics
    asyncio.run(cb.record_failure())
    assert cb.state == CircuitState.OPEN
    assert cb._metrics.failed_calls == 6
    assert cb._metrics.consecutive_failures == 6






def test_distributed_circuit_breaker_manager():
    """Test DistributedCircuitBreakerManager functionality."""
    # Mock Redis client
    mock_redis = AsyncMock()
    
    # Create manager
    from backend.core.resilience.distributed_circuit_breaker import DistributedCircuitBreakerManager
    manager = DistributedCircuitBreakerManager(redis_client=mock_redis)
    
    # Test get_or_create
    cb1 = asyncio.run(manager.get_or_create("service-1"))
    assert cb1.service_name == "service-1"
    
    # Test get existing
    cb2 = asyncio.run(manager.get("service-1"))
    assert cb2 is cb1
    
    # Test that manager has the correct breaker
    assert len(manager._breakers) == 1


def test_circuit_breaker_with_excluded_exceptions():
    """Test circuit breaker with excluded exceptions."""
    class CustomException(Exception):
        pass
    
    config = CircuitConfig(
        excluded_exceptions={CustomException}
    )
    cb = CircuitBreaker("test-service", config=config)
    
    # Record a failure that should be excluded
    asyncio.run(cb.record_failure(exception=CustomException()))
    
    # Should still be closed since the exception was excluded
    assert cb.state == CircuitState.CLOSED
    assert cb._metrics.failed_calls == 0


