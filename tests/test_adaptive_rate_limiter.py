# [Ouroboros] Modified by Ouroboros (op=op-01a16c4d-) at 2026-10-24 05:08 UTC
# Reason: `backend/core/resilience/adaptive_rate_limiter.py` has no corresponding test module. CREATE `tests/test_adaptive_rate_li

import asyncio
import json
import os
from unittest.mock import AsyncMock, MagicMock, patch

from backend.core.resilience.adaptive_rate_limiter import (
    AdaptiveRateLimiter,
    BackpressureSignal,
    ClientState,
    PriorityRequestQueue,
    QueuedRequest,
    RateLimitConfig,
    RateLimitStrategy,
    SlidingWindowCounter,
    TokenBucket,
)


class TestTokenBucket:
    def test_rate_property(self):
        bucket = TokenBucket(initial_rate=100.0)
        assert bucket.rate == 100.0

    def test_capacity_property(self):
        bucket = TokenBucket(initial_rate=100.0, burst_multiplier=2.0)
        assert bucket.capacity == 200.0

    def test_tokens_property(self):
        bucket = TokenBucket(initial_rate=100.0, burst_multiplier=2.0)
        assert bucket.tokens == 200.0

    async def test_refill(self):
        bucket = TokenBucket(initial_rate=10.0, burst_multiplier=1.0)
        await bucket.refill()
        assert bucket.tokens >= 0

    async def test_try_acquire_success(self):
        bucket = TokenBucket(initial_rate=100.0, burst_multiplier=2.0)
        result = await bucket.try_acquire(10)
        assert result is True

    async def test_try_acquire_failure(self):
        bucket = TokenBucket(initial_rate=10.0, burst_multiplier=1.0)
        result = await bucket.try_acquire(200)
        assert result is False

    async def test_acquire_success(self):
        bucket = TokenBucket(initial_rate=100.0, burst_multiplier=2.0)
        result = await bucket.acquire(10)
        assert result is True

    async def test_increase_rate(self):
        bucket = TokenBucket(initial_rate=100.0)
        new_rate = bucket.increase_rate(10.0)
        assert new_rate == 110.0

    async def test_decrease_rate(self):
        bucket = TokenBucket(initial_rate=100.0)
        new_rate = bucket.decrease_rate(0.5)
        assert new_rate == 50.0

    async def test_set_rate(self):
        bucket = TokenBucket(initial_rate=100.0, min_rate=10.0, max_rate=200.0)
        new_rate = bucket.set_rate(300.0)
        assert new_rate == 200.0


class TestSlidingWindowCounter:
    def test_increment(self):
        counter = SlidingWindowCounter(window_size=60, num_buckets=60)
        counter.increment(5)
        assert counter.get_count() == 5

    def test_get_count(self):
        counter = SlidingWindowCounter(window_size=60, num_buckets=60)
        counter.increment(10)
        assert counter.get_count() == 10

    def test_get_rate(self):
        counter = SlidingWindowCounter(window_size=60, num_buckets=60)
        counter.increment(30)
        rate = counter.get_rate()
        assert rate == 0.5

    def test_clear(self):
        counter = SlidingWindowCounter(window_size=60, num_buckets=60)
        counter.increment(10)
        counter.clear()
        assert counter.get_count() == 0


class TestPriorityRequestQueue:
    def test_size(self):
        queue = PriorityRequestQueue(max_size=10)
        assert queue.size == 0

    def test_is_full(self):
        queue = PriorityRequestQueue(max_size=1)
        request = asyncio.run(queue.enqueue("test-client", 5))
        assert queue.is_full is True

    async def test_enqueue_success(self):
        queue = PriorityRequestQueue(max_size=10)
        request = await queue.enqueue("test-client", 5)
        assert request is not None
        assert request.client_id == "test-client"
        assert request.priority == 5

    async def test_enqueue_failure_when_full(self):
        queue = PriorityRequestQueue(max_size=1)
        await queue.enqueue("test-client", 5)
        result = await queue.enqueue("another-client", 5)
        assert result is None

    async def test_dequeue_success(self):
        queue = PriorityRequestQueue(max_size=10)
        request1 = await queue.enqueue("client-1", 5)
        request2 = await queue.enqueue("client-2", 3)
        dequeued = await queue.dequeue()
        assert dequeued is not None
        assert dequeued.client_id == "client-2"

    async def test_dequeue_failure_when_empty(self):
        queue = PriorityRequestQueue(max_size=10)
        result = await queue.dequeue()
        assert result is None

    async def test_remove_success(self):
        queue = PriorityRequestQueue(max_size=10)
        request = await queue.enqueue("test-client", 5)
        result = await queue.remove(request)
        assert result is True




class TestAdaptiveRateLimiter:
    def test_import_smoke(self):
        """Ensure all imports work correctly."""
        assert AdaptiveRateLimiter is not None
        assert BackpressureSignal is not None
        assert ClientState is not None
        assert PriorityRequestQueue is not None
        assert QueuedRequest is not None
        assert RateLimitConfig is not None
        assert RateLimitStrategy is not None
        assert SlidingWindowCounter is not None
        assert TokenBucket is not None


