# [Ouroboros] Modified by Ouroboros (op=op-01a16c85-) at 2026-10-24 06:10 UTC
# Reason: `backend/core/context/store_interface.py` has no corresponding test module. CREATE `tests/test_store_interface.py` conta

from __future__ import annotations
import asyncio
from datetime import datetime, timedelta
from typing import List
from unittest.mock import AsyncMock, MagicMock, patch
import pytest
from backend.core.context.store_interface import (
    ContextQuery,
    ContextStore,
    ContextStoreFactory,
)
from backend.core.models.context_envelope import (
    ContextEnvelope,
    ContextMetadata,
    ContextPayload,
)

class FakeContextPayload(ContextPayload):
    """A minimal implementation of ContextPayload for testing."""

    def __init__(self, content: str = ""):
        self.content = content

    def to_dict(self) -> dict:
        return {"content": self.content}

    @classmethod
    def from_dict(cls, data: dict) -> "FakeContextPayload":
        return cls(data["content"])

class FakeStore(ContextStore[FakeContextPayload]):
    """A minimal implementation of ContextStore for testing."""

    def __init__(self):
        self._envelopes: dict[str, ContextEnvelope[FakeContextPayload]] = {}

    async def add(self, envelope: ContextEnvelope[FakeContextPayload]) -> str:
        envelope_id = f"fake_{len(self._envelopes)}"
        self._envelopes[envelope_id] = envelope
        return envelope_id

    async def get(self, envelope_id: str) -> ContextEnvelope[FakeContextPayload] | None:
        return self._envelopes.get(envelope_id)

    async def update(self, envelope: ContextEnvelope[FakeContextPayload]) -> bool:
        if envelope.metadata.id not in self._envelopes:
            return False
        self._envelopes[envelope.metadata.id] = envelope
        return True

    async def delete(self, envelope_id: str) -> bool:
        if envelope_id not in self._envelopes:
            return False
        del self._envelopes[envelope_id]
        return True

    async def query(self, query: ContextQuery) -> list[ContextEnvelope[FakeContextPayload]]:
        return query.apply(self._envelopes.values())

    async def get_all(self) -> list[ContextEnvelope[FakeContextPayload]]:
        return list(self._envelopes.values())

    async def clear_expired(self) -> int:
        # For testing, we don't actually expire anything
        return 0

    async def clear_all(self) -> None:
        self._envelopes.clear()

    async def count(self) -> int:
        return len(self._envelopes)


class TestContextQuery:

    @pytest.mark.asyncio
    async def test_with_tag_filters_by_tag(self):
        query = ContextQuery().with_tag("important")
        # Create some envelopes with different tags
        env1 = ContextEnvelope(
            metadata=ContextMetadata(id="1", category="TEST", tags={"important", "urgent"}, created_at=datetime.utcnow()),
            payload=FakeContextPayload("test content"),
        )
        env2 = ContextEnvelope(
            metadata=ContextMetadata(id="2", category="TEST", tags={"normal"}, created_at=datetime.utcnow()),
            payload=FakeContextPayload("other content"),
        )
        
        result = query.apply([env1, env2])
        assert len(result) == 1
        assert "important" in result[0].metadata.tags



    @pytest.mark.asyncio
    async def test_created_after_filters_by_time(self):
        now = datetime.utcnow()
        cutoff = now - timedelta(minutes=10)
        query = ContextQuery().created_after(cutoff)
        
        env1 = ContextEnvelope(
            metadata=ContextMetadata(id="1", category="TEST", tags=set(), created_at=now),
            payload=FakeContextPayload("test content"),
        )
        env2 = ContextEnvelope(
            metadata=ContextMetadata(id="2", category="TEST", tags=set(), created_at=cutoff - timedelta(minutes=5)),
            payload=FakeContextPayload("other content"),
        )
        
        result = query.apply([env1, env2])
        assert len(result) == 1
        assert result[0].metadata.created_at == now


    @pytest.mark.asyncio
    async def test_sort_by_created_at_sorts_correctly(self):
        now = datetime.utcnow()
        past = now - timedelta(minutes=10)
        query = ContextQuery().sort_by_created_at()
        
        env1 = ContextEnvelope(
            metadata=ContextMetadata(id="1", category="TEST", tags=set(), created_at=now),
            payload=FakeContextPayload("test content"),
        )
        env2 = ContextEnvelope(
            metadata=ContextMetadata(id="2", category="TEST", tags=set(), created_at=past),
            payload=FakeContextPayload("other content"),
        )
        
        result = query.apply([env1, env2])
        assert len(result) == 2
        assert result[0].metadata.created_at == now  # Newest first
        assert result[1].metadata.created_at == past

    @pytest.mark.asyncio
    async def test_limit_applies_correctly(self):
        query = ContextQuery().limit(1)
        # Create some envelopes
        env1 = ContextEnvelope(
            metadata=ContextMetadata(id="1", category="TEST", tags=set(), created_at=datetime.utcnow()),
            payload=FakeContextPayload("test content"),
        )
        env2 = ContextEnvelope(
            metadata=ContextMetadata(id="2", category="TEST", tags=set(), created_at=datetime.utcnow()),
            payload=FakeContextPayload("other content"),
        )
        
        result = query.apply([env1, env2])
        assert len(result) == 1

    @pytest.mark.asyncio
    async def test_limit_raises_value_error_for_negative(self):
        with pytest.raises(ValueError, match="Limit must be non-negative"):
            ContextQuery().limit(-1)


class TestContextStore:
    @pytest.mark.asyncio
    async def test_add_returns_envelope_id(self):
        store = FakeStore()
        envelope = ContextEnvelope(
            metadata=ContextMetadata(id="", category="TEST", tags=set(), created_at=datetime.utcnow()),
            payload=FakeContextPayload("test content"),
        )
        
        envelope_id = await store.add(envelope)
        assert isinstance(envelope_id, str)
        assert len(envelope_id) > 0


    @pytest.mark.asyncio
    async def test_get_returns_none_for_nonexistent(self):
        store = FakeStore()
        retrieved = await store.get("nonexistent")
        assert retrieved is None


    @pytest.mark.asyncio
    async def test_update_fails_for_nonexistent(self):
        store = FakeStore()
        envelope = ContextEnvelope(
            metadata=ContextMetadata(id="nonexistent", category="TEST", tags=set(), created_at=datetime.utcnow()),
            payload=FakeContextPayload("test content"),
        )
        
        success = await store.update(envelope)
        assert success is False

    @pytest.mark.asyncio
    async def test_delete_succeeds(self):
        store = FakeStore()
        envelope = ContextEnvelope(
            metadata=ContextMetadata(id="", category="TEST", tags=set(), created_at=datetime.utcnow()),
            payload=FakeContextPayload("test content"),
        )
        
        envelope_id = await store.add(envelope)
        success = await store.delete(envelope_id)
        assert success is True

    @pytest.mark.asyncio
    async def test_delete_fails_for_nonexistent(self):
        store = FakeStore()
        success = await store.delete("nonexistent")
        assert success is False


    @pytest.mark.asyncio
    async def test_get_all_returns_all_envelopes(self):
        store = FakeStore()
        envelope1 = ContextEnvelope(
            metadata=ContextMetadata(id="", category="TEST", tags=set(), created_at=datetime.utcnow()),
            payload=FakeContextPayload("test content"),
        )
        envelope2 = ContextEnvelope(
            metadata=ContextMetadata(id="", category="OTHER", tags=set(), created_at=datetime.utcnow()),
            payload=FakeContextPayload("other content"),
        )
        
        await store.add(envelope1)
        await store.add(envelope2)
        
        all_envelopes = await store.get_all()
        assert len(all_envelopes) == 2

    @pytest.mark.asyncio
    async def test_clear_expired_works(self):
        store = FakeStore()
        count = await store.clear_expired()
        assert count == 0

    @pytest.mark.asyncio
    async def test_clear_all_works(self):
        store = FakeStore()
        envelope = ContextEnvelope(
            metadata=ContextMetadata(id="", category="TEST", tags=set(), created_at=datetime.utcnow()),
            payload=FakeContextPayload("test content"),
        )
        
        await store.add(envelope)
        assert await store.count() == 1
        
        await store.clear_all()
        assert await store.count() == 0

    @pytest.mark.asyncio
    async def test_count_works(self):
        store = FakeStore()
        envelope = ContextEnvelope(
            metadata=ContextMetadata(id="", category="TEST", tags=set(), created_at=datetime.utcnow()),
            payload=FakeContextPayload("test content"),
        )
        
        await store.add(envelope)
        count = await store.count()
        assert count == 1

    @pytest.mark.asyncio
    async def test_get_most_relevant_works(self):
        store = FakeStore()
        envelope1 = ContextEnvelope(
            metadata=ContextMetadata(id="", category="TEST", tags=set(), created_at=datetime.utcnow()),
            payload=FakeContextPayload("test content"),
        )
        envelope1._relevance_score = 0.8
        
        envelope2 = ContextEnvelope(
            metadata=ContextMetadata(id="", category="TEST", tags=set(), created_at=datetime.utcnow()),
            payload=FakeContextPayload("other content"),
        )
        envelope2._relevance_score = 0.5
        
        await store.add(envelope1)
        await store.add(envelope2)
        
        results = await store.get_most_relevant()
        assert len(results) == 1
        assert results[0]._relevance_score == 0.8

    @pytest.mark.asyncio
    async def test_get_recent_works(self):
        store = FakeStore()
        now = datetime.utcnow()
        past = now - timedelta(minutes=10)
        
        envelope1 = ContextEnvelope(
            metadata=ContextMetadata(id="", category="TEST", tags=set(), created_at=now),
            payload=FakeContextPayload("test content"),
        )
        envelope2 = ContextEnvelope(
            metadata=ContextMetadata(id="", category="TEST", tags=set(), created_at=past),
            payload=FakeContextPayload("other content"),
        )
        
        await store.add(envelope1)
        await store.add(envelope2)
        
        results = await store.get_recent(300)  # 5 minutes
        assert len(results) == 1
        assert results[0].metadata.created_at == now


    @pytest.mark.asyncio
    async def test_mark_consumed_fails_for_nonexistent(self):
        store = FakeStore()
        success = await store.mark_consumed("nonexistent")
        assert success is False


    @pytest.mark.asyncio
    async def test_invalidate_fails_for_nonexistent(self):
        store = FakeStore()
        success = await store.invalidate("nonexistent", "test reason")
        assert success is False


