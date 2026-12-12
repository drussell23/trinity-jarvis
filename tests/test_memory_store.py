# [Ouroboros] Modified by Ouroboros (op=op-01a16c81-) at 2026-10-24 06:05 UTC
# Reason: `backend/core/context/memory_store.py` has no corresponding test module. CREATE `tests/test_memory_store.py` containing 

from __future__ import annotations
import asyncio
import os
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, List
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from backend.core.context.memory_store import InMemoryContextStore
from backend.core.models.context_envelope import ContextEnvelope, ContextMetadata, ContextPayload, ContextState, ContextCategory, ContextPriority


class MockContextEnvelope:
    def __init__(self, envelope_id: str = "test-id", category: str = "TEST", tags: list[str] = None, expires_in_hours: int = 24):
        self.metadata = ContextMetadata(
            id=envelope_id,
            category=ContextCategory[category],
            priority=ContextPriority.NORMAL,
            tags=tags or [],
            created_at=datetime.utcnow(),
            expires_at=datetime.utcnow() + timedelta(hours=expires_in_hours),
        )
        self.payload = ContextPayload(data={"test": "data"})
        self.state = ContextState.ACTIVE

    def is_valid(self):
        return self.state == ContextState.ACTIVE

    def is_expired(self, now=None):
        if now is None:
            now = datetime.utcnow()
        return now > self.metadata.expires_at

    def access(self):
        pass


def create_mock_envelope(envelope_id: str = "test-id", category: str = "TEST", tags: list[str] = None, expires_in_hours: int = 24) -> ContextEnvelope:
    return MockContextEnvelope(envelope_id, category, tags, expires_in_hours)


def test_import_smoke_test():
    """Import smoke test - verify module can be imported without errors."""
    assert InMemoryContextStore is not None


@pytest.mark.asyncio
async def test_initialization():
    """Test that store initializes correctly with default and custom parameters."""
    store = InMemoryContextStore()
    assert store._max_size == 1000
    assert store._cleanup_interval == 60
    assert isinstance(store._store, OrderedDict)
    assert store._cleanup_task is None

    store = InMemoryContextStore(max_size=500, auto_cleanup_interval=30)
    assert store._max_size == 500
    assert store._cleanup_interval == 30


























