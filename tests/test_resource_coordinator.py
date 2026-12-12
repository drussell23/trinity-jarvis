# [Ouroboros] Modified by Ouroboros (op=op-01a16bc3-) at 2026-10-24 02:40 UTC
# Reason: `backend/core/coding_council/framework/resource_coordinator.py` has no corresponding test module. CREATE `tests/test_res

import asyncio
import logging
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.coding_council.framework.resource_coordinator import (
    ResourceState,
    Resource,
    ResourceAllocation,
    ResourcePoolConfig,
    ResourcePool,
    ResourceCoordinator,
    get_resource_coordinator,
)


class TestResourceCoordinator:
    def test_import_smoke(self):
        """Test that the module can be imported without errors."""
        assert ResourceState is not None
        assert Resource is not None
        assert ResourceAllocation is not None
        assert ResourcePoolConfig is not None
        assert ResourcePool is not None
        assert ResourceCoordinator is not None
        assert get_resource_coordinator is not None

    def test_resource_state_enum(self):
        """Test ResourceState enum values."""
        expected_values = [
            ResourceState.AVAILABLE,
            ResourceState.IN_USE,
            ResourceState.UNHEALTHY,
            ResourceState.DRAINING,
        ]
        assert len(list(ResourceState)) == 4

    def test_resource_mark_used(self):
        """Test Resource.mark_used method."""
        resource = Resource(resource_id="test", resource="test_resource")
        resource.mark_used()
        assert resource.state == ResourceState.IN_USE
        assert resource.use_count == 1
        assert resource.last_used_at is not None

    def test_resource_mark_returned(self):
        """Test Resource.mark_returned method."""
        resource = Resource(resource_id="test", resource="test_resource")
        resource.state = ResourceState.IN_USE
        resource.mark_returned()
        assert resource.state == ResourceState.AVAILABLE

    def test_resource_pool_config_defaults(self):
        """Test ResourcePoolConfig default values."""
        config = ResourcePoolConfig()
        assert config.min_size == 1
        assert config.max_size == 10
        assert config.target_size == 5
        assert config.max_idle_time == 300.0
        assert config.health_check_interval == 60.0
        assert config.acquisition_timeout == 30.0

    def test_resource_pool_init(self):
        """Test ResourcePool initialization."""
        async def factory():
            return "resource"

        pool = ResourcePool("test_pool", factory)
        assert pool.name == "test_pool"
        assert pool.factory == factory
        assert pool.config is not None
        assert pool._resources == {}
        assert pool._allocations == {}
        assert pool._waiting is not None
        assert pool._lock is not None
        assert pool._health_task is None
        assert pool._running is False

    async def test_resource_pool_start_stop(self):
        """Test ResourcePool start and stop methods."""
        async def factory():
            return "resource"

        pool = ResourcePool("test_pool", factory)
        await pool.start()
        assert pool._running is True
        assert len(pool._resources) == 1  # min_size

        await pool.stop()
        assert pool._running is False
        assert len(pool._resources) == 0

    async def test_resource_pool_acquire_release(self):
        """Test ResourcePool acquire and release functionality."""
        async def factory():
            return "resource"

        pool = ResourcePool("test_pool", factory)
        await pool.start()

        # Acquire resource
        async with pool.acquire("consumer1") as resource:
            assert resource == "resource"
            assert len(pool._allocations) == 1

        # Resource should be released
        assert len(pool._allocations) == 0
        await pool.stop()


    async def test_resource_pool_health_check(self):
        """Test ResourcePool health check functionality."""
        async def factory():
            return "resource"

        async def health_check(resource):
            return resource == "resource"

        pool = ResourcePool("test_pool", factory, health_check=health_check)
        await pool.start()

        # Mock sleep to avoid waiting in health check loop
        with patch("asyncio.sleep"):
            # Run one health check cycle
            await pool._run_health_checks()

        assert len(pool._resources) == 1
        await pool.stop()

    async def test_resource_pool_scale_pool(self):
        """Test ResourcePool scaling functionality."""
        async def factory():
            return "resource"

        config = ResourcePoolConfig(min_size=1, max_size=3, target_size=2)
        pool = ResourcePool("test_pool", factory, config=config)
        await pool.start()

        # Add a few resources
        for _ in range(2):
            await pool._create_resource()

        assert len(pool._resources) == 3  # min_size + 2 created

        # Scale down to target size
        await pool._scale_pool()

        # Should still have at least min_size resources
        assert len(pool._resources) >= config.min_size
        await pool.stop()

    def test_resource_coordinator_init(self):
        """Test ResourceCoordinator initialization."""
        coordinator = ResourceCoordinator(100)
        assert coordinator.max_total_resources == 100
        assert coordinator._pools == {}
        assert coordinator._global_allocations == {}
        assert coordinator._lock is not None

    async def test_resource_coordinator_register_unregister_pool(self):
        """Test ResourceCoordinator register/unregister pool."""
        async def factory():
            return "resource"

        coordinator = ResourceCoordinator()
        pool = ResourcePool("test_pool", factory)

        await coordinator.register_pool("test_pool", pool)
        assert "test_pool" in coordinator._pools
        assert coordinator._pools["test_pool"] == pool

        await coordinator.unregister_pool("test_pool")
        assert "test_pool" not in coordinator._pools

    async def test_resource_coordinator_acquire(self):
        """Test ResourceCoordinator acquire method."""
        async def factory():
            return "resource"

        coordinator = ResourceCoordinator()
        pool = ResourcePool("test_pool", factory)
        await coordinator.register_pool("test_pool", pool)

        # Test successful acquisition
        async with coordinator.acquire("test_pool", "consumer1") as resource:
            assert resource == "resource"

        # Test non-existent pool
        try:
            async with coordinator.acquire("non_existent", "consumer1") as resource:
                assert False, "Should have raised KeyError"
        except KeyError:
            pass  # Expected

        await coordinator.unregister_pool("test_pool")

    def test_get_resource_coordinator_singleton(self):
        """Test that get_resource_coordinator returns the same instance."""
        coordinator1 = get_resource_coordinator()
        coordinator2 = get_resource_coordinator()
        assert coordinator1 is coordinator2
