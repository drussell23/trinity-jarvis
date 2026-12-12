# [Ouroboros] Modified by Ouroboros (op=op-01a16c6a-) at 2026-10-24 05:40 UTC
# Reason: `backend/core/resilience/cross_repo_circuit_breaker.py` has no corresponding test module. CREATE `tests/test_cross_repo_

from __future__ import annotations
import asyncio
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional
from unittest.mock import MagicMock, patch
import pytest

from backend.core.resilience.cross_repo_circuit_breaker import (
    CircuitBreakerConfig,
    CircuitOpenError,
    CircuitState,
    CrossRepoCircuitBreaker,
    FailureClassifier,
    FailureType,
    TierHealth,
)


class TestCrossRepoCircuitBreaker:
    @pytest.mark.asyncio
    async def test_import_smoke(self):
        # Verify module can be imported and basic classes are accessible
        assert CircuitBreakerConfig
        assert CrossRepoCircuitBreaker
        assert FailureType
        assert CircuitState
        assert TierHealth
        assert FailureClassifier

    @pytest.mark.asyncio
    async def test_execute_success(self):
        breaker = CrossRepoCircuitBreaker("test_breaker")
        
        async def mock_func():
            return "success"
        
        result = await breaker.execute("tier1", mock_func)
        assert result == "success"
        
        # Verify tier was created and updated
        health = breaker.get_tier_health("tier1")
        assert health.state == CircuitState.CLOSED
        assert health.total_successes == 1




    @pytest.mark.asyncio
    async def test_get_tier_health(self):
        breaker = CrossRepoCircuitBreaker("test_breaker")
        
        health = breaker.get_tier_health("nonexistent")
        assert isinstance(health, TierHealth)
        assert health.tier_name == "nonexistent"
        assert health.state == CircuitState.CLOSED

    @pytest.mark.asyncio
    async def test_get_healthy_tiers(self):
        breaker = CrossRepoCircuitBreaker("test_breaker")
        
        # Initially empty
        assert breaker.get_healthy_tiers() == []
        
        # Add some tiers
        async def mock_func():
            return "success"
        
        await breaker.execute("tier1", mock_func)
        await breaker.execute("tier2", mock_func)
        
        # Both should be healthy now
        assert set(breaker.get_healthy_tiers()) == {"tier1", "tier2"}

    @pytest.mark.asyncio
    async def test_get_available_tiers(self):
        breaker = CrossRepoCircuitBreaker("test_breaker")
        
        # Initially empty
        assert breaker.get_available_tiers() == []
        
        # Add some tiers
        async def mock_func():
            return "success"
        
        await breaker.execute("tier1", mock_func)
        await breaker.execute("tier2", mock_func)
        
        # Both should be available now
        assert set(breaker.get_available_tiers()) == {"tier1", "tier2"}

    @pytest.mark.asyncio
    async def test_force_open_close(self):
        breaker = CrossRepoCircuitBreaker("test_breaker")
        
        # Force open a tier
        await breaker.force_open("tier1")
        health = breaker.get_tier_health("tier1")
        assert health.state == CircuitState.OPEN
        
        # Force close it
        await breaker.force_close("tier1")
        health = breaker.get_tier_health("tier1")
        assert health.state == CircuitState.CLOSED


    @pytest.mark.asyncio
    async def test_get_status(self):
        breaker = CrossRepoCircuitBreaker("test_breaker")
        
        status = breaker.get_status()
        assert status["name"] == "test_breaker"
        assert status["overall_healthy"] is True  # No tiers yet
        assert status["any_circuit_open"] is False
        assert status["total_tiers"] == 0


    @pytest.mark.asyncio
    async def test_failure_classifier(self):
        # Test classification of different exceptions
        error = ConnectionError("connection timeout")
        failure_type = FailureClassifier.classify(error)
        assert failure_type == FailureType.NETWORK
        
        error = asyncio.TimeoutError()
        failure_type = FailureClassifier.classify(error)
        assert failure_type == FailureType.TIMEOUT
        
        error = ValueError("invalid input")
        failure_type = FailureClassifier.classify(error)
        assert failure_type == FailureType.VALIDATION

    @pytest.mark.asyncio
    async def test_is_retriable(self):
        # Test retriable failure types
        assert FailureClassifier.is_retriable(FailureType.NETWORK) is True
        assert FailureClassifier.is_retriable(FailureType.TIMEOUT) is True
        assert FailureClassifier.is_retriable(FailureType.RATE_LIMIT) is True
        
        # Test non-retriable failure types
        assert FailureClassifier.is_retriable(FailureType.AUTH) is False
        assert FailureClassifier.is_retriable(FailureType.INTERNAL) is True
