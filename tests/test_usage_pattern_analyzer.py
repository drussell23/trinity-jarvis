# [Ouroboros] Modified by Ouroboros (op=op-01a162b8-) at 2026-10-22 08:29 UTC
# Reason: `backend/core/usage_pattern_analyzer.py` has no corresponding test module. CREATE `tests/test_usage_pattern_analyzer.py`

from __future__ import annotations
import asyncio
import logging
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

# Import the module under test
from backend.core.usage_pattern_analyzer import UsagePatternAnalyzer, get_usage_pattern_analyzer


class MockAsyncSQLite:
    def __init__(self):
        self.connect = AsyncMock()
        self.cursor = AsyncMock()
        self.connect.return_value.__aenter__.return_value = self.cursor
        self.cursor.fetchall.return_value = []


class MockDBRow:
    def __init__(self, created_at: str, deleted_at: str, runtime_hours: float, components: str, metadata: str):
        self.created_at = created_at
        self.deleted_at = deleted_at
        self.runtime_hours = runtime_hours
        self.components = components
        self.metadata = metadata


class MockDBSession:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.exists = True
        self.rows = []

    def set_rows(self, rows):
        self.rows = rows

    async def query_sessions(self):
        # Simulate DB query returning mock data
        return self.rows


def test_import_smoke() -> None:
    """Test that the module can be imported and basic class is accessible."""
    assert UsagePatternAnalyzer is not None
    assert get_usage_pattern_analyzer is not None


def test_init_default_path() -> None:
    """Test that UsagePatternAnalyzer initializes with default DB path."""
    analyzer = UsagePatternAnalyzer()
    from backend.core.state_dirs import get as _state_dirs
    expected_path = _state_dirs().data_dir / "learning" / "cost_tracking.db"  # under the data folder
    assert analyzer._db_path == expected_path


def test_init_custom_path() -> None:
    """Test that UsagePatternAnalyzer accepts custom DB path."""
    custom_path = Path("/custom/path/cost_tracking.db")
    analyzer = UsagePatternAnalyzer(db_path=custom_path)
    assert analyzer._db_path == custom_path


def test_init_cache_settings() -> None:
    """Test that cache settings are initialized from environment."""
    with patch.dict(os.environ, {"JARVIS_USAGE_LOOKBACK_DAYS": "60", "JARVIS_USAGE_CACHE_TTL_S": "1200"}):
        analyzer = UsagePatternAnalyzer()
        assert analyzer._lookback_days == 60
        assert analyzer._cache_ttl_s == 1200.0


class TestUsagePatternAnalyzer:
    @pytest.fixture(autouse=True)
    def setup_method(self):
        # Reset singleton instance
        import backend.core.usage_pattern_analyzer as upa_module
        upa_module._instance = None

    @pytest.mark.asyncio
    async def test_ensure_fresh_refreshes_cache(self):
        """Test that _ensure_fresh refreshes cache when stale."""
        analyzer = UsagePatternAnalyzer()
        analyzer._last_refresh = 0
        analyzer._cache_ttl_s = 1.0
        
        # Mock the refresh method
        with patch.object(analyzer, '_refresh_cache') as mock_refresh:
            await analyzer._ensure_fresh()
            mock_refresh.assert_called_once()

    @pytest.mark.asyncio
    async def test_ensure_fresh_no_refresh_when_fresh(self):
        """Test that _ensure_fresh does not refresh cache when fresh."""
        analyzer = UsagePatternAnalyzer()
        analyzer._last_refresh = time.monotonic()
        analyzer._cache_ttl_s = 1000.0
        
        # Mock the refresh method
        with patch.object(analyzer, '_refresh_cache') as mock_refresh:
            await analyzer._ensure_fresh()
            mock_refresh.assert_not_called()

    @pytest.mark.asyncio
    async def test_empty_cache(self):
        """Test _empty_cache returns default values."""
        analyzer = UsagePatternAnalyzer()
        cache = analyzer._empty_cache()
        
        assert len(cache["hourly_histogram"]) == 24
        assert cache["avg_daily_sessions"] == 2.0
        assert cache["avg_session_duration_hours"] == 1.0
        assert cache["avg_daily_vm_hours"] == 2.0
        assert cache["false_alarm_rate"] == 0.0
        assert cache["total_sessions"] == 0
        assert cache["num_days"] == 0
        assert cache["lookback_days"] == 30

    @pytest.mark.asyncio
    async def test_get_hourly_histogram_empty_db(self):
        """Test get_hourly_histogram with empty DB returns default values."""
        analyzer = UsagePatternAnalyzer()
        
        # Mock _ensure_fresh to avoid real DB access
        with patch.object(analyzer, '_ensure_fresh'):
            result = await analyzer.get_hourly_histogram()
            assert len(result) == 24
            assert all(x == 0.5 for x in result)

    @pytest.mark.asyncio
    async def test_get_avg_daily_sessions_empty_db(self):
        """Test get_avg_daily_sessions with empty DB returns default values."""
        analyzer = UsagePatternAnalyzer()
        
        # Mock _ensure_fresh to avoid real DB access
        with patch.object(analyzer, '_ensure_fresh'):
            result = await analyzer.get_avg_daily_sessions()
            assert result == 2.0

    @pytest.mark.asyncio
    async def test_get_avg_session_duration_hours_empty_db(self):
        """Test get_avg_session_duration_hours with empty DB returns default values."""
        analyzer = UsagePatternAnalyzer()
        
        # Mock _ensure_fresh to avoid real DB access
        with patch.object(analyzer, '_ensure_fresh'):
            result = await analyzer.get_avg_session_duration_hours()
            assert result == 1.0

    @pytest.mark.asyncio
    async def test_get_avg_daily_vm_hours_empty_db(self):
        """Test get_avg_daily_vm_hours with empty DB returns default values."""
        analyzer = UsagePatternAnalyzer()
        
        # Mock _ensure_fresh to avoid real DB access
        with patch.object(analyzer, '_ensure_fresh'):
            result = await analyzer.get_avg_daily_vm_hours()
            assert result == 2.0

    @pytest.mark.asyncio
    async def test_get_false_alarm_rate_empty_db(self):
        """Test get_false_alarm_rate with empty DB returns default values."""
        analyzer = UsagePatternAnalyzer()
        
        # Mock _ensure_fresh to avoid real DB access
        with patch.object(analyzer, '_ensure_fresh'):
            result = await analyzer.get_false_alarm_rate()
            assert result == 0.0

    @pytest.mark.asyncio
    async def test_get_time_of_day_factor_default(self):
        """Test get_time_of_day_factor returns 0.5 for invalid hour."""
        analyzer = UsagePatternAnalyzer()
        
        with patch.object(analyzer, '_ensure_fresh'):
            # Test with invalid hour
            result = await analyzer.get_time_of_day_factor(-1)
            assert result == 0.5
            
            result = await analyzer.get_time_of_day_factor(24)
            assert result == 0.5

    @pytest.mark.asyncio
    async def test_get_time_of_day_factor_valid_hour(self):
        """Test get_time_of_day_factor with valid hour."""
        analyzer = UsagePatternAnalyzer()
        
        # Mock _ensure_fresh to avoid real DB access
        with patch.object(analyzer, '_ensure_fresh'):
            # Test that it returns a value from hourly_histogram
            result = await analyzer.get_time_of_day_factor(0)
            assert isinstance(result, float)

    @pytest.mark.asyncio
    async def test_get_dynamic_idle_timeout_minutes_empty_cache(self):
        """Test get_dynamic_idle_timeout_minutes with empty cache."""
        analyzer = UsagePatternAnalyzer()
        
        # Mock _ensure_fresh to avoid real DB access
        with patch.object(analyzer, '_ensure_fresh'):
            result = await analyzer.get_dynamic_idle_timeout_minutes()
            assert isinstance(result, float)
            assert 3.0 <= result <= 15.0  # Should be clamped

    @pytest.mark.asyncio
    async def test_get_stats_empty_cache(self):
        """Test get_stats with empty cache."""
        analyzer = UsagePatternAnalyzer()
        
        # Mock _ensure_fresh to avoid real DB access
        with patch.object(analyzer, '_ensure_fresh'):
            result = await analyzer.get_stats()
            assert isinstance(result, dict)
            assert "hourly_histogram" in result
            assert "avg_daily_sessions" in result
            assert "avg_session_duration_hours" in result
            assert "avg_daily_vm_hours" in result
            assert "false_alarm_rate" in result
            assert "total_sessions" in result
            assert "num_days" in result
            assert "lookback_days" in result

    @pytest.mark.asyncio
    async def test_get_usage_pattern_analyzer_singleton(self):
        """Test that get_usage_pattern_analyzer returns the same instance."""
        analyzer1 = get_usage_pattern_analyzer()
        analyzer2 = get_usage_pattern_analyzer()
        assert analyzer1 is analyzer2

