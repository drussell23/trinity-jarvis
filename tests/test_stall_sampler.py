# [Ouroboros] Modified by Ouroboros (op=op-01a16dfa-) at 2026-10-24 12:57 UTC
# Reason: `backend/hud/stall_sampler.py` has no corresponding test module. CREATE `tests/test_stall_sampler.py` containing focused

from __future__ import annotations
import logging
import os
import threading
import time
from unittest.mock import patch, MagicMock

test_dir = os.path.dirname(os.path.abspath(__file__))

# Import the module under test
from backend.hud.stall_sampler import (
    _enabled,
    _f,
    trigger_s,
    min_gap_s,
    max_dumps,
    StallSampler,
    get_stall_sampler,
    reset_stall_sampler,
)

class TestStallSampler:
    def test_enabled_default_true(self):
        """Test that _enabled returns True by default."""
        assert _enabled() is True

    def test_enabled_false_when_env_set(self):
        """Test that _enabled returns False when env var is set to false."""
        with patch.dict(os.environ, {"JARVIS_STALL_SAMPLER_ENABLED": "false"}):
            assert _enabled() is False

    def test_enabled_true_when_env_set_to_true(self):
        """Test that _enabled returns True when env var is set to true."""
        with patch.dict(os.environ, {"JARVIS_STALL_SAMPLER_ENABLED": "true"}):
            assert _enabled() is True

    def test_f_default_value(self):
        """Test default value for _f function."""
        with patch.dict(os.environ, {}, clear=True):  # Clear env
            assert _f("NONEXISTENT", 5.0, 1.0) == 5.0

    def test_f_with_env_value(self):
        """Test that _f returns the env value."""
        with patch.dict(os.environ, {"TEST_VAR": "3.5"}):
            assert _f("TEST_VAR", 5.0, 1.0) == 3.5

    def test_f_clamped_to_minimum(self):
        """Test that _f clamps values to minimum."""
        with patch.dict(os.environ, {"TEST_VAR": "0.5"}):
            assert _f("TEST_VAR", 5.0, 1.0) == 1.0

    def test_f_invalid_env_value_returns_default(self):
        """Test that _f returns default for invalid env values."""
        with patch.dict(os.environ, {"TEST_VAR": "invalid"}):
            assert _f("TEST_VAR", 5.0, 1.0) == 5.0

    def test_trigger_s_default(self):
        """Test default trigger_s value."""
        with patch("backend.hud.loop_sentinel.probe_interval_s") as mock_probe:
            with patch("backend.hud.loop_sentinel.stall_threshold_s") as mock_stall:
                mock_probe.return_value = 0.5
                mock_stall.return_value = 0.5
                assert trigger_s() == 1.0

    def test_trigger_s_with_env_override(self):
        """Test trigger_s with env override."""
        with patch.dict(os.environ, {"JARVIS_STALL_SAMPLER_TRIGGER_S": "2.0"}):
            assert trigger_s() == 2.0

    def test_min_gap_s_default(self):
        """Test default min_gap_s value."""
        with patch.dict(os.environ, {}, clear=True):  # Clear env
            assert min_gap_s() == 10.0

    def test_min_gap_s_with_env_override(self):
        """Test min_gap_s with env override."""
        with patch.dict(os.environ, {"JARVIS_STALL_SAMPLER_MIN_GAP_S": "5.0"}):
            assert min_gap_s() == 5.0

    def test_max_dumps_default(self):
        """Test default max_dumps value."""
        with patch.dict(os.environ, {}, clear=True):  # Clear env
            assert max_dumps() == 8

    def test_max_dumps_with_env_override(self):
        """Test max_dumps with env override."""
        with patch.dict(os.environ, {"JARVIS_STALL_SAMPLER_MAX_DUMPS": "15.0"}):
            assert max_dumps() == 15

    def test_stall_sampler_start_stop(self):
        """Test StallSampler start and stop methods."""
        sampler = StallSampler()
        assert sampler.start() is True
        # Stop the sampler
        sampler.stop()

    def test_stall_sampler_stats(self):
        """Test StallSampler stats method."""
        sampler = StallSampler()
        stats = sampler.stats()
        assert "schema_version" in stats
        assert "enabled" in stats
        assert "running" in stats
        assert "dumps" in stats
        assert "max_dumps" in stats
        assert "trigger_s" in stats

    def test_get_stall_sampler_singleton(self):
        """Test that get_stall_sampler returns the same instance."""
        sampler1 = get_stall_sampler()
        sampler2 = get_stall_sampler()
        assert sampler1 is sampler2

    def test_reset_stall_sampler(self):
        """Test reset_stall_sampler resets the global sampler."""
        sampler1 = get_stall_sampler()
        reset_stall_sampler()
        sampler2 = get_stall_sampler()
        # After reset, we should have a new instance
        assert sampler1 is not sampler2

    def test_heartbeat_with_no_sentinel(self):
        """Test _heartbeat when sentinel is None."""
        with patch("backend.hud.loop_sentinel._SENTINEL", None):
            sampler = StallSampler()
            assert sampler._heartbeat() == 0.0


    def test_heartbeat_with_valid_sentinel(self):
        """Test _heartbeat with valid sentinel and last_tick."""
        mock_sentinel = MagicMock()
        mock_sentinel._last_tick = 123.45
        with patch("backend.hud.loop_sentinel._SENTINEL", mock_sentinel):
            sampler = StallSampler()
            assert sampler._heartbeat() == 123.45
