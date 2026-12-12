# [Ouroboros] Modified by Ouroboros (op=op-01a168ab-) at 2026-10-23 12:12 UTC
# Reason: `backend/core/restart_deduplicator.py` has no corresponding test module. CREATE `tests/test_restart_deduplicator.py` con

from __future__ import annotations
import asyncio
import time
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.core.restart_deduplicator import (
    CooldownActive,
    RestartDeduplicator,
    get_restart_deduplicator,
)


def test_import_smoke() -> None:
    """Ensure the module imports cleanly."""
    assert RestartDeduplicator is not None
    assert CooldownActive is not None
    assert get_restart_deduplicator is not None


class TestRestartDeduplicator:
    @pytest.mark.asyncio
    async def test_request_first_call_succeeds(self):
        """First call to request() should succeed and run the coro_factory."""
        dedup = RestartDeduplicator()
        mock_coro = AsyncMock(return_value="success")
        
        task = await dedup.request(
            service="test_service",
            coro_factory=mock_coro,
            reason="test reason",
            caller="test_caller"
        )
        
        result = await task
        assert result == "success"
        mock_coro.assert_awaited_once()







    @pytest.mark.asyncio
    async def test_multiple_services_independence(self):
        """Different services should be independent of each other."""
        dedup = RestartDeduplicator(default_cooldown_s=1.0)
        mock_coro = AsyncMock(return_value="success")
        
        # Start two different service requests
        task1 = await dedup.request(
            service="service_a",
            coro_factory=mock_coro,
            reason="test reason a",
            caller="test_caller_a"
        )
        
        task2 = await dedup.request(
            service="service_b",
            coro_factory=mock_coro,
            reason="test reason b",
            caller="test_caller_b"
        )
        
        # They should be different tasks
        assert task1 is not task2
        
        # Both should succeed
        result1 = await task1
        result2 = await task2
        assert result1 == "success"
        assert result2 == "success"
