"""The frame ring, v6: one clock for every time of a frame, and statistics a ring stream really has.

Against the capture extension built from this tree. Nothing is captured:
rings are written by ``RingWriter`` (the stream's own commit).
"""
from __future__ import annotations

import ctypes
import importlib
import itertools
import os
import sys
import time

import numpy as np
import pytest

from tests import native_products

pytestmark = pytest.mark.native("fast-capture-stream")

_SEQ = itertools.count()
W, H = 32, 16
#: Two readings of one clock taken one after the other may round differently.
ROUNDING_NS = 1_000


def ext():
    native_products.product("fast-capture-stream")
    return importlib.import_module("backend.native_extensions.fast_capture_stream")


def px(value):
    return np.full((H, W, 4), value, dtype=np.uint8)


@pytest.fixture
def ring():
    made = []

    def make():
        name = f"/jfb6.{os.getpid()}.{next(_SEQ)}"
        writer = ext().RingWriter(name)
        made.append(writer)
        assert writer.open(W, H, 4), writer.last_error
        reader = ext().RingReader(name)
        assert reader.open(), reader.last_error
        return writer, reader
    yield make
    for writer in made:
        writer.close()


# ------------------------------------------------------------------ one clock
def test_the_layout_is_v6_and_a_slots_display_time_is_in_nanoseconds():
    layout = ext().ring_layout()
    assert layout["version"] == 6
    slot = layout["slot_offsets"]
    assert "display_time_ns" in slot and "display_time" not in slot
    assert slot["display_time_ns"] == slot["capture_ns"] + 8


def test_the_rings_clock_is_the_clock_python_reads():
    """Stage times taken in Python and times stamped natively subtract."""
    for _ in range(50):
        before = time.monotonic_ns()
        ring_now = ext().ring_clock_ns()
        after = time.monotonic_ns()
        assert before - ROUNDING_NS <= ring_now <= after + ROUNDING_NS


@pytest.mark.skipif(sys.platform != "darwin", reason="mach absolute time is macOS's host clock")
def test_a_host_time_is_put_on_the_rings_clock():
    """What ScreenCaptureKit stamps a frame's display with, converted, is on the ring's clock."""
    libc = ctypes.CDLL(None)
    libc.mach_absolute_time.restype = ctypes.c_uint64
    for _ in range(50):
        before = ext().ring_clock_ns()
        converted = ext().host_time_ns(libc.mach_absolute_time())
        after = ext().ring_clock_ns()
        assert before - ROUNDING_NS <= converted <= after + ROUNDING_NS


@pytest.mark.skipif(sys.platform != "darwin", reason="mach absolute time is macOS's host clock")
def test_a_native_host_time_lies_between_two_python_readings_exactly():
    """Clock identity (operator lock 4): a mach absolute time read natively and converted with
    the host's timebase is ON the clock ``time.monotonic_ns()`` reads -- between a reading
    before and a reading after, with no allowance at all."""
    libc = ctypes.CDLL(None)
    libc.mach_absolute_time.restype = ctypes.c_uint64
    host_time_ns = ext().host_time_ns
    for _ in range(20_000):
        py_t0 = time.monotonic_ns()
        native_ns = host_time_ns(libc.mach_absolute_time())
        py_t1 = time.monotonic_ns()
        assert py_t0 <= native_ns <= py_t1


def test_a_host_time_that_was_not_given_stays_not_given():
    assert ext().host_time_ns(0) == 0


def test_a_frame_carries_when_it_was_displayed_beside_when_it_arrived(ring):
    writer, reader = ring()
    writer.write(px(1), 1_000, status=0, dirty=[(0, 0, 4, 4)], display_time_ns=400)
    _frame, info = reader.read_latest(0)
    assert (info["capture_ns"], info["display_time_ns"]) == (1_000, 400)
    change = reader.changes_since(0)["changes"][0]
    assert (change["capture_ns"], change["display_time_ns"]) == (1_000, 400)


# ------------------------------------------------------------------ a picture taken because it was asked for
def test_a_picture_on_request_says_when_it_was_asked_for_and_when_it_came_and_is_no_change(ring):
    """Whatever the source said of it: its display time is the asking, and it is content nobody waits for."""
    writer, reader = ring()
    writer.write(px(1), 1_000, status=0, dirty=[(0, 0, 4, 4)], display_time_ns=900)
    _frame, first = reader.read_latest(0)
    writer.write(px(2), 5_000, status=1, display_time_ns=4_900, asked_ns=3_000)
    frame, info = reader.read_latest(0)
    assert (info["display_time_ns"], info["capture_ns"]) == (3_000, 5_000) and frame[0, 0, 0] == 2
    assert info["counter"] == first["counter"] + 1 and info["content_seq"] == first["content_seq"]
    assert info["status"] == 0                                 # complete: a whole picture, whatever came with it


def test_a_rings_first_picture_is_new_even_on_request(ring):
    writer, reader = ring()
    writer.write(px(2), 5_000, status=1, asked_ns=3_000)       # (a source calls an unchanged screen idle)
    _frame, info = reader.read_latest(0)
    assert info["status"] == 0
    assert info["content_seq"] == 1 and info["display_time_ns"] == 3_000
    writer.write(px(3), 9_000, asked_ns=8_000)                 # nothing said of it: it is still said to be whole
    _frame, info = reader.read_latest(0)
    assert info["status_given"] is True and info["content_seq"] == 1


# ------------------------------------------------------------------ what a ring stream's statistics are
def test_a_writer_counts_what_it_committed_and_how_long_each_frame_took(ring):
    writer, _reader = ring()
    assert writer.deliveries() == {"committed": 0, "timed": 0, "early": 0, "latency_sum_ns": 0,
                                   "latency_min_ns": 0, "latency_max_ns": 0}
    writer.write(px(1), 1_000, status=0, dirty=[(0, 0, 4, 4)], display_time_ns=400)
    writer.write(px(2), 2_000, status=0, dirty=[(0, 0, 4, 4)], display_time_ns=1_900)
    said = writer.deliveries()
    assert (said["committed"], said["timed"]) == (2, 2)
    assert (said["latency_sum_ns"], said["latency_min_ns"], said["latency_max_ns"]) == (700, 100, 600)
    assert said["early"] == 0


def test_a_frame_that_does_not_say_when_it_was_displayed_is_counted_but_not_timed(ring):
    writer, _reader = ring()
    writer.write(px(1), 1_000, status=0, dirty=[(0, 0, 4, 4)])
    said = writer.deliveries()
    assert (said["committed"], said["timed"], said["latency_sum_ns"]) == (1, 0, 0)


def test_a_frame_that_arrived_before_its_display_time_is_early_and_its_latency_negative(ring):
    """The source stamps the refresh a frame is shown at: it can arrive first. Never clamped to 0."""
    writer, _reader = ring()
    writer.write(px(1), 100, status=0, dirty=[(0, 0, 4, 4)], display_time_ns=400)
    writer.write(px(2), 1_000, status=0, dirty=[(0, 0, 4, 4)], display_time_ns=900)
    said = writer.deliveries()
    assert (said["timed"], said["early"]) == (2, 1)
    assert (said["latency_sum_ns"], said["latency_min_ns"], said["latency_max_ns"]) == (-200, -300, 100)


def test_a_streams_statistics_say_how_many_frames_were_early():
    stats = ext().CaptureStream(0, ext().StreamConfig()).get_stats()
    assert stats.early_frames == 0 and stats.total_frames == 0


# ------------------------------------------------------------------ a ring's first picture
def test_a_rings_first_complete_frame_is_a_new_picture_whatever_the_source_said_changed(ring):
    """Live 2026-12-11: the first frame of a stream can say that no region changed (nothing came
    before it). It was taken for a heartbeat, so a stream that skips idle frames wrote nothing,
    and a window that does not change never had a picture."""
    writer, reader = ring()
    changed = ext().ring_layout()["flags"]["picture_changed"]
    writer.write(px(1), 1, status=0, dirty=[])
    assert reader.content_seq() == 1
    assert reader.changes_since(0)["changes"][0]["flags"] & changed
    writer.write(px(1), 2, status=0, dirty=[])                       # the same again: a heartbeat
    assert reader.content_seq() == 1 and reader.counter() == 2
    assert not reader.changes_since(1)["changes"][0]["flags"] & changed


def test_a_delivery_that_is_not_complete_is_never_a_rings_first_picture(ring):
    writer, reader = ring()
    writer.write(px(0), 1, status=1, dirty=[])                       # 1: the source's "idle" (0 is complete)
    assert reader.content_seq() == 0
    writer.write(px(1), 2, status=0, dirty=[])                       # the first complete one is
    assert reader.content_seq() == 1
