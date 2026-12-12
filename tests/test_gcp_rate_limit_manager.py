# [Ouroboros] Modified by Ouroboros (op=op-01a16930-) at 2026-10-23 14:40 UTC
# Reason: `backend/core/gcp_rate_limit_manager.py` has no corresponding test module. CREATE `tests/test_gcp_rate_limit_manager.py`

from __future__ import annotations
import asyncio
import os
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.core.gcp_rate_limit_manager import (
    GCPService,
    OperationType,
    RateLimitConfig,
    TokenBucket,
    SlidingWindowTracker,
    ServiceRateLimiter,
    QuotaManager,
    GCPRateLimitManager,
    RateLimitExceededError,
    QuotaExceededError,
    get_rate_limit_manager,
    get_rate_limit_manager_sync,
    get_intelligent_rate_manager,
)


class TestRateLimitConfig:
    def test_from_env_defaults(self) -> None:
        # Test that default values are used when env vars not set
        with patch.dict(os.environ, {}, clear=True):
            config = RateLimitConfig.from_env(GCPService.COMPUTE_ENGINE)
            assert config.read_limit == 20
            assert config.write_limit == 5
            assert config.list_limit == 20
            assert config.delete_limit == 5
            assert config.window_seconds == 1.0

    def test_from_env_custom_values(self) -> None:
        # Test that custom values from env vars are used
        with patch.dict(os.environ, {
            "GCP_COMPUTE_READ_LIMIT": "30",
            "GCP_COMPUTE_WRITE_LIMIT": "10",
            "GCP_COMPUTE_LIST_LIMIT": "30",
            "GCP_COMPUTE_DELETE_LIMIT": "10",
            "GCP_COMPUTE_WINDOW_SECONDS": "2.0",
            "GCP_COMPUTE_BURST_MULTIPLIER": "2.0",
            "GCP_COMPUTE_COOLDOWN_SECONDS": "120.0",
        }):
            config = RateLimitConfig.from_env(GCPService.COMPUTE_ENGINE)
            assert config.read_limit == 30
            assert config.write_limit == 10
            assert config.list_limit == 30
            assert config.delete_limit == 10
            assert config.window_seconds == 2.0
            assert config.burst_multiplier == 2.0
            assert config.cooldown_seconds == 120.0


class TestTokenBucket:
    @pytest.mark.asyncio
    async def test_acquire_success(self) -> None:
        bucket = TokenBucket(capacity=10, refill_rate=5)
        result = await bucket.acquire(tokens=1)
        assert result is True
        assert bucket.available_tokens == 9

    @pytest.mark.asyncio
    async def test_acquire_timeout(self) -> None:
        bucket = TokenBucket(capacity=1, refill_rate=10)
        # Should timeout because we don't have enough tokens and refill is too slow
        result = await bucket.acquire(tokens=5, timeout=0.1)
        assert result is False

    @pytest.mark.asyncio
    async def test_try_acquire_success(self) -> None:
        bucket = TokenBucket(capacity=10, refill_rate=10)
        result = await bucket.try_acquire(tokens=1)
        assert result is True
        assert bucket.available_tokens == 9

    @pytest.mark.asyncio
    async def test_try_acquire_failure(self) -> None:
        bucket = TokenBucket(capacity=1, refill_rate=10)
        # Should fail because we don't have enough tokens
        result = await bucket.try_acquire(tokens=5)
        assert result is False
        assert bucket.available_tokens == 1

    def test_utilization(self) -> None:
        bucket = TokenBucket(capacity=10, refill_rate=10)
        utilization = bucket.utilization
        assert utilization == 0.0  # No tokens consumed yet


class TestSlidingWindowTracker:
    @pytest.mark.asyncio
    async def test_record_request_success(self) -> None:
        tracker = SlidingWindowTracker(window_seconds=1.0, max_requests=2)
        result = await tracker.record_request()
        assert result is True

    @pytest.mark.asyncio
    async def test_record_request_exceeded(self) -> None:
        tracker = SlidingWindowTracker(window_seconds=1.0, max_requests=1)
        await tracker.record_request()  # First request succeeds
        result = await tracker.record_request()  # Second request should fail
        assert result is False

    @pytest.mark.asyncio
    async def test_can_make_request_success(self) -> None:
        tracker = SlidingWindowTracker(window_seconds=1.0, max_requests=2)
        can_make, wait_time = await tracker.can_make_request()
        assert can_make is True
        assert wait_time == 0.0

    @pytest.mark.asyncio
    async def test_can_make_request_exceeded(self) -> None:
        tracker = SlidingWindowTracker(window_seconds=1.0, max_requests=1)
        await tracker.record_request()  # First request
        can_make, wait_time = await tracker.can_make_request()
        assert can_make is False
        assert wait_time > 0.0

    def test_current_rate(self) -> None:
        tracker = SlidingWindowTracker(window_seconds=1.0, max_requests=2)
        assert tracker.current_rate == 0

    def test_utilization(self) -> None:
        tracker = SlidingWindowTracker(window_seconds=1.0, max_requests=2)
        utilization = tracker.utilization
        assert utilization == 0.0  # No requests yet


class TestServiceRateLimiter:
    def test_init_with_config(self) -> None:
        config = RateLimitConfig(
            service=GCPService.COMPUTE_ENGINE,
            read_limit=10,
            write_limit=5,
            list_limit=10,
            delete_limit=5,
            window_seconds=1.0
        )
        limiter = ServiceRateLimiter(config)
        assert limiter.config == config

    @pytest.mark.asyncio
    async def test_can_make_request_success(self) -> None:
        config = RateLimitConfig(
            service=GCPService.COMPUTE_ENGINE,
            read_limit=10,
            write_limit=5,
            list_limit=10,
            delete_limit=5,
            window_seconds=1.0
        )
        limiter = ServiceRateLimiter(config)
        can_make, wait_time, reason = await limiter.can_make_request(OperationType.READ)
        assert can_make is True
        assert wait_time == 0.0
        assert reason == "OK"

    @pytest.mark.asyncio
    async def test_can_make_request_exceeded(self) -> None:
        config = RateLimitConfig(
            service=GCPService.COMPUTE_ENGINE,
            read_limit=1,
            write_limit=1,
            list_limit=1,
            delete_limit=1,
            window_seconds=0.1  # Very short window
        )
        limiter = ServiceRateLimiter(config)
        await limiter.can_make_request(OperationType.READ)  # First request succeeds
        can_make, wait_time, reason = await limiter.can_make_request(OperationType.READ)
        assert can_make is False

    @pytest.mark.asyncio
    async def test_acquire_success(self) -> None:
        config = RateLimitConfig(
            service=GCPService.COMPUTE_ENGINE,
            read_limit=10,
            write_limit=5,
            list_limit=10,
            delete_limit=5,
            window_seconds=1.0
        )
        limiter = ServiceRateLimiter(config)
        acquired, reason = await limiter.acquire(OperationType.READ)
        assert acquired is True
        assert reason == "OK"

    @pytest.mark.asyncio
    async def test_acquire_timeout(self) -> None:
        config = RateLimitConfig(
            service=GCPService.COMPUTE_ENGINE,
            read_limit=1,
            write_limit=1,
            list_limit=1,
            delete_limit=1,
            window_seconds=0.1  # Very short window
        )
        limiter = ServiceRateLimiter(config)
        await limiter.acquire(OperationType.READ)  # First request succeeds
        acquired, reason = await limiter.acquire(OperationType.READ, timeout=0.1)
        assert acquired is False

    def test_enter_cooldown(self) -> None:
        config = RateLimitConfig(
            service=GCPService.COMPUTE_ENGINE,
            read_limit=10,
            write_limit=5,
            list_limit=10,
            delete_limit=5,
            window_seconds=1.0
        )
        limiter = ServiceRateLimiter(config)
        assert limiter.cooldown_until == 0.0
        limiter.enter_cooldown("test reason")
        assert limiter.cooldown_until > 0.0



class TestQuotaManager:
    @pytest.mark.asyncio
    async def test_initialize_already_initialized(self) -> None:
        manager = QuotaManager()
        # Initialize once
        await manager.initialize()
        # Initialize again - should not re-initialize
        await manager.initialize()
        assert True  # Should not raise exception

    @pytest.mark.asyncio
    async def test_get_quota_not_initialized(self) -> None:
        manager = QuotaManager()
        result = await manager.get_quota("test_metric")
        assert result is None


class TestGCPRateLimitManager:

    def test_get_rate_limit_manager_sync(self) -> None:
        # Should return a valid instance
        manager = get_rate_limit_manager_sync()
        assert isinstance(manager, GCPRateLimitManager)

    def test_get_intelligent_rate_manager(self) -> None:
        # Should return a valid instance
        manager = get_intelligent_rate_manager()
        assert manager is not None


class TestErrorClasses:
    def test_rate_limit_exceeded_error(self) -> None:
        error = RateLimitExceededError("test message")
        assert str(error) == "test message"

    def test_quota_exceeded_error(self) -> None:
        error = QuotaExceededError("test message")
        assert str(error) == "test message"
