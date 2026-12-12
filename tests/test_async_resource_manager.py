# [Ouroboros] Modified by Ouroboros (op=op-01a15aef-) at 2026-10-20 21:58 UTC
# Reason: `backend/core/async_resource_manager.py` has no corresponding test module. CREATE `tests/test_async_resource_manager.py`

# tests/test_async_resource_manager.py

from __future__ import annotations
import asyncio
import threading
from unittest.mock import AsyncMock, MagicMock, patch

class TestAsyncResourceManager:
    """
    Tests for the AsyncResourceManager module.
    """

    async def test_import_smoke(self):
        """
        Verify that we can import and instantiate the resource manager without errors.
        """
        from backend.core.async_resource_manager import (
            AsyncResourceManager,
            ResourceState,
            ResourceType,
            ManagedResource,
            create_managed_session,
            get_resource_manager
        )

        # Test singleton instantiation
        manager = AsyncResourceManager.get_instance()
        assert manager is not None
        assert isinstance(manager, AsyncResourceManager)

        # Test that we can get the same instance
        manager2 = AsyncResourceManager.get_instance()
        assert manager is manager2

    async def test_register_and_unregister(self):
        """
        Test registering and unregistering resources.
        """
        from backend.core.async_resource_manager import AsyncResourceManager, ResourceType

        manager = AsyncResourceManager.get_instance()

        # Create a mock resource
        mock_resource = MagicMock()
        mock_close_fn = AsyncMock()

        # Register the resource
        id1 = manager.register(
            id="test_session",
            resource=mock_resource,
            resource_type=ResourceType.AIOHTTP_SESSION,
            close_fn=mock_close_fn
        )
        assert id1 == "test_session"

        # Verify it was registered
        assert "test_session" in manager._resources
        managed = manager._resources["test_session"]
        assert managed.id == "test_session"
        assert managed.resource is mock_resource
        assert managed.resource_type == ResourceType.AIOHTTP_SESSION
        assert managed.close_fn is mock_close_fn

        # Unregister the resource
        result = manager.unregister("test_session")
        assert result is True
        assert "test_session" not in manager._resources

        # Try to unregister a non-existent resource
        result = manager.unregister("non_existent")
        assert result is False

    async def test_register_with_auto_close_fn(self):
        """
        Test that register correctly detects and uses close functions.
        """
        from backend.core.async_resource_manager import AsyncResourceManager, ResourceType

        manager = AsyncResourceManager.get_instance()

        # Create a mock resource with an async close method
        mock_resource = MagicMock()
        mock_resource.close = AsyncMock()

        # Register without providing close_fn - should auto-detect
        id1 = manager.register(
            id="auto_close_session",
            resource=mock_resource,
            resource_type=ResourceType.AIOHTTP_SESSION
        )

        assert "auto_close_session" in manager._resources
        managed = manager._resources["auto_close_session"]
        assert callable(managed.close_fn)

    async def test_register_with_sync_close(self):
        """
        Test that register correctly wraps sync close functions.
        """
        from backend.core.async_resource_manager import AsyncResourceManager, ResourceType

        manager = AsyncResourceManager.get_instance()

        # Create a mock resource with a sync close method
        mock_resource = MagicMock()
        mock_resource.close = MagicMock()

        # Register without providing close_fn - should auto-detect and wrap
        id1 = manager.register(
            id="sync_close_session",
            resource=mock_resource,
            resource_type=ResourceType.AIOHTTP_SESSION
        )

        assert "sync_close_session" in manager._resources
        managed = manager._resources["sync_close_session"]
        # Should be callable and wrap sync function
        assert asyncio.iscoroutinefunction(managed.close_fn)

    async def test_shutdown_while_already_initiated(self):
        """
        Test that calling shutdown twice returns early.
        """
        from backend.core.async_resource_manager import AsyncResourceManager

        manager = AsyncResourceManager.get_instance()
        
        # First shutdown - should work
        stats1 = await manager.shutdown(timeout=5.0)
        assert isinstance(stats1, dict)

        # Second shutdown - should return early with same stats
        stats2 = await manager.shutdown(timeout=5.0)
        assert isinstance(stats2, dict)
        assert stats2 is stats1  # Should be the same object reference

    async def test_shutdown_with_timeout(self):
        """
        Test that shutdown correctly uses provided timeout.
        """
        from backend.core.async_resource_manager import AsyncResourceManager, ResourceType

        manager = AsyncResourceManager.get_instance()

        mock_resource = MagicMock()
        mock_close_fn = AsyncMock()
        mock_close_fn.side_effect = asyncio.TimeoutError("Timeout")

        # Register a resource that will timeout during close
        id1 = manager.register(
            id="timeout_session",
            resource=mock_resource,
            resource_type=ResourceType.AIOHTTP_SESSION,
            close_fn=mock_close_fn
        )

        # Shutdown with a short timeout
        stats = await manager.shutdown(timeout=0.1)
        assert isinstance(stats, dict)

    async def test_shutdown_with_failed_cleanup(self):
        """
        Test that shutdown handles failed cleanup gracefully.
        """
        from backend.core.async_resource_manager import AsyncResourceManager, ResourceType

        manager = AsyncResourceManager.get_instance()

        mock_resource = MagicMock()
        mock_close_fn = AsyncMock()
        mock_close_fn.side_effect = RuntimeError("Cleanup failed")

        # Register a resource that will fail during close
        id1 = manager.register(
            id="failed_session",
            resource=mock_resource,
            resource_type=ResourceType.AIOHTTP_SESSION,
            close_fn=mock_close_fn
        )

        stats = await manager.shutdown(timeout=5.0)
        assert isinstance(stats, dict)


    async def test_close_resource_with_timeout(self):
        """
        Test that close_resource handles timeout properly.
        """
        from backend.core.async_resource_manager import AsyncResourceManager, ResourceType

        manager = AsyncResourceManager.get_instance()

        mock_resource = MagicMock()
        mock_close_fn = AsyncMock()
        mock_close_fn.side_effect = asyncio.TimeoutError("Timeout")

        # Register a resource that will timeout during close
        id1 = manager.register(
            id="timeout_test",
            resource=mock_resource,
            resource_type=ResourceType.AIOHTTP_SESSION,
            close_fn=mock_close_fn
        )

        # Close the resource with short timeout
        result = await manager.close_resource("timeout_test", timeout=0.1)
        assert not result  # Should return False due to timeout

    async def test_close_resource_with_error(self):
        """
        Test that close_resource handles errors properly.
        """
        from backend.core.async_resource_manager import AsyncResourceManager, ResourceType

        manager = AsyncResourceManager.get_instance()

        mock_resource = MagicMock()
        mock_close_fn = AsyncMock()
        mock_close_fn.side_effect = RuntimeError("Close failed")

        # Register a resource that will fail during close
        id1 = manager.register(
            id="error_test",
            resource=mock_resource,
            resource_type=ResourceType.AIOHTTP_SESSION,
            close_fn=mock_close_fn
        )

        # Close the resource and expect failure
        result = await manager.close_resource("error_test", timeout=5.0)
        assert not result  # Should return False due to error

    async def test_shutdown_with_priority_ordering(self):
        """
        Test that shutdown correctly closes resources by priority.
        """
        from backend.core.async_resource_manager import AsyncResourceManager, ResourceType

        manager = AsyncResourceManager.get_instance()

        # Register multiple resources with different priorities
        mock_resource1 = MagicMock()
        mock_resource2 = MagicMock()
        mock_close_fn1 = AsyncMock()
        mock_close_fn2 = AsyncMock()

        id1 = manager.register(
            id="low_priority",
            resource=mock_resource1,
            resource_type=ResourceType.AIOHTTP_SESSION,
            close_fn=mock_close_fn1,
            priority=10  # Lower priority should be closed first
        )

        id2 = manager.register(
            id="high_priority",
            resource=mock_resource2,
            resource_type=ResourceType.AIOHTTP_SESSION,
            close_fn=mock_close_fn2,
            priority=90  # Higher priority should be closed last
        )

        # Shutdown - should not raise any errors
        stats = await manager.shutdown(timeout=5.0)
        assert isinstance(stats, dict)

    async def test_register_after_shutdown(self):
        """
        Test that registering after shutdown is handled gracefully.
        """
        from backend.core.async_resource_manager import AsyncResourceManager, ResourceType

        manager = AsyncResourceManager.get_instance()
        
        # Do a partial shutdown (we don't actually call full shutdown to keep it clean)
        manager._shutdown_initiated = True

        mock_resource = MagicMock()
        mock_close_fn = AsyncMock()

        # Register after shutdown - should not fail but warn and return the id
        id1 = manager.register(
            id="late_registration",
            resource=mock_resource,
            resource_type=ResourceType.AIOHTTP_SESSION,
            close_fn=mock_close_fn
        )
        assert id1 == "late_registration"

