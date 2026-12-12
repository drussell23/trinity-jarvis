# [Ouroboros] Modified by Ouroboros (op=op-01a16977-) at 2026-10-23 15:57 UTC
# Reason: `backend/core/experience_queue.py` has no corresponding test module. CREATE `tests/test_experience_queue.py` containing 

from __future__ import annotations
import asyncio
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
import pytest
from unittest.mock import patch, MagicMock, AsyncMock

from backend.core.experience_queue import (
    ExperienceType,
    ExperiencePriority,
    ProcessingStatus,
    ExperienceEntry,
    QueueStats,
    ExperienceStore,
    ExperienceDataQueue,
    ExperienceQueueProcessor,
)


class TestExperienceEntry:
    """Test ExperienceEntry class."""


    def test_age_seconds(self) -> None:
        entry = ExperienceEntry(
            id="test_id",
            experience_type=ExperienceType.VOICE_EMBEDDING,
            priority=ExperiencePriority.NORMAL,
            data={"key": "value"},
            created_at=100.0,
            expires_at=1000.0,
        )
        # Mock time.time() to return 150.0
        with patch("time.time", return_value=150.0):
            assert entry.age_seconds == 50.0

    def test_to_dict(self) -> None:
        entry = ExperienceEntry(
            id="test_id",
            experience_type=ExperienceType.VOICE_EMBEDDING,
            priority=ExperiencePriority.NORMAL,
            data={"key": "value"},
            created_at=100.0,
            expires_at=1000.0,
            status=ProcessingStatus.PROCESSED,
            attempts=2,
            last_attempt=50.0,
            content_hash="abc123",
            metadata={"source": "test"},
        )
        result = entry.to_dict()
        expected = {
            "id": "test_id",
            "experience_type": "voice_embedding",
            "priority": 3,
            "data": {"key": "value"},
            "created_at": 100.0,
            "expires_at": 1000.0,
            "status": "processed",
            "attempts": 2,
            "last_attempt": 50.0,
            "content_hash": "abc123",
            "metadata": {"source": "test"},
        }
        assert result == expected

    def test_from_dict(self) -> None:
        data = {
            "id": "test_id",
            "experience_type": "voice_embedding",
            "priority": 3,
            "data": {"key": "value"},
            "created_at": 100.0,
            "expires_at": 1000.0,
            "status": "processed",
            "attempts": 2,
            "last_attempt": 50.0,
            "content_hash": "abc123",
            "metadata": {"source": "test"},
        }
        entry = ExperienceEntry.from_dict(data)
        assert entry.id == "test_id"
        assert entry.experience_type == ExperienceType.VOICE_EMBEDDING
        assert entry.priority == ExperiencePriority.NORMAL
        assert entry.data == {"key": "value"}
        assert entry.created_at == 100.0
        assert entry.expires_at == 1000.0
        assert entry.status == ProcessingStatus.PROCESSED
        assert entry.attempts == 2
        assert entry.last_attempt == 50.0
        assert entry.content_hash == "abc123"
        assert entry.metadata == {"source": "test"}


class TestExperienceStore:
    """Test ExperienceStore class."""

    @pytest.mark.asyncio
    async def test_initialize(self, tmp_path: Path) -> None:
        db_path = tmp_path / "test.db"
        store = ExperienceStore(db_path)
        await store.initialize()
        assert db_path.exists()



    @pytest.mark.asyncio
    async def test_delete(self, tmp_path: Path) -> None:
        db_path = tmp_path / "test.db"
        store = ExperienceStore(db_path)
        await store.initialize()

        entry = ExperienceEntry(
            id="entry1",
            experience_type=ExperienceType.VOICE_EMBEDDING,
            priority=ExperiencePriority.NORMAL,
            data={"key": "value1"},
            created_at=100.0,
            expires_at=200.0,
        )
        await store.insert(entry)

        # Delete entry
        success = await store.delete("entry1")
        assert success is True

        # Verify deletion
        batch = await store.get_batch(batch_size=10)
        assert len(batch) == 0

    @pytest.mark.asyncio
    async def test_delete_batch(self, tmp_path: Path) -> None:
        db_path = tmp_path / "test.db"
        store = ExperienceStore(db_path)
        await store.initialize()

        entry1 = ExperienceEntry(
            id="entry1",
            experience_type=ExperienceType.VOICE_EMBEDDING,
            priority=ExperiencePriority.NORMAL,
            data={"key": "value1"},
            created_at=100.0,
            expires_at=200.0,
        )
        entry2 = ExperienceEntry(
            id="entry2",
            experience_type=ExperienceType.VOICE_EMBEDDING,
            priority=ExperiencePriority.NORMAL,
            data={"key": "value2"},
            created_at=100.0,
            expires_at=200.0,
        )
        await store.insert(entry1)
        await store.insert(entry2)

        # Delete batch
        count = await store.delete_batch(["entry1", "entry2"])
        assert count == 2

        # Verify deletion
        batch = await store.get_batch(batch_size=10)
        assert len(batch) == 0


    @pytest.mark.asyncio
    async def test_get_stats(self, tmp_path: Path) -> None:
        db_path = tmp_path / "test.db"
        store = ExperienceStore(db_path)
        await store.initialize()

        entry1 = ExperienceEntry(
            id="entry1",
            experience_type=ExperienceType.VOICE_EMBEDDING,
            priority=ExperiencePriority.NORMAL,
            data={"key": "value1"},
            created_at=100.0,
            expires_at=200.0,
        )
        entry2 = ExperienceEntry(
            id="entry2",
            experience_type=ExperienceType.VOICE_OUTCOME,
            priority=ExperiencePriority.HIGH,
            data={"key": "value2"},
            created_at=100.0,
            expires_at=200.0,
        )
        await store.insert(entry1)
        await store.insert(entry2)

        stats = await store.get_stats()
        assert stats.total_entries == 2
        assert stats.pending_entries == 2
        assert stats.entries_by_type["voice_embedding"] == 1
        assert stats.entries_by_type["voice_outcome"] == 1
        assert stats.entries_by_priority[3] == 1  # NORMAL priority
        assert stats.entries_by_priority[2] == 1  # HIGH priority

    @pytest.mark.asyncio
    async def test_check_duplicate(self, tmp_path: Path) -> None:
        db_path = tmp_path / "test.db"
        store = ExperienceStore(db_path)
        await store.initialize()

        entry = ExperienceEntry(
            id="entry1",
            experience_type=ExperienceType.VOICE_EMBEDDING,
            priority=ExperiencePriority.NORMAL,
            data={"key": "value1"},
            created_at=100.0,
            expires_at=200.0,
            content_hash="hash123",
        )
        await store.insert(entry)

        # Check duplicate (should exist)
        is_duplicate = await store.check_duplicate("hash123")
        assert is_duplicate is True

        # Check non-duplicate (should not exist)
        is_duplicate = await store.check_duplicate("hash456")
        assert is_duplicate is False


class TestExperienceDataQueue:
    """Test ExperienceDataQueue class."""

    @pytest.mark.asyncio
    async def test_enqueue_and_dequeue_batch(self, tmp_path: Path) -> None:
        queue = ExperienceDataQueue(store_path=tmp_path / "test.db")
        await queue.initialize()

        # Enqueue entry
        entry_id = await queue.enqueue(
            experience_type=ExperienceType.VOICE_EMBEDDING,
            data={"key": "value"},
            priority=ExperiencePriority.NORMAL
        )
        assert entry_id is not None

        # Dequeue batch
        batch = await queue.dequeue_batch(batch_size=10)
        assert len(batch) == 1
        assert batch[0].id == entry_id
        assert batch[0].status == ProcessingStatus.PROCESSING

    @pytest.mark.asyncio
    async def test_mark_processed(self, tmp_path: Path) -> None:
        queue = ExperienceDataQueue(store_path=tmp_path / "test.db")
        await queue.initialize()

        # Enqueue entry
        entry_id = await queue.enqueue(
            experience_type=ExperienceType.VOICE_EMBEDDING,
            data={"key": "value"},
            priority=ExperiencePriority.NORMAL
        )

        # Dequeue entry
        batch = await queue.dequeue_batch(batch_size=10)
        assert len(batch) == 1
        entry = batch[0]

        # Mark as processed
        await queue.mark_processed(entry.id)

        # Verify deletion
        batch = await queue.dequeue_batch(batch_size=10)
        assert len(batch) == 0

    @pytest.mark.asyncio
    async def test_mark_processed_batch(self, tmp_path: Path) -> None:
        queue = ExperienceDataQueue(store_path=tmp_path / "test.db")
        await queue.initialize()

        # Enqueue entries
        entry_id1 = await queue.enqueue(
            experience_type=ExperienceType.VOICE_EMBEDDING,
            data={"key": "value1"},
            priority=ExperiencePriority.NORMAL
        )
        entry_id2 = await queue.enqueue(
            experience_type=ExperienceType.VOICE_EMBEDDING,
            data={"key": "value2"},
            priority=ExperiencePriority.NORMAL
        )

        # Dequeue entries
        batch = await queue.dequeue_batch(batch_size=10)
        assert len(batch) == 2

        # Mark as processed in batch
        await queue.mark_processed_batch([entry_id1, entry_id2])

        # Verify deletion
        batch = await queue.dequeue_batch(batch_size=10)
        assert len(batch) == 0


    @pytest.mark.asyncio
    async def test_get_stats(self, tmp_path: Path) -> None:
        queue = ExperienceDataQueue(store_path=tmp_path / "test.db")
        await queue.initialize()

        # Enqueue entries
        await queue.enqueue(
            experience_type=ExperienceType.VOICE_EMBEDDING,
            data={"key": "value1"},
            priority=ExperiencePriority.NORMAL
        )
        await queue.enqueue(
            experience_type=ExperienceType.VOICE_OUTCOME,
            data={"key": "value2"},
            priority=ExperiencePriority.HIGH
        )

        stats = await queue.get_stats()
        assert stats.total_entries == 2
        assert stats.pending_entries == 2
        assert stats.entries_by_type["voice_embedding"] == 1
        assert stats.entries_by_type["voice_outcome"] == 1

    @pytest.mark.asyncio
    async def test_cleanup(self, tmp_path: Path) -> None:
        queue = ExperienceDataQueue(store_path=tmp_path / "test.db")
        await queue.initialize()

        # Enqueue expired entry
        entry_id = await queue.enqueue(
            experience_type=ExperienceType.VOICE_EMBEDDING,
            data={"key": "value1"},
            priority=ExperiencePriority.NORMAL,
            ttl_hours=-1  # Expired immediately
        )

        # Cleanup expired entries
        count = await queue.cleanup()
        assert count == 1

        # Verify cleanup
        stats = await queue.get_stats()
        assert stats.total_entries == 0

    @pytest.mark.asyncio
    async def test_enqueue_duplicate_disabled(self, tmp_path: Path) -> None:
        queue = ExperienceDataQueue(store_path=tmp_path / "test.db", dedup_enabled=False)
        await queue.initialize()

        # Enqueue same entry twice with same hash
        entry_id1 = await queue.enqueue(
            experience_type=ExperienceType.VOICE_EMBEDDING,
            data={"key": "value"},
            priority=ExperiencePriority.NORMAL,
            metadata={"content_hash": "hash123"}
        )
        entry_id2 = await queue.enqueue(
            experience_type=ExperienceType.VOICE_EMBEDDING,
            data={"key": "value"},
            priority=ExperiencePriority.NORMAL,
            metadata={"content_hash": "hash123"}
        )

        # Both should be accepted since deduplication is disabled
        assert entry_id1 is not None
        assert entry_id2 is not None

    @pytest.mark.asyncio
    async def test_enqueue_duplicate_enabled(self, tmp_path: Path) -> None:
        queue = ExperienceDataQueue(store_path=tmp_path / "test.db", dedup_enabled=True)
        await queue.initialize()

        # Enqueue same entry twice with same hash
        entry_id1 = await queue.enqueue(
            experience_type=ExperienceType.VOICE_EMBEDDING,
            data={"key": "value"},
            priority=ExperiencePriority.NORMAL,
            metadata={"content_hash": "hash123"}
        )
        entry_id2 = await queue.enqueue(
            experience_type=ExperienceType.VOICE_EMBEDDING,
            data={"key": "value"},
            priority=ExperiencePriority.NORMAL,
            metadata={"content_hash": "hash123"}
        )

        # First should be accepted, second rejected due to deduplication
        assert entry_id1 is not None
        assert entry_id2 is None

    @pytest.mark.asyncio
    async def test_enqueue_size_limit(self, tmp_path: Path) -> None:
        queue = ExperienceDataQueue(store_path=tmp_path / "test.db", max_size_mb=0.000001)  # Very small limit
        await queue.initialize()

        # Enqueue entry that should be rejected due to size limit
        entry_id = await queue.enqueue(
            experience_type=ExperienceType.VOICE_EMBEDDING,
            data={"key": "value"},
            priority=ExperiencePriority.NORMAL
        )

        assert entry_id is None


def test_import_smoke() -> None:
    """Ensure all public imports work correctly."""
    # This test ensures no import errors in the module
    assert ExperienceType is not None
    assert ExperiencePriority is not None
    assert ProcessingStatus is not None
    assert ExperienceEntry is not None
    assert QueueStats is not None
    assert ExperienceStore is not None
    assert ExperienceDataQueue is not None
    assert ExperienceQueueProcessor is not None