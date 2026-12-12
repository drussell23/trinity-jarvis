# [Ouroboros] Modified by Ouroboros (op=op-01a12793-) at 2026-10-10 20:51 UTC
# Reason: `backend/voice_unlock/observability/helicone_integration.py` has no corresponding test module. CREATE `tests/test_helico

from __future__ import annotations
import asyncio
import os
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.voice_unlock.observability.helicone_integration import (
    CostConfig,
    OperationType,
    OperationCost,
    CostReport,
    VoiceCacheManager,
    VoiceAuthCostTracker,
    get_cost_tracker,
    create_cost_tracker,
)


def test_import_smoke_test():
    # This test ensures the module can be imported without errors
    from backend.voice_unlock.observability.helicone_integration import (
        CostConfig,
        OperationType,
        OperationCost,
        CostReport,
        VoiceCacheManager,
        VoiceAuthCostTracker,
        get_cost_tracker,
        create_cost_tracker,
    )
    assert CostConfig is not None
    assert OperationType is not None
    assert OperationCost is not None
    assert CostReport is not None
    assert VoiceCacheManager is not None
    assert VoiceAuthCostTracker is not None
    assert get_cost_tracker is not None
    assert create_cost_tracker is not None


@pytest.mark.asyncio
async def test_cost_config_is_enabled():
    # Test default enabled behavior
    with patch.dict(os.environ, {}, clear=True):
        assert CostConfig.is_enabled() == True

    # Test explicit disabled
    with patch.dict(os.environ, {'HELICONE_COST_TRACKING_ENABLED': 'false'}):
        assert CostConfig.is_enabled() == False

    # Test explicit enabled
    with patch.dict(os.environ, {'HELICONE_COST_TRACKING_ENABLED': 'true'}):
        assert CostConfig.is_enabled() == True


@pytest.mark.asyncio
async def test_cost_config_get_cache_ttl_seconds():
    # Test default value
    with patch.dict(os.environ, {}, clear=True):
        assert CostConfig.get_cache_ttl_seconds() == 1800

    # Test custom value
    with patch.dict(os.environ, {'HELICONE_VOICE_CACHE_TTL': '3600'}):
        assert CostConfig.get_cache_ttl_seconds() == 3600


@pytest.mark.asyncio
async def test_voice_cache_manager_init():
    cache = VoiceCacheManager()
    assert cache.max_size == 10000
    assert cache.ttl_seconds == 1800
    assert cache.similarity_threshold == 0.98


@pytest.mark.asyncio
async def test_voice_cache_manager_get_set():
    cache = VoiceCacheManager(max_size=2, ttl_seconds=3600)
    
    # Test miss
    result = await cache.get("user1", [0.1, 0.2, 0.3])
    assert result is None
    
    # Test set and get
    await cache.set("user1", [0.1, 0.2, 0.3], {"verified": True})
    result = await cache.get("user1", [0.1, 0.2, 0.3])
    assert result == {"verified": True}


@pytest.mark.asyncio
async def test_voice_cache_manager_similarity_threshold():
    cache = VoiceCacheManager(similarity_threshold=0.9)
    
    # Test with embeddings that are too similar (should miss)
    await cache.set("user1", [1.0, 0.0], {"verified": True})
    result = await cache.get("user1", [0.0, 1.0])  # Orthogonal vectors
    assert result is None






@pytest.mark.asyncio
async def test_voice_cache_manager_stats():
    cache = VoiceCacheManager()
    
    # Test initial stats
    stats = cache.get_stats()
    assert stats["hits"] == 0
    assert stats["misses"] == 0
    assert stats["hit_rate"] == 0.0
    assert stats["evictions"] == 0
    assert stats["total_entries"] == 0
    assert stats["unique_users"] == 0


@pytest.mark.asyncio
async def test_voice_auth_cost_tracker_init():
    tracker = VoiceAuthCostTracker()
    assert tracker._enabled == True
    assert tracker._cache is not None


@pytest.mark.asyncio
async def test_voice_auth_cost_tracker_track_operation_disabled():
    with patch.dict(os.environ, {'HELICONE_COST_TRACKING_ENABLED': 'false'}):
        tracker = VoiceAuthCostTracker()
        op = await tracker.track_operation(OperationType.EMBEDDING_EXTRACTION)
        assert op.operation_id == 'disabled'


@pytest.mark.asyncio
async def test_voice_auth_cost_tracker_track_operation():
    tracker = VoiceAuthCostTracker()
    
    # Test tracking an operation
    op = await tracker.track_operation(
        OperationType.EMBEDDING_EXTRACTION,
        session_id="session1",
        user_id="user1",
        duration_ms=100.0,
        was_cached=False,
        metadata={"test": "value"}
    )
    
    assert op.operation_type == OperationType.EMBEDDING_EXTRACTION
    assert op.session_id == "session1"
    assert op.user_id == "user1"
    assert op.duration_ms == 100.0
    assert op.was_cached == False
    assert op.metadata["test"] == "value"


@pytest.mark.asyncio
async def test_voice_auth_cost_tracker_get_daily_report():
    tracker = VoiceAuthCostTracker()
    
    # Test getting daily report (should return empty report)
    report = await tracker.get_daily_report()
    assert isinstance(report, CostReport)
    assert report.total_operations == 0
    assert report.total_cost == 0.0


@pytest.mark.asyncio
async def test_voice_auth_cost_tracker_get_monthly_report():
    tracker = VoiceAuthCostTracker()
    
    # Test getting monthly report (should return empty report)
    report = await tracker.get_monthly_report()
    assert isinstance(report, CostReport)
    assert report.total_operations == 0
    assert report.total_cost == 0.0


@pytest.mark.asyncio
async def test_get_cost_tracker():
    # Test getting cost tracker singleton
    tracker1 = await get_cost_tracker()
    tracker2 = await get_cost_tracker()
    
    assert tracker1 is tracker2  # Should be same instance


@pytest.mark.asyncio
async def test_create_cost_tracker():
    # Test creating new cost tracker
    tracker = create_cost_tracker()
    assert isinstance(tracker, VoiceAuthCostTracker)
