# [Ouroboros] Modified by Ouroboros (op=op-01a16dbd-) at 2026-10-24 11:52 UTC
# Reason: `backend/system/contact_resolver.py` has no corresponding test module. CREATE `tests/test_contact_resolver.py` containin

from __future__ import annotations
import asyncio
import json
from unittest.mock import MagicMock, patch

import pytest

from backend.system.contact_resolver import (
    ContactInfo,
    ContactResolver,
    _CacheEntry,
    get_contact_resolver,
)


@pytest.mark.asyncio
async def test_contact_resolver_import_smoke() -> None:
    """Verify the module can be imported and basic classes are accessible."""
    assert ContactInfo
    assert ContactResolver
    assert _CacheEntry
    assert get_contact_resolver


@pytest.mark.asyncio
async def test_contact_resolver_singleton() -> None:
    """Ensure get_contact_resolver returns the same instance."""
    resolver1 = get_contact_resolver()
    resolver2 = get_contact_resolver()
    assert resolver1 is resolver2


@pytest.mark.asyncio
async def test_contact_resolver_resolve_empty_name() -> None:
    """Test that resolve returns None for empty or whitespace-only names."""
    resolver = get_contact_resolver()
    assert await resolver.resolve("") is None
    assert await resolver.resolve("   ") is None












@pytest.mark.asyncio
async def test_contact_resolver_clear_cache() -> None:
    """Test that clear_cache clears the cache."""
    resolver = get_contact_resolver()
    contact_info = ContactInfo(name="John Doe", phones=[], emails=[])
    resolver._cache["john doe"] = _CacheEntry(contact_info, 0.0)
    
    assert len(resolver._cache) == 1
    resolver.clear_cache()
    assert len(resolver._cache) == 0
