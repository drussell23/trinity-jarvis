"""loop_sentinel.worst_stall_ms_since: the longest single window the loop was away, one still open included."""
from __future__ import annotations

import time

import pytest

from backend.hud import loop_sentinel as ls


@pytest.fixture
def sentinel(monkeypatch):
    made = ls.LoopSentinel()
    monkeypatch.setattr(ls, "_SENTINEL", made)
    monkeypatch.setenv("JARVIS_LOOP_SENTINEL_INTERVAL_S", "0.25")
    return made


def _stall(started, lag):
    return ls.Stall(started_at=started, lag_s=lag)


def test_no_sentinel_or_one_that_never_ticked_is_no_evidence(monkeypatch, sentinel):
    assert ls.worst_stall_ms_since(0.0) == 0.0                         # watching has not begun
    monkeypatch.setattr(ls, "_SENTINEL", None)
    assert ls.worst_stall_ms_since(0.0) == 0.0


def test_a_loop_that_just_ticked_is_not_away(sentinel):
    sentinel._last_tick = time.monotonic()
    assert ls.worst_stall_ms_since(time.monotonic() - 60.0) == 0.0     # under the probe's own sleep: nothing


def test_a_window_still_open_is_seen_while_it_lasts(sentinel):
    now = time.monotonic()
    sentinel._last_tick = now - 2.25                                   # 2 s past the probe's 0.25 s sleep
    assert ls.worst_stall_ms_since(now - 60.0) == pytest.approx(2000.0, abs=50.0)


def test_only_the_part_of_an_open_window_since_the_start_counts(sentinel):
    now = time.monotonic()
    sentinel._last_tick = now - 10.0
    assert ls.worst_stall_ms_since(now - 1.25) == pytest.approx(1000.0, abs=50.0)


def test_the_longest_ended_window_is_told_not_their_sum(sentinel):
    now = time.monotonic()
    sentinel._last_tick = now
    sentinel._health.recent = [_stall(now - 30.0, 0.4), _stall(now - 20.0, 1.5), _stall(now - 10.0, 0.9)]
    assert ls.worst_stall_ms_since(now - 60.0) == pytest.approx(1500.0)
    assert ls.stalled_ms_since(now - 60.0) == pytest.approx(2800.0)    # the other question: all of them, added


def test_a_window_that_ended_before_the_start_is_not_counted(sentinel):
    now = time.monotonic()
    sentinel._last_tick = now
    sentinel._health.recent = [_stall(now - 30.0, 5.0), _stall(now - 4.0, 0.6)]
    assert ls.worst_stall_ms_since(now - 20.0) == pytest.approx(600.0)
    assert ls.worst_stall_ms_since(now - 25.0) == pytest.approx(600.0)   # ended exactly at the start: before it
    assert ls.worst_stall_ms_since(now - 25.5) == pytest.approx(5000.0)  # still going at the start


def test_it_never_raises(sentinel):
    sentinel._last_tick = time.monotonic()
    sentinel._health = None
    assert ls.worst_stall_ms_since(0.0) == 0.0
