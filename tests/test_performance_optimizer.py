# [Ouroboros] Modified by Ouroboros (op=op-01a162b4-) at 2026-10-22 08:24 UTC
# Reason: `backend/core/performance_optimizer.py` has no corresponding test module. CREATE `tests/test_performance_optimizer.py` c

from __future__ import annotations
import asyncio
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
import pytest
from unittest.mock import AsyncMock, MagicMock, patch, call

# Test the module imports correctly
from backend.core.performance_optimizer import (
    PerformanceConfig,
    get_config,
    CacheTier,
    CacheEntry,
    AdaptiveCache,
    get_cache,
    cached,
    PoolStats,
    AdaptiveConnectionPool,
    ConnectionPoolManager,
    get_pool_manager,
    pooled_connection,
    ProfileSample,
    PerformanceProfiler,
    get_profiler,
    profile_async,
    PerformanceOptimizer,
    get_optimizer,
    performance_middleware,
    print_performance_report,
)

class TestPerformanceOptimizer:

    @pytest.mark.asyncio
    async def test_get_config_singleton(self):
        """Test that get_config returns the same instance."""
        config1 = get_config()
        config2 = get_config()
        
        assert config1 is config2

    @pytest.mark.asyncio
    async def test_cache_get_set_delete(self):
        """Test basic cache operations."""
        cache = get_cache()
        
        # Test set
        await cache.set("test_key", "test_value", ttl=10)
        
        # Test get
        value = await cache.get("test_key")
        assert value == "test_value"
        
        # Test delete
        deleted = await cache.delete("test_key")
        assert deleted is True
        
        # Test get after delete
        value = await cache.get("test_key")
        assert value is None








    @pytest.mark.asyncio
    async def test_get_pool_manager_singleton(self):
        """Test that get_pool_manager returns the same instance."""
        manager1 = get_pool_manager()
        manager2 = get_pool_manager()
        
        assert manager1 is manager2
