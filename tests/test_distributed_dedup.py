# [Ouroboros] Modified by Ouroboros (op=op-01a16c51-) at 2026-10-24 05:12 UTC
# Reason: `backend/core/resilience/distributed_dedup.py` has no corresponding test module. CREATE `tests/test_distributed_dedup.py

# Copyright (c) 2024, Trinity System
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""
Test suite for DistributedDedup functionality.
"""
import asyncio
import json
import time
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.resilience.distributed_dedup import (
    BloomFilter,
    DistributedDedup,
    IdempotencyKey,
    LRUCache,
    get_distributed_dedup,
)

class TestBloomFilter:
    def test_init(self):
        bf = BloomFilter(size=100, hash_count=5)
        assert bf._size == 100
        assert bf._hash_count == 5

    def test_add_and_might_contain(self):
        bf = BloomFilter()
        bf.add("test")
        assert bf.might_contain("test") is True
        assert bf.might_contain("nonexistent") is False

    def test_clear(self):
        bf = BloomFilter()
        bf.add("test")
        bf.clear()
        assert bf.might_contain("test") is False

    def test_false_positive_rate(self):
        bf = BloomFilter()
        # Empty filter should have 0 FPR
        assert bf.false_positive_rate == 0.0

        bf.add("test")
        # Should be > 0 after adding an item
        assert bf.false_positive_rate > 0.0


class TestLRUCache:
    def test_add_and_contains(self):
        cache = LRUCache(max_size=2)
        cache.add("key1", 1.0)
        assert cache.contains("key1") is True
        
    def test_remove(self):
        cache = LRUCache()
        cache.add("key1", 1.0)
        result = cache.remove("key1")
        assert result is True
        assert cache.contains("key1") is False

    def test_cleanup_expired(self):
        cache = LRUCache()
        cache.add("key1", -1.0)  # Expired
        expired_count = cache.cleanup_expired()
        assert expired_count == 1


class TestIdempotencyKey:
    def test_generate_key(self):
        key_gen = IdempotencyKey(namespace="test_ns", version=2)
        params = {"name": "vm1", "type": "t2.micro"}
        result = key_gen.generate("create_vm", params)
        assert isinstance(result, str)
        assert result.startswith("test_ns:create_vm:")

    def test_generate_key_with_timestamp(self):
        key_gen = IdempotencyKey()
        params = {"name": "vm1"}
        result = key_gen.generate("create_vm", params, include_timestamp=True)
        assert isinstance(result, str)
        # Should contain timestamp

    def test_normalize_params(self):
        key_gen = IdempotencyKey()
        original = {"z": 2, "a": [3, 1], "b": {"nested": "value"}}
        normalized = key_gen._normalize_params(original)
        assert isinstance(normalized, dict)


class TestDistributedDedup:

    @pytest.mark.asyncio
    async def test_is_duplicate_with_redis_miss(self):
        dedup = DistributedDedup(redis_client=AsyncMock())
        dedup._redis.exists = AsyncMock(return_value=False)
        result = await dedup.is_duplicate("event1")
        assert result is False


    @pytest.mark.asyncio
    async def test_mark_processed_new_entry(self):
        dedup = DistributedDedup(redis_client=AsyncMock())
        dedup._redis.set = AsyncMock(return_value=True)
        
        result = await dedup.mark_processed("event1")
        assert result is True

    @pytest.mark.asyncio
    async def test_mark_processed_existing_entry(self):
        dedup = DistributedDedup(redis_client=AsyncMock())
        dedup._redis.set = AsyncMock(return_value=False)
        
        result = await dedup.mark_processed("event1")
        assert result is False

    @pytest.mark.asyncio
    async def test_mark_processed_redis_failure(self):
        # Mock Redis failure
        dedup = DistributedDedup(redis_client=AsyncMock())
        dedup._redis.set.side_effect = Exception("Redis error")
        
        result = await dedup.mark_processed("event1")
        assert result is True  # Should succeed in local cache fallback

    @pytest.mark.asyncio
    async def test_mark_processed_batch(self):
        dedup = DistributedDedup(redis_client=AsyncMock())
        dedup._redis.pipeline = MagicMock()
        pipe = dedup._redis.pipeline.return_value
        pipe.execute = AsyncMock(return_value=[True, False])  # One new, one existing
        
        result = await dedup.mark_processed_batch(["event1", "event2"])
        assert result == 1  # Only one was actually new

    @pytest.mark.asyncio
    async def test_remove_with_redis(self):
        dedup = DistributedDedup(redis_client=AsyncMock())
        dedup._redis.delete = AsyncMock(return_value=1)
        
        result = await dedup.remove("event1")
        assert result is True

    @pytest.mark.asyncio
    async def test_remove_redis_failure(self):
        dedup = DistributedDedup(redis_client=AsyncMock())
        dedup._redis.delete.side_effect = Exception("Redis error")
        
        # Should succeed (local fallback)
        result = await dedup.remove("event1")
        assert result is True

    @pytest.mark.asyncio
    async def test_check_and_mark_first_time(self):
        dedup = DistributedDedup(redis_client=AsyncMock())
        
        # First call should be new
        with patch.object(dedup, 'is_duplicate', return_value=False):
            result = await dedup.check_and_mark("event1")
            assert result is True


    @pytest.mark.asyncio
    async def test_get_metrics(self):
        dedup = DistributedDedup()
        metrics = dedup.get_metrics()
        assert isinstance(metrics, dict)
        assert "checks" in metrics


@pytest.mark.asyncio
async def test_get_distributed_dedup_functionality():
    # Smoke test for get_distributed_dedup function
    instance1 = await get_distributed_dedup()
    instance2 = await get_distributed_dedup()
    assert instance1 is instance2  # Should be singleton

