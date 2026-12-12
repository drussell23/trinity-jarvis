# [Ouroboros] Modified by Ouroboros (op=op-01a1691d-) at 2026-10-23 14:17 UTC
# Reason: `backend/core/unified_context_bridge.py` has no corresponding test module. CREATE `tests/test_unified_context_bridge.py`

import pytest
from unittest.mock import AsyncMock, MagicMock, patch
from backend.core.unified_context_bridge import (
    ContextStoreBackend,
    ContextBridgeConfig,
    ContextStoreProtocol,
    ContextStoreFactory,
    UnifiedContextBridge,
)

class TestContextStoreFactory:
    @pytest.mark.asyncio
    async def test_create_memory_store(self):
        config = ContextBridgeConfig(backend=ContextStoreBackend.MEMORY)
        store = await ContextStoreFactory.create(config)
        assert hasattr(store, 'add')
        assert hasattr(store, 'get')
        assert hasattr(store, 'clear_expired')

    @pytest.mark.asyncio
    async def test_create_redis_store_fallback(self):
        # Redis not available, should fallback to memory
        config = ContextBridgeConfig(backend=ContextStoreBackend.REDIS)
        with patch('backend.core.context.redis_store.RedisContextStore', side_effect=ImportError()):
            store = await ContextStoreFactory.create(config)
        assert hasattr(store, 'add')


class TestUnifiedContextBridge:
    @pytest.mark.asyncio
    async def test_init_with_config(self):
        config = ContextBridgeConfig(
            backend=ContextStoreBackend.MEMORY,
            max_contexts=50,
            default_ttl=60,
        )
        bridge = UnifiedContextBridge(config=config)
        assert bridge.config == config

    @pytest.mark.asyncio
    async def test_init_without_config(self):
        bridge = UnifiedContextBridge()
        assert isinstance(bridge.config, ContextBridgeConfig)

    @pytest.mark.asyncio
    async def test_initialize_and_shutdown(self):
        bridge = UnifiedContextBridge()
        await bridge.initialize()
        assert bridge._initialized is True
        
        await bridge.shutdown()
        assert bridge._initialized is False


    @pytest.mark.asyncio
    async def test_integrate_async_pipeline(self):
        bridge = UnifiedContextBridge()
        pipeline_mock = MagicMock()
        pipeline_mock.context_store = None
        
        bridge.integrate_async_pipeline(pipeline_mock)
        assert bridge.async_pipeline is pipeline_mock

    @pytest.mark.asyncio
    async def test_integrate_vision_intelligence(self):
        bridge = UnifiedContextBridge()
        vision_mock = MagicMock()
        vision_mock.context_store = None
        
        bridge.integrate_vision_intelligence(vision_mock)
        assert bridge.vision_intelligence is vision_mock

    @pytest.mark.asyncio
    async def test_integrate_context_aware_handler(self):
        bridge = UnifiedContextBridge()
        handler_mock = MagicMock()
        handler_mock.context_store = None
        
        bridge.integrate_context_aware_handler(handler_mock)
        assert bridge.context_aware_handler is handler_mock



    @pytest.mark.asyncio
    async def test_track_pending_question_vision_failure(self):
        bridge = UnifiedContextBridge()
        await bridge.initialize()
        
        vision_mock = AsyncMock()
        vision_mock.track_pending_question = AsyncMock(side_effect=Exception("test error"))
        bridge.vision_intelligence = vision_mock
        
        result = await bridge.track_pending_question(
            question_text="What is this?",
            window_type="window",
            window_id="win-123",
            space_id="space-456",
            snapshot_id="snap-789",
            summary="test summary"
        )
        
        assert result is None

    @pytest.mark.asyncio
    async def test_get_pending_context(self):
        bridge = UnifiedContextBridge()
        await bridge.initialize()
        
        mock_store = AsyncMock()
        mock_store.get_most_relevant = AsyncMock(return_value=[{"id": "ctx-123", "data": "test"}])
        bridge._context_store = mock_store
        
        result = await bridge.get_pending_context(category="VISION")
        assert result is not None

    @pytest.mark.asyncio
    async def test_get_pending_context_no_store(self):
        bridge = UnifiedContextBridge()
        # No initialization, no context store
        result = await bridge.get_pending_context(category="VISION")
        assert result is None

    @pytest.mark.asyncio
    async def test_clear_expired_contexts(self):
        bridge = UnifiedContextBridge()
        await bridge.initialize()
        
        mock_store = AsyncMock()
        mock_store.clear_expired = AsyncMock(return_value=5)
        bridge._context_store = mock_store
        
        result = await bridge.clear_expired_contexts()
        assert result == 5

    @pytest.mark.asyncio
    async def test_clear_expired_contexts_no_store(self):
        bridge = UnifiedContextBridge()
        # No initialization, no context store
        result = await bridge.clear_expired_contexts()
        assert result == 0

    @pytest.mark.asyncio
    async def test_get_stats(self):
        bridge = UnifiedContextBridge()
        await bridge.initialize()
        
        mock_store = AsyncMock()
        mock_store.get_stats = AsyncMock(return_value={"count": 10})
        bridge._context_store = mock_store
        
        stats = bridge.get_stats()
        assert "store_stats" in stats
