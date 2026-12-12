# [Ouroboros] Modified by Ouroboros (op=op-01a16dce-) at 2026-10-24 12:08 UTC
# Reason: `backend/system/app_library.py` has no corresponding test module. CREATE `tests/test_app_library.py` containing focused 

from __future__ import annotations
import asyncio
import json
import logging
import os
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# Import the module under test
from backend.system.app_library import (
    AppLibrary,
    AppResolutionResult,
    SpotlightCacheEntry,
    get_app_library,
)

class TestAppLibrary:
    @pytest.fixture(autouse=True)
    def setup_and_teardown(self):
        # Ensure we start with a clean instance
        AppLibrary._instance = None
        yield
        # Clean up after tests
        AppLibrary._instance = None

    def test_get_app_library_singleton(self):
        """Test that get_app_library returns the same instance."""
        lib1 = get_app_library()
        lib2 = get_app_library()
        assert lib1 is lib2

    @pytest.mark.asyncio
    async def test_resolve_app_name_async_empty_input(self):
        """Test resolving empty input."""
        library = get_app_library()
        result = await library.resolve_app_name_async("")
        assert not result.found
        assert result.resolution_method == "invalid_input"

    @pytest.mark.asyncio
    async def test_resolve_app_name_async_invalid_input(self):
        """Test resolving whitespace-only input."""
        library = get_app_library()
        result = await library.resolve_app_name_async("   ")
        assert not result.found
        assert result.resolution_method == "invalid_input"

    @pytest.mark.asyncio
    async def test_resolve_app_name_async_cache_hit(self):
        """Test that cache hits work correctly."""
        library = get_app_library()
        
        # Setup cache entry
        mock_entry = SpotlightCacheEntry(
            app_name="Google Chrome",
            bundle_name="Google Chrome.app",
            path="/Applications/Google Chrome.app",
            bundle_id="com.google.Chrome"
        )
        library._resolution_cache["chrome"] = mock_entry
        
        # Mock the running status check to avoid real yabai calls
        with patch.object(library, '_check_running_status_async', new_callable=AsyncMock) as mock_check:
            mock_check.return_value = (False, 0)
            result = await library.resolve_app_name_async("Chrome")
            
        assert result.found
        assert result.app_name == "Google Chrome"
        assert result.resolution_method == "cache"



    @pytest.mark.asyncio
    async def test_resolve_app_name_async_not_found(self):
        """Test when app is not found at all."""
        library = get_app_library()
        
        # Mock spotlight returning None (no exact match)
        # Spotlight finds nothing, and the catalog holds no such app -- the
        # catalog is the test's, never this Mac's installed apps.
        with patch.object(library, '_query_spotlight_async', new_callable=AsyncMock) as mock_query, \
                patch.object(library, '_ensure_catalog_fresh_async', new_callable=AsyncMock):
            mock_query.return_value = None
            library._app_catalog = {}
            library._resolution_cache.pop("nonexistentapp", None)
            result = await library.resolve_app_name_async("NonExistentApp")

        assert not result.found
        assert result.resolution_method == "not_found"

    @pytest.mark.asyncio
    async def test_a_name_is_matched_by_likeness_in_order_never_by_shared_letters(self):
        """2026-11-15: "NonExistentApp" resolved to "Expansion Slot Utility"
        (a long name holds most letters) -- and was learned as an alias. A
        misheard name still finds its app."""
        library = get_app_library()
        catalog = {name.lower(): SpotlightCacheEntry(app_name=name, bundle_name=f"{name}.app",
                                                     path=f"/Applications/{name}.app", bundle_id=None)
                   for name in ("Expansion Slot Utility", "Safari", "Xcode", "Notes")}
        with patch.object(library, '_query_spotlight_async', new_callable=AsyncMock, return_value=None), \
                patch.object(library, '_ensure_catalog_fresh_async', new_callable=AsyncMock):
            library._app_catalog = catalog
            for asked in ("nonexistentapp", "safary", "xcod"):
                library._resolution_cache.pop(asked, None)
                library._learned_aliases.pop(asked, None)
            missing = await library.resolve_app_name_async("NonExistentApp", include_running_status=False)
            misheard = await library.resolve_app_name_async("safary", include_running_status=False)
            short = await library.resolve_app_name_async("xcod", include_running_status=False)
        assert not missing.found and "nonexistentapp" not in library._learned_aliases
        assert (misheard.found, misheard.app_name) == (True, "Safari")
        assert (short.found, short.app_name) == (True, "Xcode")

    @pytest.mark.asyncio
    async def test_query_spotlight_async_timeout(self):
        """Test spotlight query timeout handling."""
        library = get_app_library()
        
        with patch('backend.system.app_library.run_off_loop', new_callable=AsyncMock) as run:
            run.side_effect = subprocess.TimeoutExpired(["mdfind"], 5.0)

            result = await library._query_spotlight_async("Chrome")

        assert result is None and run.await_count == 1


    @pytest.mark.asyncio
    async def test_get_bundle_id_async_failure(self):
        """Test getting bundle ID when it fails."""
        library = get_app_library()
        
        with patch('backend.system.app_library.run_off_loop', new_callable=AsyncMock) as run, \
                patch('os.path.exists', return_value=True):
            run.return_value = subprocess.CompletedProcess(["defaults"], 1, b"", b"Error")

            result = await library._get_bundle_id_async("/Applications/Google Chrome.app")

        assert result is None and run.await_count == 1

    @pytest.mark.asyncio
    async def test_is_app_running_async(self, monkeypatch):
        """Test checking if app is running (yabai's window list, over its client)."""
        self._yabai_windows(monkeypatch, [{"app": "Google Chrome", "id": 123}])
        assert await get_app_library().is_app_running_async("Google Chrome") is True

    @pytest.mark.asyncio
    async def test_is_app_running_async_not_running(self, monkeypatch):
        """Test checking if app is not running."""
        self._yabai_windows(monkeypatch, [{"app": "Firefox", "id": 456}])
        assert await get_app_library().is_app_running_async("Google Chrome") is False

    @pytest.mark.asyncio
    async def test_is_app_running_async_when_yabai_cannot_answer(self, monkeypatch):
        """Screens asleep: no answer about windows -- not running by yabai's word."""
        from backend.core import desktop_truth as dt

        async def asleep(*args, timeout=None):
            return dt.YabaiReply(dt.NO_ACTIVE_DISPLAY, [])
        monkeypatch.setattr(dt, "yabai_ask", asleep)
        assert await get_app_library().is_app_running_async("Google Chrome") is False

    @staticmethod
    def _yabai_windows(monkeypatch, windows):
        """yabai answering ``query --windows`` with *windows* (the one client every
        yabai message goes through -- backend.core.desktop_truth)."""
        from backend.core import desktop_truth as dt

        async def ask(*args, timeout=None):
            assert args == ("query", "--windows")
            return dt.YabaiReply(dt.OK, windows, raw=json.dumps(windows).encode())
        monkeypatch.setattr(dt, "yabai_ask", ask)

    @pytest.mark.asyncio
    async def test_is_app_installed(self):
        """Test checking if app is installed (via resolve with no running status check)."""
        library = get_app_library()
        
        # Mock successful spotlight query
        with patch.object(library, '_query_spotlight_async', new_callable=AsyncMock) as mock_query:
            mock_query.return_value = {
                "app_name": "Google Chrome",
                "bundle_name": "Google Chrome.app",
                "path": "/Applications/Google Chrome.app",
                "bundle_id": "com.google.Chrome",
                "confidence": 0.95
            }
            
            result = await library.resolve_app_name_async("Chrome", include_running_status=False)
            
        assert result.found is True

    def test_spotlight_cache_entry_expired(self):
        """Test cache entry expiration."""
        entry = SpotlightCacheEntry(
            app_name="Google Chrome",
            bundle_name="Google Chrome.app",
            path="/Applications/Google Chrome.app",
            bundle_id="com.google.Chrome",
            created_at=datetime.now() - timedelta(seconds=3601)  # 1 second over TTL
        )
        assert entry.is_expired(3600) is True

    def test_spotlight_cache_entry_not_expired(self):
        """Test cache entry not expiration."""
        entry = SpotlightCacheEntry(
            app_name="Google Chrome",
            bundle_name="Google Chrome.app",
            path="/Applications/Google Chrome.app",
            bundle_id="com.google.Chrome",
            created_at=datetime.now() - timedelta(seconds=3599)  # 1 second under TTL
        )
        assert entry.is_expired(3600) is False