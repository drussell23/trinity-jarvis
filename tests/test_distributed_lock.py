# [Ouroboros] Modified by Ouroboros (op=op-01a16c60-) at 2026-10-24 05:29 UTC
# Reason: `backend/core/resilience/distributed_lock.py` has no corresponding test module. CREATE `tests/test_distributed_lock.py` 

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.resilience.distributed_lock import (
    LockAcquisitionError,
    LockNotHeldError,
    DistributedLockConfig,
    LockMetrics,
    DistributedLock,
)

class TestDistributedLock:
    def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        assert LockAcquisitionError is not None
        assert LockNotHeldError is not None
        assert DistributedLockConfig is not None
        assert LockMetrics is not None
        assert DistributedLock is not None

    def test_distributed_lock_config_defaults(self):
        """Test DistributedLockConfig default values."""
        config = DistributedLockConfig()
        assert config.default_timeout == 30.0
        assert config.lock_ttl == 60.0
        assert config.renewal_interval == 20.0
        assert config.retry_interval == 0.1
        assert config.auto_renew is True
        assert config.allow_reentry is True
        assert config.fallback_to_local is True
        assert isinstance(config.holder_id, str)

    def test_lock_metrics_record_acquisition(self):
        """Test LockMetrics.record_acquisition method."""
        metrics = LockMetrics()
        metrics.record_acquisition(100.0)
        assert metrics.acquisitions == 1
        assert metrics.avg_wait_time_ms == 100.0

        metrics.record_acquisition(200.0)
        assert metrics.acquisitions == 2
        assert metrics.avg_wait_time_ms == 150.0

    def test_lock_metrics_record_hold_time(self):
        """Test LockMetrics.record_hold_time method."""
        metrics = LockMetrics()
        metrics.record_hold_time(100.0)
        assert metrics.max_hold_time_ms == 100.0

        metrics.record_hold_time(200.0)
        assert metrics.max_hold_time_ms == 200.0

    async def test_distributed_lock_init(self):
        """Test DistributedLock initialization."""
        redis_client = AsyncMock()
        config = DistributedLockConfig(default_timeout=10.0)
        lock = DistributedLock("test_lock", redis_client, config)

        assert lock.name == "test_lock"
        assert lock._redis is redis_client
        assert lock.config is config
        assert lock._lock_key == "jarvis:lock:test_lock"
        assert lock._current_token is None
        assert lock._acquired_at == 0.0
        assert lock._renewal_task is None
        assert isinstance(lock._local_lock, asyncio.Lock)
        assert lock._using_local_lock is False
        assert isinstance(lock.metrics, LockMetrics)
        assert lock._acquire_sha is None
        assert lock._release_sha is None
        assert lock._renew_sha is None

    async def test_distributed_lock_acquire_release(self):
        """Test DistributedLock acquire and release functionality."""
        redis_client = AsyncMock()
        redis_client.script_load = AsyncMock(return_value="sha123")
        redis_client.evalsha = AsyncMock(return_value=(1, "token123"))
        redis_client.eval = AsyncMock(return_value=(1, "token123"))

        lock = DistributedLock("test_lock", redis_client)
        await lock._load_scripts()

        # Acquire lock
        token = await lock.acquire_lock()
        assert token == "token123"
        assert lock._current_token == "token123"
        assert lock._acquired_at != 0.0
        assert lock._using_local_lock is False

        # Release lock
        await lock.release_lock(token)
        assert lock._current_token is None
        assert lock._acquired_at == 0.0

    async def test_distributed_lock_acquire_timeout(self):
        """Test DistributedLock acquire timeout behavior."""
        redis_client = AsyncMock()
        redis_client.script_load = AsyncMock(return_value="sha123")
        redis_client.evalsha = AsyncMock(return_value=(0, "holder123"))

        lock = DistributedLock("test_lock", redis_client)
        await lock._load_scripts()

        # Should raise LockAcquisitionError after timeout
        with patch("asyncio.sleep"):
            try:
                await lock.acquire_lock(timeout=0.01)
                assert False, "Should have raised LockAcquisitionError"
            except LockAcquisitionError:
                pass  # Expected

    async def test_distributed_lock_context_manager(self):
        """Test DistributedLock context manager."""
        redis_client = AsyncMock()
        redis_client.script_load = AsyncMock(return_value="sha123")
        redis_client.evalsha = AsyncMock(return_value=(1, "token123"))
        redis_client.eval = AsyncMock(return_value=(1, "token123"))

        lock = DistributedLock("test_lock", redis_client)
        await lock._load_scripts()

        # Test context manager
        async with lock.acquire() as token:
            assert token == "token123"
            assert lock._current_token == "token123"

        assert lock._current_token is None




    async def test_distributed_lock_get_holder_info(self):
        """Test DistributedLock.get_holder_info method."""
        redis_client = AsyncMock()
        redis_client.script_load = AsyncMock(return_value="sha123")
        redis_client.hgetall = AsyncMock(return_value={b"holder": b"holder123", b"token": b"token123"})

        lock = DistributedLock("test_lock", redis_client)
        await lock._load_scripts()

        # Should return holder info
        holder_info = await lock.get_holder_info()
        assert holder_info is not None
        assert holder_info["holder"] == "holder123"
        assert holder_info["token"] == "token123"

        # Should handle exception gracefully
        redis_client.hgetall = AsyncMock(side_effect=Exception("Redis error"))
        holder_info = await lock.get_holder_info()
        assert holder_info is None

    def test_distributed_lock_get_metrics(self):
        """Test DistributedLock.get_metrics method."""
        redis_client = AsyncMock()
        lock = DistributedLock("test_lock", redis_client)

        # Should return metrics dict
        metrics = lock.get_metrics()
        assert isinstance(metrics, dict)
        assert "acquisitions" in metrics
        assert "acquisition_failures" in metrics
        assert "releases" in metrics
        assert "renewals" in metrics
        assert "renewal_failures" in metrics
        assert "fallback_to_local" in metrics
        assert "contention_events" in metrics
        assert "avg_wait_time_ms" in metrics
        assert "max_hold_time_ms" in metrics