"""Tests for ClaudeProvider prompt-cache telemetry (Phase 3a).

Covers:
    * :meth:`ClaudeProvider._record_cache_observation` — cumulative
      telemetry (hits/misses/tokens/$ saved).
    * :meth:`ClaudeProvider.get_cache_stats` — snapshot surface used
      by GovernedLoopService diagnostics.

How a prompt is marked for the cache is no longer the provider's: its
prompts declare their stable tiers (core.prompt_layout) and the one client
marks them by the shared rule (claude_lane_transport.cache_marked) --
tests/governance/test_ov_cache_layout.py. The provider's own block builder
and its two switches (JARVIS_CLAUDE_PROMPT_CACHE_ENABLED / _MIN_CHARS) were
removed with it: the builder's output was str()-ed into a repr downstream,
so nothing it marked was ever cached (prefix audit, 2026-11-24).

No Anthropic API is ever called.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Iterator

import pytest

from backend.core.ouroboros.governance.providers import (
    ClaudeProvider,
    _CLAUDE_INPUT_COST_PER_M,
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


_CACHE_ENV_VARS = (
    "JARVIS_CLAUDE_PROMPT_CACHE_ENABLED",
    "JARVIS_CLAUDE_PROMPT_CACHE_MIN_CHARS",
)


@pytest.fixture(autouse=True)
def _clean_cache_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Strip cache-related env vars so each test starts from defaults."""
    for key in _CACHE_ENV_VARS:
        monkeypatch.delenv(key, raising=False)
    yield


def _make_provider(**overrides: Any) -> ClaudeProvider:
    """Build a ClaudeProvider with safe dummy args for unit tests."""
    kwargs: Dict[str, Any] = {"api_key": "test-key-not-used"}
    kwargs.update(overrides)
    return ClaudeProvider(**kwargs)


class TestRecordCacheObservation:
    def test_hit_increments_hit_counters(self) -> None:
        p = _make_provider()
        p._record_cache_observation(input_tokens=1000, cached_tokens=600)
        stats = p._cache_stats
        assert stats["total_calls"] == 1
        assert stats["hits"] == 1
        assert stats["misses"] == 0
        assert stats["cached_tokens"] == 600
        assert stats["uncached_tokens"] == 400
        assert stats["usd_saved"] > 0

    def test_miss_increments_miss_counter(self) -> None:
        p = _make_provider()
        p._record_cache_observation(input_tokens=500, cached_tokens=0)
        stats = p._cache_stats
        assert stats["total_calls"] == 1
        assert stats["hits"] == 0
        assert stats["misses"] == 1
        assert stats["cached_tokens"] == 0
        assert stats["uncached_tokens"] == 500
        assert stats["usd_saved"] == 0.0

    def test_usd_saved_matches_formula(self) -> None:
        p = _make_provider()
        cached = 100_000  # 100K tokens
        p._record_cache_observation(input_tokens=cached, cached_tokens=cached)
        # Formula: (cached / 1M) × (3.00 - 0.30) = 0.1 × 2.70 = 0.27
        expected = (cached / 1_000_000) * (_CLAUDE_INPUT_COST_PER_M - 0.30)
        assert p._cache_stats["usd_saved"] == pytest.approx(expected)

    def test_stats_accumulate_across_calls(self) -> None:
        p = _make_provider()
        p._record_cache_observation(input_tokens=1000, cached_tokens=400)
        p._record_cache_observation(input_tokens=2000, cached_tokens=1500)
        p._record_cache_observation(input_tokens=500, cached_tokens=0)  # miss
        stats = p._cache_stats
        assert stats["total_calls"] == 3
        assert stats["hits"] == 2
        assert stats["misses"] == 1
        assert stats["cached_tokens"] == 1900
        assert stats["uncached_tokens"] == 1600  # 600 + 500 + 500

    def test_cached_exceeding_input_is_clamped(self) -> None:
        """Defensive: if API returns cached>input (shouldn't happen), clamp."""
        p = _make_provider()
        p._record_cache_observation(input_tokens=100, cached_tokens=999)
        stats = p._cache_stats
        # Clamped to input_tokens — never negative uncached.
        assert stats["cached_tokens"] == 100
        assert stats["uncached_tokens"] == 0

    def test_non_numeric_args_are_swallowed(self) -> None:
        p = _make_provider()
        # type: ignore[arg-type] — deliberately wrong type
        p._record_cache_observation(input_tokens="nope", cached_tokens=None)  # type: ignore[arg-type]
        # No crash; no stats moved.
        assert p._cache_stats["total_calls"] == 0

    def test_none_inputs_treated_as_zero(self) -> None:
        p = _make_provider()
        p._record_cache_observation(input_tokens=0, cached_tokens=0)
        assert p._cache_stats["total_calls"] == 1
        assert p._cache_stats["misses"] == 1


# ---------------------------------------------------------------------------
# get_cache_stats
# ---------------------------------------------------------------------------


class TestGetCacheStats:
    def test_initial_snapshot_shape(self) -> None:
        p = _make_provider()
        stats = p.get_cache_stats()
        expected_keys = {
            "hits", "misses", "total_calls",
            "cached_tokens", "uncached_tokens",
            "usd_saved", "enabled", "lifetime_s",
            "hit_rate", "cache_coverage",
        }
        assert expected_keys.issubset(stats.keys())

    def test_initial_hit_rate_is_zero(self) -> None:
        p = _make_provider()
        stats = p.get_cache_stats()
        assert stats["hit_rate"] == 0.0
        assert stats["cache_coverage"] == 0.0

    def test_hit_rate_computed_correctly(self) -> None:
        p = _make_provider()
        p._record_cache_observation(1000, 500)  # hit
        p._record_cache_observation(1000, 500)  # hit
        p._record_cache_observation(1000, 0)    # miss
        stats = p.get_cache_stats()
        assert stats["hit_rate"] == pytest.approx(2 / 3)

    def test_cache_coverage_computed_correctly(self) -> None:
        p = _make_provider()
        p._record_cache_observation(1000, 600)
        p._record_cache_observation(1000, 400)
        stats = p.get_cache_stats()
        # 1000 cached of 2000 total input = 0.5
        assert stats["cache_coverage"] == pytest.approx(0.5)

    def test_snapshot_is_defensive_copy(self) -> None:
        """Callers must not be able to mutate the live counter dict."""
        p = _make_provider()
        p._record_cache_observation(1000, 500)
        snap = p.get_cache_stats()
        snap["hits"] = 9999  # try to poison the live dict
        fresh = p.get_cache_stats()
        assert fresh["hits"] == 1

    def test_enabled_and_lifetime_reflect_the_policy(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from backend.core import claude_lane_transport as clt
        monkeypatch.setattr(clt, "cache_lifetime_s", lambda: 0.0)
        p = _make_provider()
        stats = p.get_cache_stats()
        assert stats["enabled"] is False and stats["lifetime_s"] == 0.0


# ---------------------------------------------------------------------------
# Provider __init__ wiring
# ---------------------------------------------------------------------------


class TestInitWiring:
    def test_the_provider_has_no_cache_switch_of_its_own(self) -> None:
        p = _make_provider()
        assert not hasattr(p, "_prompt_cache_enabled") and not hasattr(p, "_prompt_cache_min_chars")

    def test_stats_initialized_zero(self) -> None:
        p = _make_provider()
        stats = p._cache_stats
        for counter in ("hits", "misses", "total_calls", "cached_tokens",
                        "uncached_tokens"):
            assert stats[counter] == 0
        assert stats["usd_saved"] == 0.0
