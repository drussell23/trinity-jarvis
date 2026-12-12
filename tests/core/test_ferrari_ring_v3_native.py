"""The frame ring, v3: the stream's lifecycle, its heartbeat, and the one rule for a change.

Against the capture extension built from this tree (native_products). No
screen is captured: the rings are written by ``RingWriter`` -- whose
``write`` puts what the source said through the SAME functions the capture
stream does (``add_dirty``, ``picture_changed`` in shm_frame_bridge.h) --
and read by ``RingReader``.

Header v3 parity: the layout is defined once (the native header); the
extension reports each field's offset (``ring_layout``), and the bytes at
those offsets, read raw here, are what the native reader returns.
"""
from __future__ import annotations

import importlib
import itertools
import math
import mmap
import os
import select
import struct

import numpy as np
import pytest

from tests import native_products

pytestmark = pytest.mark.native("fast-capture-stream")

_SEQ = itertools.count()
W, H = 64, 48


def ext():
    native_products.product("fast-capture-stream")
    return importlib.import_module("backend.native_extensions.fast_capture_stream")


def states():
    return ext().ring_layout()["states"]


@pytest.fixture
def ring():
    made = []

    def make():
        n = f"/jfb3.{os.getpid()}.{next(_SEQ)}"
        writer = ext().RingWriter(n)
        made.append(writer)
        assert writer.open(W, H, 4), writer.last_error
        reader = ext().RingReader(n)
        assert reader.open(), reader.last_error
        return writer, reader, n

    yield make
    for writer in made:
        writer.close()


def pixels(value=7):
    return np.full((H, W, 4), value, dtype=np.uint8)


def woken(reader) -> bool:
    """Is the reader's wake readable now (without waiting)?"""
    return bool(select.select([reader.wake_fd()], [], [], 0)[0])


# -- Header v3: one layout, read the same from both sides ----------------------------------------------

def test_the_layout_is_v3_with_seven_distinct_states():
    layout = ext().ring_layout()
    assert layout["version"] >= 3                      # v4 kept every v3 field (test_window_settle_native)
    assert set(layout["states"]) == {"starting", "active", "inactive", "user_stopped", "permission_denied",
                                     "stopped_error", "stopped"}
    assert len(set(layout["states"].values())) == 7
    off = layout["offsets"]
    fields = [off[k] for k in ("heartbeat_ns", "content_seq", "beat_count", "stream_state", "last_error_code")]
    assert len(set(fields)) == len(fields) and all(0 < f < layout["header_struct_size"] for f in fields)
    assert off["slots"] > max(fields)


def test_the_bytes_at_the_offsets_the_extension_reports_are_what_its_reader_returns(ring):
    import _posixshmem          # read-only: a test looks at the ring's bytes, it never writes them

    writer, reader, n = ring()
    writer.beat(ext().ring_clock_ns())
    writer.write(pixels(), 11, status=0, dirty=[(1, 2, 3, 4), (5, 6, 7, 8)], source_size=(128, 96),
                 content_rect=(0.0, 0.0, 32.0, 24.0), content_scale=0.5, scale_factor=2.0)
    writer.set_state(states()["stopped_error"], -3802)
    _frame, info = reader.read_latest(0, False)
    layout = ext().ring_layout()
    off, slot = layout["offsets"], layout["slot_offsets"]
    fd = _posixshmem.shm_open(n, os.O_RDONLY, 0)
    try:
        with mmap.mmap(fd, layout["header_bytes"], prot=mmap.PROT_READ) as mm:
            def u32(at): return struct.unpack_from("<I", mm, at)[0]
            def i32(at): return struct.unpack_from("<i", mm, at)[0]
            def u64(at): return struct.unpack_from("<Q", mm, at)[0]
            def f32(at): return struct.unpack_from("<f", mm, at)[0]

            assert u32(off["version"]) == ext().ring_layout()["version"]
            assert u32(off["stream_state"]) == reader.stream_state() == states()["stopped_error"]
            assert i32(off["last_error_code"]) == reader.last_error_code() == -3802
            assert u64(off["beat_count"]) == reader.beat_count() == 1
            assert u64(off["heartbeat_ns"]) == reader.heartbeat_ns() > 0
            assert u64(off["content_seq"]) == reader.content_seq() == info["content_seq"] == 1
            meta = off["slots"] + info["slot"] * layout["slot_meta_size"]
            assert (u32(meta + slot["width"]), u32(meta + slot["height"])) == info["size"] == (W, H)
            assert (u32(meta + slot["source_width"]), u32(meta + slot["source_height"])) == info["source_size"] \
                == (128, 96)
            assert f32(meta + slot["content_scale"]) == info["content_scale"] == 0.5
            assert f32(meta + slot["scale_factor"]) == info["scale_factor"] == 2.0
            assert tuple(struct.unpack_from("<4f", mm, meta + slot["content_x"])) == info["content_rect"] \
                == (0.0, 0.0, 32.0, 24.0)
            assert u32(meta + slot["dirty_count"]) == len(info["dirty"]) == 2
            assert struct.unpack_from("<4f", mm, meta + slot["dirty"] + 16) == (5.0, 6.0, 7.0, 8.0)
            assert u32(meta + slot["status"]) == info["status"] == 0
            assert u64(meta + slot["capture_ns"]) == info["capture_ns"] == 11
    finally:
        os.close(fd)


# -- Layer 4: only a region of change is a change ------------------------------------------------------

@pytest.mark.parametrize("regions", [
    [(0, 0, 0, 0)],                                  # no area (measured on a still screen)
    [(10, 10, 0, 5), (10, 10, 5, 0)],                # no width / no height
    [(0, 0, -4, 4)],                                 # negative size
    [(math.nan, 0, 4, 4), (0, 0, math.inf, 4)],      # not finite
    [],                                              # said, and empty
])
def test_a_complete_frame_with_no_region_of_change_is_a_heartbeat_not_a_change(ring, regions):
    writer, reader, _ = ring()
    writer.write(pixels(1), 1)                       # a picture to compare with (it wakes)
    reader.ack_wake()
    seq = reader.content_seq()
    writer.write(pixels(2), 2, status=0, dirty=regions)
    assert reader.content_seq() == seq               # no change counted
    assert not woken(reader)                         # nothing new to wait for
    _frame, info = reader.read_latest(0, False)
    assert info["dirty"] == [] and not info["dirty_overflow"]


def test_a_region_of_change_is_a_change_and_regions_of_no_area_are_dropped(ring):
    writer, reader, _ = ring()
    seq = reader.content_seq()
    writer.write(pixels(), 1, status=0, dirty=[(0, 0, 0, 0), (2, 3, 4, 5), (math.nan, 1, 1, 1)])
    assert reader.content_seq() == seq + 1 and woken(reader)
    _frame, info = reader.read_latest(0, False)
    assert info["dirty"] == [(2.0, 3.0, 4.0, 5.0)]


def test_more_regions_than_fit_is_a_change_throughout(ring):
    writer, reader, _ = ring()
    fit = ext().ring_layout()["max_dirty_rects"]
    seq = reader.content_seq()
    writer.write(pixels(), 1, status=0, dirty=[(i, 0, 1, 1) for i in range(fit + 1)])
    _frame, info = reader.read_latest(0, False)
    assert info["dirty_overflow"] and len(info["dirty"]) == fit
    assert reader.content_seq() == seq + 1


def test_only_a_complete_frame_is_a_change_and_a_frame_unsaid_counts_as_one(ring):
    writer, reader, _ = ring()
    seq = reader.content_seq()
    writer.write(pixels(), 1, status=1, dirty=[(0, 0, 9, 9)])          # idle, whatever its regions
    assert reader.content_seq() == seq
    writer.write(pixels(), 2)                                          # nothing said: a change
    assert reader.content_seq() == seq + 1


# -- Layer 1: the stream's lifecycle, said in the ring -------------------------------------------------

def test_a_new_ring_is_starting_and_the_first_delivery_makes_it_active(ring):
    writer, reader, _ = ring()
    assert reader.stream_state() == states()["starting"] and reader.beat_count() == 0
    writer.beat(ext().ring_clock_ns())
    assert reader.stream_state() == states()["active"] and reader.beat_count() == 1


@pytest.mark.parametrize("said, code", [("user_stopped", -3817), ("permission_denied", -3801),
                                        ("stopped_error", -3821), ("inactive", 0)])
def test_a_change_of_state_wakes_readers_and_a_delivery_never_overrides_it(ring, said, code):
    writer, reader, _ = ring()
    writer.beat(ext().ring_clock_ns())
    reader.ack_wake()
    writer.set_state(states()[said], code)
    assert woken(reader)
    assert reader.stream_state() == states()[said] and reader.last_error_code() == code
    writer.beat(ext().ring_clock_ns())                 # a late delivery does not make it active again
    assert reader.stream_state() == states()[said]


@pytest.mark.parametrize("sck, code, state", [
    (True, -3817, "user_stopped"), (True, -3801, "permission_denied"), (True, -3803, "permission_denied"),
    (True, -3821, "stopped_error"), (True, -3802, "stopped_error"), (True, 0, "stopped_error"),
    (False, -3817, "stopped_error"),               # the same number in another domain is not the user
])
def test_a_stop_is_mapped_to_its_state_by_the_streams_own_rule(sck, code, state):
    assert ext().state_of_stop(sck, code) == states()[state]


def test_the_owner_closing_marks_it_stopped_but_keeps_a_stop_the_source_gave_a_reason_for(ring):
    writer, reader, _ = ring()
    writer.beat(ext().ring_clock_ns())
    writer.close()
    assert reader.stream_state() == states()["stopped"]
    writer2, reader2, _ = ring()
    writer2.set_state(states()["user_stopped"], -3817)
    writer2.close()
    assert reader2.stream_state() == states()["user_stopped"] and reader2.last_error_code() == -3817


# -- Layers 2 and 3: the heartbeat, its longest gap, and a probe --------------------------------------

def test_a_delivery_wakes_no_one_unless_a_reader_asked_and_then_only_once(ring):
    writer, reader, _ = ring()
    now = ext().ring_clock_ns()
    writer.beat(now)
    reader.ack_wake()
    writer.beat(now + 1)
    assert not woken(reader)                           # idle deliveries cost readers nothing
    assert reader.probe()
    writer.beat(now + 2)
    assert woken(reader)
    reader.ack_wake()
    writer.beat(now + 3)
    assert not woken(reader)                           # the probe was answered: one-shot


def test_the_longest_gap_between_deliveries_is_kept_and_taking_it_resets_it(ring):
    writer, reader, _ = ring()
    base = ext().ring_clock_ns()
    for at_ms in (0, 10, 50, 55):
        writer.beat(base + at_ms * 1_000_000)
    assert reader.take_beat_gap_max_ns() == 40_000_000
    assert reader.take_beat_gap_max_ns() == 0
    writer.beat(base + 60 * 1_000_000)
    assert reader.take_beat_gap_max_ns() == 5_000_000


def test_a_reader_in_another_process_cannot_probe_or_take_the_gap(ring):
    """The probe and the longest gap live in the writer's process (readers
    map the ring read-only); a reader elsewhere is told so, not misled."""
    import subprocess
    import sys

    writer, _reader, n = ring()
    writer.beat(ext().ring_clock_ns())
    code = ("import sys; sys.path.insert(0, %r); from backend.native_extensions import fast_capture_stream as f;"
            "r = f.RingReader(%r); assert r.open(), r.last_error;"
            "print(r.probe(), r.take_beat_gap_max_ns(), r.wake_fd(), r.stream_state())")
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    out = subprocess.run([sys.executable, "-c", code % (root, n)], capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["False", "0", "-1", str(states()["active"])]
