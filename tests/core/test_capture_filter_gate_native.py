"""The capture stream's filter gate and the ring, v5: no frame without a scope, none while its filter changes.

Against the capture extension built from this tree. NOTHING IS CAPTURED: the
gate is driven directly (``FilterGate`` is the object the stream's capture
queue asks), rings are written by ``RingWriter``, and the only streams made
here are ones that must refuse to start.
"""
from __future__ import annotations

import importlib
import itertools
import mmap
import os
import struct

import numpy as np
import pytest

from tests import native_products

pytestmark = pytest.mark.native("fast-capture-stream")

_SEQ = itertools.count()
W, H = 32, 16


def ext():
    native_products.product("fast-capture-stream")
    return importlib.import_module("backend.native_extensions.fast_capture_stream")


def px(value):
    return np.full((H, W, 4), value, dtype=np.uint8)


@pytest.fixture
def ring():
    made = []

    def make():
        name = f"/jfb5.{os.getpid()}.{next(_SEQ)}"
        writer = ext().RingWriter(name)
        made.append(writer)
        assert writer.open(W, H, 4), writer.last_error
        reader = ext().RingReader(name)
        assert reader.open(), reader.last_error
        return writer, reader, name
    yield make
    for writer in made:
        writer.close()


# ------------------------------------------------------------------ the gate
def test_a_gate_keeps_nothing_before_any_filter_is_confirmed():
    gate = ext().FilterGate()
    assert not gate.open() and gate.applied() == 0
    assert gate.admit(100) == 0 and gate.quarantined() == 1


def test_a_stream_that_begins_keeps_its_first_frame():
    """Live 2026-12-11: a stream's first frame arrives before its start is answered. The gate was
    opened only after the answer, so the frame was refused -- and a window that does not change
    sends no other: its ring stayed empty. The gate is open from the moment the stream begins."""
    gate = ext().FilterGate()
    epoch = gate.begin()
    assert epoch == 1 and gate.open() and gate.applied() == 1
    assert gate.admit(100) == 1 and gate.quarantined() == 0


def test_a_stream_that_begins_still_never_keeps_a_frame_that_does_not_say_when_it_was_displayed():
    gate = ext().FilterGate()
    gate.begin()
    assert gate.admit(0) == 0 and gate.quarantined() == 1
    assert gate.admit(100) == 1


def test_a_stream_begun_again_begins_a_new_epoch_and_a_change_after_it_still_shuts_the_gate():
    gate = ext().FilterGate()
    assert gate.begin() == 1 and gate.begin() == 2 and gate.admit(100) == 2
    later = gate.request()
    assert later == 3 and not gate.open() and gate.admit(200) == 0


def test_a_requested_change_keeps_nothing_until_it_is_confirmed():
    gate = ext().FilterGate()
    epoch = gate.request()
    assert epoch == 1 and not gate.open()
    assert gate.admit(100) == 0
    assert gate.confirm(epoch, 50) and gate.open() and gate.applied() == 1


def test_a_frame_displayed_before_the_confirmation_is_not_kept():
    gate = ext().FilterGate()
    gate.confirm(gate.request(), 50)
    assert gate.admit(49) == 0                       # queued before the filter changed: the old filter's
    assert gate.admit(50) == 0                       # at the very instant: not after it
    assert gate.admit(51) == 1
    assert gate.quarantined() == 2


def test_a_frame_that_does_not_say_when_it_was_displayed_never_proves_the_filter():
    gate = ext().FilterGate()
    gate.confirm(gate.request(), 0)                  # as a stream's first filter is confirmed
    assert gate.admit(0) == 0
    assert gate.admit(1) == 1                        # one that says so proves it...
    assert gate.admit(0) == 1                        # ...and the frames after it are under it too


def test_a_new_request_shuts_the_gate_at_once_and_an_old_confirmation_opens_nothing():
    gate = ext().FilterGate()
    first = gate.request()
    gate.confirm(first, 10)
    assert gate.admit(11) == first
    second = gate.request()
    assert second == first + 1 and not gate.open()
    assert gate.admit(999) == 0                      # in flight: whatever the frame says
    assert not gate.confirm(first, 20)               # the old change answering late
    assert gate.admit(999) == 0 and gate.applied() == first
    assert gate.confirm(second, 1000)
    assert gate.admit(999) == 0 and gate.admit(1001) == second


def test_only_the_newest_of_several_requests_can_be_confirmed():
    gate = ext().FilterGate()
    epochs = [gate.request() for _ in range(3)]
    assert epochs == [1, 2, 3]
    assert not gate.confirm(1, 5) and not gate.confirm(2, 5) and not gate.confirm(0, 5)
    assert gate.admit(6) == 0
    assert gate.confirm(3, 5) and gate.admit(6) == 3


def test_a_change_never_confirmed_keeps_the_gate_shut_and_counts_what_it_refused():
    gate = ext().FilterGate()
    gate.confirm(gate.request(), 1)
    assert gate.admit(2) == 1
    gate.request()
    assert [gate.admit(t) for t in range(3, 13)] == [0] * 10
    assert gate.quarantined() == 10 and gate.requested() == 2 and gate.applied() == 1


# ------------------------------------------------------------------ no scope, no stream
def test_a_new_stream_config_has_no_scope():
    config = ext().StreamConfig()
    assert config.capture_scope is None and list(config.scope_except_windows) == []


def test_how_long_the_capture_source_may_take_to_answer_is_the_callers_to_say():
    config = ext().StreamConfig()
    assert config.content_timeout_ms > 0
    config.content_timeout_ms = 2500
    assert config.content_timeout_ms == 2500


def test_a_scope_given_after_the_stream_was_made_is_the_one_it_starts_under():
    config = ext().StreamConfig()
    stream = ext().CaptureStream(0, config)
    config.capture_scope = ["com.example.one"]
    stream.update_config(config)
    assert list(stream.get_config().capture_scope) == ["com.example.one"]


def test_a_stream_without_a_scope_does_not_start_and_says_why():
    stream = ext().CaptureStream(0, ext().StreamConfig())
    assert stream.start() is False
    assert "no capture scope" in stream.last_error()
    assert not stream.is_active() and stream.filter_epoch() == 0


def test_a_window_stream_without_a_scope_does_not_start_either():
    stream = ext().CaptureStream(4242, ext().StreamConfig())
    assert stream.start() is False and "no capture scope" in stream.last_error()


def test_what_a_scope_shows():
    scope = ext().CaptureScope
    some = scope(["com.Example.App"], [7])
    assert some.includes("COM.example.app") and not some.includes("com.example.other") and not some.includes("")
    assert some.excepts(7) and not some.excepts(8) and not some.everything()
    whole = scope(["*"], [])
    assert whole.everything() and whole.includes("com.example.other") and whole.includes("")
    assert not scope([], []).includes("")


@pytest.mark.parametrize("before, after, hides", [
    ((["a"], []), (["a", "b"], []), False), ((["a", "b"], []), (["a"], []), True),
    ((["a"], []), (["A"], []), False), ((["a"], []), (["a"], [1]), True), ((["a"], [1]), (["a"], []), False),
    ((["a"], []), (["*"], []), False), ((["*"], []), (["a"], []), True), ((["*"], []), (["*"], []), False),
    ((["a"], []), (["*"], [1]), True), ((["*"], [1]), (["*"], [1]), False),
    ((["", "a"], []), (["a"], []), False)])
def test_whether_a_new_scope_hides_something(before, after, hides):
    scope = ext().CaptureScope
    assert scope(*after).narrows(scope(*before)) is hides


def test_a_scope_a_caller_gives_is_kept_on_the_config():
    config = ext().StreamConfig()
    config.capture_scope = ["com.example.one", "com.example.two"]
    config.scope_except_windows = [7]
    assert list(config.capture_scope) == ["com.example.one", "com.example.two"]
    assert list(config.scope_except_windows) == [7]
    config.capture_scope = []                        # an empty scope is a scope: nothing may be seen
    assert config.capture_scope is not None and list(config.capture_scope) == []


def test_a_scope_cannot_be_changed_on_a_stream_that_is_not_running_and_nothing_opens():
    stream = ext().CaptureStream(0, ext().StreamConfig())
    assert stream.set_scope(["com.example.one"], [], 50) == 0
    assert "not running" in stream.last_error()
    assert stream.filter_epoch() == 0


def test_quarantine_shuts_the_gate_without_waiting_and_epochs_only_rise():
    stream = ext().CaptureStream(0, ext().StreamConfig())
    first = stream.quarantine()
    second = stream.quarantine()
    assert second == first + 1 and stream.filter_epoch() == 0


# ------------------------------------------------------------------ the ring, v5
def _raw(name):
    """The ring's bytes by name (shm_open is variadic: Python's own C wrapper)."""
    import _posixshmem
    fd = _posixshmem.shm_open(name, os.O_RDONLY, 0)
    try:
        return mmap.mmap(fd, os.fstat(fd).st_size, prot=mmap.PROT_READ)
    finally:
        os.close(fd)


def test_the_layout_keeps_v5_and_says_where_the_filter_is():
    layout = ext().ring_layout()
    assert layout["version"] >= 5                      # v6 kept every v5 field (test_ring_one_clock_native)
    off, slot = layout["offsets"], layout["slot_offsets"]
    assert off["filter_epoch"] % 8 == 0 and off["quarantined"] == off["filter_epoch"] + 8
    assert off["last_error_code"] < off["filter_epoch"] and off["quarantined"] + 8 <= off["slots"]
    assert slot["filter_epoch"] % 8 == 0 and slot["filter_epoch"] + 8 <= layout["slot_meta_size"]
    assert slot["filter_epoch"] not in (slot["counter"], slot["capture_ns"], slot["display_time_ns"])


def test_a_frame_says_which_filter_it_was_captured_under(ring):
    writer, reader, _name = ring()
    writer.write(px(1), 1, status=0, dirty=[(0, 0, 4, 4)], display_time_ns=500, filter_epoch=7)
    _frame, info = reader.read_latest(0)
    assert info["filter_epoch"] == 7 and info["display_time_ns"] == 500
    writer.write(px(2), 2, status=0, dirty=[(0, 0, 4, 4)], display_time_ns=600, filter_epoch=8)
    changes = reader.changes_since(0)["changes"]
    assert [c["filter_epoch"] for c in changes] == [7, 8]


def test_a_frame_whose_writer_says_no_filter_reads_as_zero(ring):
    writer, reader, _name = ring()
    writer.write(px(1), 1, status=0, dirty=[(0, 0, 4, 4)])
    assert reader.read_latest(0)[1]["filter_epoch"] == 0


def test_the_ring_says_the_newest_filter_and_how_many_frames_were_refused(ring):
    writer, reader, _name = ring()
    assert reader.filter_epoch() == 0 and reader.quarantined() == 0
    writer.set_filter(3, 9)
    assert reader.filter_epoch() == 3 and reader.quarantined() == 9


def test_the_bytes_at_the_filter_offsets_match(ring):
    writer, _reader, name = ring()
    writer.write(px(1), 1, status=0, dirty=[(0, 0, 4, 4)], display_time_ns=500, filter_epoch=7)
    writer.set_filter(7, 4)
    layout = ext().ring_layout()
    off = layout["offsets"]
    mm = _raw(name)
    try:
        in_slot = struct.unpack_from("<Q", mm, off["slots"] + layout["slot_offsets"]["filter_epoch"])[0]
        newest, refused = struct.unpack_from("<QQ", mm, off["filter_epoch"])
    finally:
        mm.close()
    assert (in_slot, newest, refused) == (7, 7, 4)


# ------------------------------------------------------------------ a picture taken on request, and the one write rule
def test_a_picture_taken_on_request_is_kept_only_under_the_filter_in_force():
    gate = ext().FilterGate()
    assert not gate.in_force(0)
    first = gate.begin()
    assert gate.in_force(first) and not gate.in_force(first + 1)
    second = gate.request()
    assert not gate.in_force(first) and not gate.in_force(second)      # a change is in flight: neither
    gate.confirm(second, 500)
    assert gate.in_force(second) and not gate.in_force(first)
    assert gate.admit(400) == 0                                        # it proved nothing for a queued frame


def rows(width, height, pad=0):
    """Rows of BGRA whose first byte names the pixel's column, the second its row; *pad* bytes after each."""
    made = np.full((height, width * 4 + pad), 255, dtype=np.uint8)
    made[:, 0:width * 4:4] = np.arange(width, dtype=np.uint8)
    made[:, 1:width * 4:4] = np.arange(height, dtype=np.uint8)[:, None]
    return made


@pytest.mark.parametrize("factor, pad", [(1, 0), (1, 64), (2, 0), (2, 64), (3, 0)])
def test_a_delivered_frame_is_fitted_to_the_ring_by_a_whole_factor(ring, factor, pad):
    writer, reader, _name = ring()
    delivered = rows(W * factor, H * factor, pad)
    assert writer.write_delivered(delivered, W * factor, 1000, 7, [(4 * factor, 2 * factor, 8 * factor, 6 * factor)])
    pixels = reader.read_latest(0, False)[0]
    assert (pixels[:, :, 0] == np.arange(W) * factor).all()
    assert (pixels[:, :, 1] == (np.arange(H) * factor)[:, None]).all()
    entry = reader.changes_since(0)["changes"][-1]
    assert entry["filter_epoch"] == 7 and entry["dirty"] == [(4.0, 2.0, 8.0, 6.0)]
    assert entry["size"] == (W, H) and entry["source_size"] == (W * factor, H * factor)


@pytest.mark.parametrize("width, height", [(W + 1, H), (W, H + 1), (W * 2, H), (W, H * 2), (W // 2, H // 2)])
def test_a_frame_of_another_size_is_never_written(ring, width, height):
    writer, reader, _name = ring()
    assert not writer.write_delivered(rows(width, height), width, 1000, 7)
    assert reader.counter() == 0
