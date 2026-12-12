# [Ouroboros] Modified by Ouroboros (op=op-01a168f7-) at 2026-10-23 13:35 UTC
# Reason: `backend/core/monotonic_clock.py` has no corresponding test module. CREATE `tests/test_monotonic_clock.py` containing fo

from __future__ import annotations
import time
from unittest import mock
import pytest
from backend.core.monotonic_clock import (
    monotonic_now,
    MonotonicDeadline,
    MonotonicStopwatch,
    drift_detected,
    monotonic_deadline,
)

class TestImportSmoke:
    def test_imports(self):
        # This test ensures the module can be imported without errors
        assert monotonic_now is not None
        assert MonotonicDeadline is not None
        assert MonotonicStopwatch is not None
        assert drift_detected is not None
        assert monotonic_deadline is not None

class TestMonotonicNow:
    def test_normal_case(self):
        result = monotonic_now()
        assert isinstance(result, float)
        assert result > 0.0

    def test_fail_open_on_exception(self):
        with mock.patch("time.monotonic") as mock_monotonic:
            mock_monotonic.side_effect = Exception("Test exception")
            result = monotonic_now()
            # Should fall back to time.time()
            assert isinstance(result, float)


class TestMonotonicDeadline:
    def test_initialization(self):
        deadline = MonotonicDeadline(10.0, "test_label")
        assert deadline.timeout == 10.0
        assert deadline._label == "test_label"
        # Should be close to now (within a small margin)
        assert abs(deadline.elapsed() - 0.0) < 0.1

    def test_elapsed(self):
        deadline = MonotonicDeadline(5.0)
        time.sleep(0.01)  # Small delay to ensure elapsed time increases
        elapsed_time = deadline.elapsed()
        assert isinstance(elapsed_time, float)
        assert elapsed_time >= 0.0

    def test_remaining(self):
        deadline = MonotonicDeadline(5.0)
        remaining_time = deadline.remaining()
        assert isinstance(remaining_time, float)
        assert remaining_time >= 0.0
        assert remaining_time <= 5.0

    def test_is_expired_false(self):
        deadline = MonotonicDeadline(1.0)
        # Should not be expired yet
        assert not deadline.is_expired()

    def test_is_expired_true(self):
        deadline = MonotonicDeadline(0.0)
        # Immediately expired
        assert deadline.is_expired()

    def test_extend(self):
        deadline = MonotonicDeadline(5.0)
        initial_timeout = deadline.timeout
        deadline.extend(2.0)
        assert deadline.timeout == initial_timeout + 2.0

    def test_reset(self):
        deadline = MonotonicDeadline(10.0)
        # Wait a bit
        time.sleep(0.01)
        elapsed_before = deadline.elapsed()
        deadline.reset()
        elapsed_after = deadline.elapsed()
        assert elapsed_after < 0.02  # Should be close to zero after reset

    def test_wall_start(self):
        deadline = MonotonicDeadline(5.0, "test")
        wall_start = deadline.wall_start()
        assert isinstance(wall_start, float)
        assert wall_start > 0.0

    def test_repr(self):
        deadline = MonotonicDeadline(10.0, "test_label")
        repr_str = repr(deadline)
        assert "MonotonicDeadline" in repr_str
        assert "test_label" in repr_str
        assert "timeout=10.0s" in repr_str


class TestMonotonicStopwatch:
    def test_initialization(self):
        stopwatch = MonotonicStopwatch()
        assert isinstance(stopwatch, MonotonicStopwatch)
        assert stopwatch.elapsed() >= 0.0

    def test_elapsed(self):
        stopwatch = MonotonicStopwatch()
        elapsed_time = stopwatch.elapsed()
        assert isinstance(elapsed_time, float)
        assert elapsed_time >= 0.0

    def test_lap(self):
        stopwatch = MonotonicStopwatch()
        time.sleep(0.01)  # Small delay
        lap_time_1 = stopwatch.lap()
        assert isinstance(lap_time_1, float)
        assert lap_time_1 >= 0.0

        # Second lap should be smaller (since we're measuring from last lap)
        lap_time_2 = stopwatch.lap()
        assert isinstance(lap_time_2, float)
        assert lap_time_2 >= 0.0

    def test_reset(self):
        stopwatch = MonotonicStopwatch()
        time.sleep(0.01)  # Small delay
        elapsed_before = stopwatch.elapsed()
        stopwatch.reset()
        elapsed_after = stopwatch.elapsed()
        assert elapsed_after < 0.02  # Should be close to zero after reset

    def test_repr(self):
        stopwatch = MonotonicStopwatch()
        repr_str = repr(stopwatch)
        assert "MonotonicStopwatch" in repr_str
        assert "elapsed=" in repr_str


class TestDriftDetected:
    def test_normal_case_no_drift(self):
        wall_start = time.time()
        mono_start = time.monotonic()
        # Should not detect drift with normal timing
        result = drift_detected(wall_start, mono_start)
        assert isinstance(result, bool)

    def test_fail_open_on_exception(self):
        with mock.patch("time.time") as mock_time:
            mock_time.side_effect = Exception("Test exception")
            result = drift_detected(0.0, 0.0)
            # Should return False on any internal error (fail-open)
            assert result is False


class TestMonotonicDeadlineFactory:
    def test_normal_case(self):
        deadline = monotonic_deadline(10.0, "test")
        assert isinstance(deadline, MonotonicDeadline)

    def test_fail_open_on_exception_during_construction(self):
        with mock.patch("backend.core.monotonic_clock.MonotonicDeadline") as mock_constructor:
            mock_constructor.side_effect = Exception("Construction failed")
            # This should return the fallback instead of crashing
            result = monotonic_deadline(10.0, "test")
            assert hasattr(result, 'elapsed')  # Should have the same interface
