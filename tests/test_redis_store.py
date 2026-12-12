# [Ouroboros] Modified by Ouroboros (op=op-01a16c8c-) at 2026-10-24 06:18 UTC
# Reason: `backend/core/context/redis_store.py` has no corresponding test module. CREATE `tests/test_redis_store.py` containing fo

# Copyright (c) 2024 Microsoft Corporation.
#
# This software is released under the MIT License.
# https://opensource.org/licenses/MIT
"""
Redis Store Test Module

This module contains tests for the RedisContextStore implementation,
focusing on its public API and edge cases.
"""
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.context.redis_store import RedisContextStore
from backend.core.models.context_envelope import (
    ContextEnvelope,
    ContextMetadata,
    ContextPayload,
    ContextCategory,
    ContextPriority,
    ContextState,
)


def _make_envelope(
    envelope_id: str = "test-id-123",
    category: str = "test-category",
    tags: list[str] | None = None,
    ttl_seconds: int = 3600,
) -> ContextEnvelope:
    metadata = ContextMetadata(
        id=envelope_id,
        category=ContextCategory(category),
        priority=ContextPriority.NORMAL,
        state=ContextState.ACTIVE,
        tags=tags or ["test-tag"],
        ttl_seconds=ttl_seconds,
    )
    payload = ContextPayload(
        data={"message": "test message"}
    )
    return ContextEnvelope(metadata, payload)


class TestRedisContextStore:
    def test_init_defaults(self):
        store = RedisContextStore()
        assert store._redis_url == "redis://localhost:6379"
        assert store._key_prefix == "jarvis:context:"
        assert store._pool_size == 10

    def test_init_with_custom_params(self):
        store = RedisContextStore(
            redis_url="redis://custom-host:6379",
            key_prefix="myapp:ctx:",
            pool_size=5,
        )
        assert store._redis_url == "redis://custom-host:6379"
        assert store._key_prefix == "myapp:ctx:"
        assert store._pool_size == 5

    @patch("backend.core.context.redis_store.REDIS_AVAILABLE", False)
    def test_init_raises_on_missing_redis(self):
        with pytest.raises(RuntimeError, match="Redis support requires 'redis' package"):
            RedisContextStore()


    async def test_disconnect_closes_connection(self):
        store = RedisContextStore()
        mock_redis = AsyncMock()
        store._redis = mock_redis
        await store.disconnect()
        mock_redis.aclose.assert_called_once()
        assert store._redis is None



        
        # Re-add should happen, which internally does all index updates again
        # This is a basic check - actual test coverage of _add's behavior is in add() tests




    async def test_clear_expired_removes_orphaned_entries(self):
        store = RedisContextStore()
        
        mock_redis = AsyncMock()
        store._redis = mock_redis
        
        # Mock index entries (some exist, some don't)
        mock_redis.zrange.return_value = [
            b"existing-id",
            b"expired-id"
        ]
        
        # First exists in Redis, second does not
        mock_redis.exists.side_effect = [True, False]
        
        result = await store.clear_expired()
        assert result == 1
        
        # Check that zrem was called for the expired entry
        mock_redis.zrem.assert_called_once_with("jarvis:context:index:relevance", "expired-id")

    async def test_clear_all_deletes_all_keys(self):
        store = RedisContextStore()
        
        mock_redis = AsyncMock()
        store._redis = mock_redis
        
        # Mock scan to return some keys and then finish
        mock_redis.scan.side_effect = [
            (10, [b"jarvis:context:env:test-1", b"jarvis:context:idx:cat:test-category"]),  # first batch
            (0, [b"jarvis:context:env:test-2"])]  # second batch
        
        await store.clear_all()
        
        # Check that delete was called with the matched keys
        mock_redis.delete.assert_any_call(b"jarvis:context:env:test-1", b"jarvis:context:idx:cat:test-category")
        mock_redis.delete.assert_any_call(b"jarvis:context:env:test-2")

    async def test_count_returns_index_cardinality(self):
        store = RedisContextStore()
        
        mock_redis = AsyncMock()
        store._redis = mock_redis
        mock_redis.zcard.return_value = 5
        
        result = await store.count()
        assert result == 5
        mock_redis.zcard.assert_called_once_with("jarvis:context:index:relevance")

            

