# [Ouroboros] Modified by Ouroboros (op=op-01a16a31-) at 2026-10-23 19:18 UTC
# Reason: `backend/core/prime_router.py` has no corresponding test module. CREATE `tests/test_prime_router.py` containing focused 

from __future__ import annotations
import asyncio
import logging
import os
import time
from typing import Any, Dict, List, Optional
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from backend.core.prime_router import (
    PrimeRouter,
    PrimeRouterConfig,
    RoutingDecision,
    RouterResponse,
    RoutingMetrics,
    generation_ok,
    generation_failure,
    GenerationUnavailable,
    require_generation,
    unanswered_reply,
    compute_remaining,
    wire_boot_routing_policy,
    MirrorModeError,
)


class _FakeClient:
    def __init__(self, answer: str = "fake answer"):
        self.answer = answer

    async def generate(self, *args, **kwargs):
        return RouterResponse(
            content=self.answer,
            source="local_prime",
            latency_ms=10.0,
            model="fake-model",
            tokens_used=50
        )


class _FakeCloudClient:
    def __init__(self, answer: str = "cloud answer"):
        self.answer = answer

    async def generate(self, *args, **kwargs):
        return RouterResponse(
            content=self.answer,
            source="cloud_claude",
            latency_ms=20.0,
            model="claude-3",
            tokens_used=100
        )

class _FakeDegradation:
    def __init__(self):
        pass

    async def generate(self, *args, **kwargs):
        return RouterResponse(
            content="degraded response",
            source="degraded",
            latency_ms=5.0,
            model="degraded-model",
            tokens_used=0
        )


def test_import_smoke_test():
    """Ensure the module can be imported without errors."""
    assert PrimeRouter is not None
    assert PrimeRouterConfig is not None
    assert RoutingDecision is not None
    assert RouterResponse is not None
    assert generation_ok is not None
    assert generation_failure is not None
    assert GenerationUnavailable is not None
    assert require_generation is not None
    assert unanswered_reply is not None
    assert compute_remaining is not None
    assert wire_boot_routing_policy is not None
    assert MirrorModeError is not None


def test_prime_router_config_defaults():
    """Test default configuration values."""
    config = PrimeRouterConfig()
    assert config.prefer_local is True
    assert config.enable_cloud_fallback is True
    assert config.enable_metrics is True
    assert config.local_timeout == 30.0
    assert config.cloud_timeout == 60.0
    assert config.gcp_timeout == 120.0
    assert config.min_local_health == 0.5


def test_prime_router_config_custom():
    """Test custom configuration values."""
    config = PrimeRouterConfig(
        prefer_local=False,
        enable_cloud_fallback=False,
        enable_metrics=False,
        local_timeout=45.0,
        cloud_timeout=90.0,
        gcp_timeout=180.0,
        min_local_health=0.7
    )
    assert config.prefer_local is False
    assert config.enable_cloud_fallback is False
    assert config.enable_metrics is False
    assert config.local_timeout == 45.0
    assert config.cloud_timeout == 90.0
    assert config.gcp_timeout == 180.0
    assert config.min_local_health == 0.7


def test_routing_metrics_avg_latency_ms():
    """Test RoutingMetrics.avg_latency_ms property."""
    metrics = RoutingMetrics()
    assert metrics.avg_latency_ms == 0.0
    
    metrics.total_requests = 2
    metrics.total_latency_ms = 30.0
    assert metrics.avg_latency_ms == 15.0


def test_routing_metrics_local_ratio():
    """Test RoutingMetrics.local_ratio property."""
    metrics = RoutingMetrics()
    assert metrics.local_ratio == 0.0
    
    metrics.total_requests = 3
    metrics.local_requests = 2
    assert metrics.local_ratio == 2/3


def test_generation_ok():
    """Test generation_ok function."""
    # Valid response
    response = RouterResponse("test", "local_prime", 10.0, "test-model")
    assert generation_ok(response) is True
    
    # Degraded response
    response = RouterResponse("test", "degraded", 10.0, "test-model")
    assert generation_ok(response) is False
    
    # None response
    assert generation_ok(None) is False


def test_generation_failure():
    """Test generation_failure function."""
    # Valid response with no error
    response = RouterResponse("test", "local_prime", 10.0, "test-model")
    assert generation_failure(response) == ""
    
    # Response with error metadata
    response = RouterResponse(
        "test", "degraded", 10.0, "test-model", metadata={"error_message": "test error"}
    )
    assert generation_failure(response) == "test error"
    
    # Response with error code metadata
    response = RouterResponse(
        "test", "degraded", 10.0, "test-model", metadata={"error_code": "404"}
    )
    assert generation_failure(response) == "404"
    
    # Response with no error metadata
    response = RouterResponse("test", "degraded", 10.0, "test-model")
    assert generation_failure(response) == "no model answered"


def test_require_generation():
    """Test require_generation function."""
    # Valid response
    response = RouterResponse("test", "local_prime", 10.0, "test-model")
    assert require_generation(response) == "test"
    
    # Degraded response
    response = RouterResponse("test", "degraded", 10.0, "test-model")
    with pytest.raises(GenerationUnavailable) as exc_info:
        require_generation(response)
    assert "no model answered" in str(exc_info.value)


def test_unanswered_reply():
    """Test unanswered_reply function."""
    result = unanswered_reply("test reason")
    assert result == "I couldn't get an answer from my language model just now (test reason)."






class TestPrimeRouter:
    """Test cases for PrimeRouter class."""

    @pytest.mark.asyncio
    async def test_prime_router_init(self):
        """Test PrimeRouter initialization."""
        router = PrimeRouter()
        assert router is not None
        assert router._config is not None
        assert router._metrics is not None
        assert router._initialized is False
        assert router._gcp_promoted is False




    @pytest.mark.asyncio
    async def test_prime_router_mirror_mode_error(self):
        """Test that mutating methods raise MirrorModeError in mirror mode."""
        router = PrimeRouter()
        
        # Enable mirror mode
        router.set_mirror_mode(True)
        
        with pytest.raises(MirrorModeError):
            await router.promote_gcp_endpoint("127.0.0.1", 8080)
        
        with pytest.raises(MirrorModeError):
            await router.demote_gcp_endpoint()

    @pytest.mark.asyncio
    async def test_prime_router_is_endpoint_healthy(self):
        """Test is_endpoint_healthy method."""
        router = PrimeRouter()
        
        # Should be healthy initially (in closed state)
        assert router.is_endpoint_healthy() is True
        
        # Test with a different endpoint name (should still return True as not implemented)
        assert router.is_endpoint_healthy("prime") is True
