# [Ouroboros] Modified by Ouroboros (op=op-01a1689f-) at 2026-10-23 12:02 UTC
# Reason: `backend/core/bounded_queue.py` has no corresponding test module. CREATE `tests/test_bounded_queue.py` containing focuse

from __future__ import annotations
import asyncio
import logging
import os
from unittest.mock import patch

import pytest

from backend.core.bounded_queue import (
    BoundedAsyncQueue,
    OverflowPolicy,
    create_bounded_queue,
    get_all_queue_stats,
)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def test_import_smoke() -> None:
    """Ensure all public symbols can be imported."""
    assert BoundedAsyncQueue
    assert OverflowPolicy
    assert create_bounded_queue
    assert get_all_queue_stats


class TestBoundedAsyncQueue:
    @pytest.mark.asyncio
    async def test_put_and_get(self) -> None:
        queue = BoundedAsyncQueue(maxsize=2)
        await queue.put(1)
        await queue.put(2)
        assert queue.qsize() == 2
        assert await queue.get() == 1
        assert await queue.get() == 2

    @pytest.mark.asyncio
    async def test_put_nowait(self) -> None:
        queue = BoundedAsyncQueue(maxsize=2)
        queue.put_nowait(1)
        queue.put_nowait(2)
        assert queue.qsize() == 2
        assert queue.get_nowait() == 1
        assert queue.get_nowait() == 2

    @pytest.mark.asyncio
    async def test_block_policy(self) -> None:
        queue = BoundedAsyncQueue(maxsize=1, policy=OverflowPolicy.BLOCK)
        await queue.put(1)
        # This should not block immediately
        assert queue.qsize() == 1
        # Start a task that will block on put
        async def blocking_put():
            await queue.put(2)
        task = asyncio.create_task(blocking_put())
        # Give it time to block
        await asyncio.sleep(0.01)
        # Cancel the task
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    @pytest.mark.asyncio
    async def test_drop_oldest_policy(self) -> None:
        queue = BoundedAsyncQueue(maxsize=2, policy=OverflowPolicy.DROP_OLDEST)
        await queue.put(1)
        await queue.put(2)
        # This should drop the oldest item (1)
        await queue.put(3)
        assert queue.dropped_count == 1
        assert queue.qsize() == 2
        assert await queue.get() == 2  # oldest dropped
        assert await queue.get() == 3

    @pytest.mark.asyncio
    async def test_drop_newest_policy(self) -> None:
        queue = BoundedAsyncQueue(maxsize=2, policy=OverflowPolicy.DROP_NEWEST)
        await queue.put(1)
        await queue.put(2)
        # This should drop the newest item (3)
        await queue.put(3)
        assert queue.dropped_count == 1
        assert queue.qsize() == 2
        assert await queue.get() == 1
        assert await queue.get() == 2

    @pytest.mark.asyncio
    async def test_warn_and_block_policy(self) -> None:
        with patch("backend.core.bounded_queue.logger") as mock_logger:
            queue = BoundedAsyncQueue(maxsize=1, policy=OverflowPolicy.WARN_AND_BLOCK)
            await queue.put(1)
            # This should not block immediately
            assert queue.qsize() == 1
            # Start a task that will block on put
            async def blocking_put():
                await queue.put(2)
            task = asyncio.create_task(blocking_put())
            # Give it time to block
            await asyncio.sleep(0.01)
            # Cancel the task
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            # Should have logged a warning
            mock_logger.warning.assert_called()

    @pytest.mark.asyncio
    async def test_get_stats(self) -> None:
        queue = BoundedAsyncQueue(maxsize=2, policy=OverflowPolicy.DROP_OLDEST)
        await queue.put(1)
        stats = queue.get_stats()
        assert stats["name"] == ""
        assert stats["maxsize"] == 2
        assert stats["policy"] == "drop_oldest"
        assert stats["current_size"] == 1
        assert stats["total_puts"] == 1
        assert stats["total_gets"] == 0
        assert stats["dropped_count"] == 0

    @pytest.mark.asyncio
    async def test_peak_size_tracking(self) -> None:
        queue = BoundedAsyncQueue(maxsize=2)
        await queue.put(1)
        assert queue.peak_size == 1
        await queue.put(2)
        assert queue.peak_size == 2
        await queue.get()
        assert queue.peak_size == 2  # Should not decrease

    @pytest.mark.asyncio
    async def test_total_puts_gets_tracking(self) -> None:
        queue = BoundedAsyncQueue(maxsize=2)
        await queue.put(1)
        await queue.put(2)
        assert queue.total_puts == 2
        assert queue.total_gets == 0
        await queue.get()
        assert queue.total_gets == 1

    @pytest.mark.asyncio
    async def test_dropped_count_tracking(self) -> None:
        queue = BoundedAsyncQueue(maxsize=2, policy=OverflowPolicy.DROP_NEWEST)
        await queue.put(1)
        await queue.put(2)
        await queue.put(3)  # Should drop newest
        assert queue.dropped_count == 1

    @pytest.mark.asyncio
    async def test_create_bounded_queue_factory(self) -> None:
        queue = create_bounded_queue(maxsize=5, policy=OverflowPolicy.DROP_OLDEST, name="test_queue")
        assert isinstance(queue, BoundedAsyncQueue)
        assert queue.maxsize == 5
        assert queue.policy == OverflowPolicy.DROP_OLDEST
        assert queue.name == "test_queue"

    @pytest.mark.asyncio
    async def test_get_all_queue_stats(self) -> None:
        queue1 = BoundedAsyncQueue(maxsize=2, name="queue1")
        queue2 = BoundedAsyncQueue(maxsize=3, name="queue2")
        stats = get_all_queue_stats()
        assert "queue1" in stats
        assert "queue2" in stats
        assert stats["queue1"]["name"] == "queue1"
        assert stats["queue2"]["name"] == "queue2"

    @pytest.mark.asyncio
    async def test_empty_queue_get_nowait(self) -> None:
        queue = BoundedAsyncQueue(maxsize=2)
        with pytest.raises(asyncio.QueueEmpty):
            queue.get_nowait()

    @pytest.mark.asyncio
    async def test_full_queue_put_nowait(self) -> None:
        queue = BoundedAsyncQueue(maxsize=1)
        queue.put_nowait(1)
        with pytest.raises(asyncio.QueueFull):
            queue.put_nowait(2)
