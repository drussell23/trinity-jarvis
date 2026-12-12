# [Ouroboros] Modified by Ouroboros (op=op-01a16c49-) at 2026-10-24 05:05 UTC
# Reason: `backend/core/resilience/redis_reconnector.py` has no corresponding test module. CREATE `tests/test_redis_reconnector.py

from __future__ import annotations
import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple
from unittest.mock import MagicMock, patch, AsyncMock

import pytest

from backend.core.resilience.redis_reconnector import (
    RedisNotAvailableError,
    ConnectionState,
    RedisConnectionConfig,
    ConnectionMetrics,
    ResilientRedisClient,
    get_resilient_redis,
)


class TestResilientRedisClient:
    @pytest.mark.asyncio
    async def test_connect_redis_not_available(self):
        # Mock the redis module as not available
        with patch("backend.core.resilience.redis_reconnector.REDIS_AVAILABLE", False):
            config = RedisConnectionConfig()
            client = ResilientRedisClient(config)
            result = await client.connect()
            
            assert result is False
            assert client.state == ConnectionState.FAILED
            assert isinstance(client._last_error, ModuleNotFoundError)

    @pytest.mark.asyncio
    async def test_connect_already_connected(self):
        with patch("backend.core.resilience.redis_reconnector.REDIS_AVAILABLE", True):
            config = RedisConnectionConfig()
            client = ResilientRedisClient(config)
            
            # Mock a connected redis instance
            client._redis = MagicMock()
            client._state = ConnectionState.CONNECTED
            
            result = await client.connect()
            
            assert result is True
            assert client.state == ConnectionState.CONNECTED


    @pytest.mark.asyncio
    async def test_connect_failure_permanent(self):
        with patch("backend.core.resilience.redis_reconnector.REDIS_AVAILABLE", True):
            config = RedisConnectionConfig()
            client = ResilientRedisClient(config)
            
            # Mock connection failure with permanent error
            with patch("backend.core.resilience.redis_reconnector.aioredis.from_url", side_effect=Exception("auth error")):
                result = await client.connect()
                
                assert result is False
                assert client.state == ConnectionState.FAILED
                assert "auth" in str(client._last_error).lower()

    @pytest.mark.asyncio
    async def test_disconnect(self):
        with patch("backend.core.resilience.redis_reconnector.REDIS_AVAILABLE", True):
            config = RedisConnectionConfig()
            client = ResilientRedisClient(config)
            
            # Mock a connected redis instance
            mock_redis = AsyncMock()
            client._redis = mock_redis
            client._state = ConnectionState.CONNECTED
            
            await client.disconnect()
            
            assert client.state == ConnectionState.DISCONNECTED
            assert client._redis is None
            assert client.metrics.disconnects == 1

    @pytest.mark.asyncio
    async def test_is_connected(self):
        with patch("backend.core.resilience.redis_reconnector.REDIS_AVAILABLE", True):
            config = RedisConnectionConfig()
            client = ResilientRedisClient(config)
            
            # Test disconnected state
            assert client.is_connected is False
            
            # Test connected state
            client._state = ConnectionState.CONNECTED
            assert client.is_connected is True

    @pytest.mark.asyncio
    async def test_is_healthy(self):
        with patch("backend.core.resilience.redis_reconnector.REDIS_AVAILABLE", True):
            config = RedisConnectionConfig()
            client = ResilientRedisClient(config)
            
            # Test disconnected state
            assert client.is_healthy is False
            
            # Test connected but no redis instance
            client._state = ConnectionState.CONNECTED
            assert client.is_healthy is False
            
            # Test healthy state
            client._redis = MagicMock()
            assert client.is_healthy is True

    @pytest.mark.asyncio
    async def test_get_metrics(self):
        with patch("backend.core.resilience.redis_reconnector.REDIS_AVAILABLE", True):
            config = RedisConnectionConfig()
            client = ResilientRedisClient(config)
            
            metrics = client.get_metrics()
            assert isinstance(metrics, dict)
            assert "connects" in metrics
            assert "disconnects" in metrics






class TestRedisNotAvailableError:
    def test_init(self):
        error = RedisNotAvailableError("test reason", retry_in=5.0)
        assert error.reason == "test reason"
        assert error.retry_in == 5.0
        assert "test reason" in str(error)


class TestConnectionState:
    def test_enum_values(self):
        assert ConnectionState.DISCONNECTED.value == "disconnected"
        assert ConnectionState.CONNECTING.value == "connecting"
        assert ConnectionState.CONNECTED.value == "connected"
        assert ConnectionState.RECONNECTING.value == "reconnecting"
        assert ConnectionState.FAILED.value == "failed"


class TestRedisConnectionConfig:
    def test_default_values(self):
        config = RedisConnectionConfig()
        assert config.url == "redis://localhost:6379"
        assert config.db == 0
        assert config.password is None
        assert config.ssl is False
        assert config.max_connections == 10
        assert config.socket_timeout == 5.0
        assert config.socket_connect_timeout == 5.0
        assert config.auto_reconnect is True
        assert config.initial_reconnect_delay == 0.5
        assert config.max_reconnect_delay == 30.0
        assert config.reconnect_backoff_factor == 2.0
        assert config.max_reconnect_attempts == 0
        assert config.health_check_interval == 10.0
        assert config.ping_timeout == 2.0
        assert config.fail_fast_when_disconnected is False
        assert config.operation_timeout == 10.0


class TestConnectionMetrics:
    def test_default_values(self):
        metrics = ConnectionMetrics()
        assert metrics.connects == 0
        assert metrics.disconnects == 0
        assert metrics.reconnects == 0
        assert metrics.reconnect_failures == 0
        assert metrics.operations == 0
        assert metrics.operation_failures == 0
        assert metrics.pubsub_reconnects == 0
        assert metrics.last_ping_latency_ms == 0.0
        assert metrics.avg_operation_latency_ms == 0.0
        assert metrics.connected_since is None


class TestGetResilientRedis:
    @pytest.mark.asyncio
    async def test_get_resilient_redis(self):
        # This tests the global client creation function
        with patch("backend.core.resilience.redis_reconnector.REDIS_AVAILABLE", True):
            client1 = await get_resilient_redis()
            client2 = await get_resilient_redis()
            
            # Should return same instance (singleton)
            assert client1 is client2
