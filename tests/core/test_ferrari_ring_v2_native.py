"""The frame ring, v2: one layout, whole frames only, one writer per ring.

Against the capture extension built from this tree (native_products). No
screen is captured: the rings here are written by ``RingWriter``, the writer
a capture stream uses, and read by ``RingReader``, the reader every Python
caller uses (shm_frame_reader).
"""
from __future__ import annotations

import importlib
import itertools
import mmap
import os
import struct
import subprocess
import sys
import threading
import time

import numpy as np
import pytest

from tests import native_products

pytestmark = pytest.mark.native("fast-capture-stream")

_SEQ = itertools.count()


def ext():
    native_products.product("fast-capture-stream")
    return importlib.import_module("backend.native_extensions.fast_capture_stream")


def name() -> str:
    """A ring name of this test session's own (POSIX shm names: at most 31)."""
    return f"/jfbt.{os.getpid()}.{next(_SEQ)}"


@pytest.fixture
def ring():
    made = []

    def make(width=64, height=48, channels=4):
        n = name()
        writer = ext().RingWriter(n)
        made.append(writer)
        assert writer.open(width, height, channels), writer.last_error
        return writer, n

    yield make
    for writer in made:
        writer.close()


def frame_of(value, width=64, height=48, channels=4):
    return np.full((height, width, channels), value, dtype=np.uint8)


def reader_of(writer_name):
    reader = ext().RingReader(writer_name)
    assert reader.open(), reader.last_error
    return reader


# ------------------------------------------------------------------ one layout

def test_the_layout_is_versioned_and_its_slots_start_on_a_page():
    layout = ext().ring_layout()
    page = mmap.PAGESIZE
    assert layout["version"] >= 2 and layout["magic"] and layout["slot_count"] >= 2
    assert layout["header_bytes"] % page == 0 and layout["header_struct_size"] <= layout["header_bytes"]
    assert layout["offsets"]["magic"] == 0                 # the first thing a reader checks


def test_a_frame_written_is_read_whole_and_as_rgb_in_one_pass(ring):
    writer, n = ring()
    bgra = np.zeros((48, 64, 4), dtype=np.uint8)
    bgra[..., 0], bgra[..., 1], bgra[..., 2], bgra[..., 3] = 10, 20, 30, 255   # B, G, R, A
    writer.write(bgra, 123)
    reader = reader_of(n)
    got, info = reader.read_latest(0, False)
    assert got.shape == (48, 64, 4) and (got == bgra).all()
    assert (info["counter"], info["capture_ns"], info["attempts"]) == (1, 123, 1)
    rgb, _ = reader.read_latest(0, True)
    assert rgb.shape == (48, 64, 3) and (rgb[..., 0] == 30).all() and (rgb[..., 2] == 10).all()
    assert reader.read_latest(info["counter"], False) is None      # nothing newer


def test_a_read_copies_so_later_frames_never_change_what_was_returned(ring):
    writer, n = ring()
    reader = reader_of(n)
    writer.write(frame_of(1), 1)
    first, _ = reader.read_latest(0, False)
    for value in range(2, 2 + 3 * ext().ring_layout()["slot_count"]):   # round the ring, several times
        writer.write(frame_of(value), value)
    assert (first == 1).all()


def test_no_torn_frame_is_ever_returned_while_the_writer_races(ring):
    """Each frame is one value throughout; a frame read while the writer was
    copying into its slot would mix two."""
    width, height = 512, 384
    writer, n = ring(width, height)
    reader = reader_of(n)
    stop = threading.Event()

    def write_forever():
        value = 0
        while not stop.is_set():
            value = (value + 1) % 256
            writer.write(frame_of(value, width, height), value)

    thread = threading.Thread(target=write_forever, daemon=True)
    thread.start()
    try:
        deadline, reads, retried, after = time.monotonic() + 2.0, 0, 0, 0
        while time.monotonic() < deadline:
            got = reader.read_latest(after, reads % 2 == 1)
            if got is None:
                continue
            frame, info = got
            after = info["counter"]
            assert (frame == frame.flat[0]).all(), "a torn frame was returned"
            reads += 1
            retried += info["attempts"] > 1
    finally:
        stop.set()
        thread.join(5)
    assert reads > 50, f"only {reads} frames read"


# ------------------------------------------------------------------ one writer per ring

def test_a_second_writer_of_a_live_ring_is_refused_and_takes_it_once_freed(ring):
    first, n = ring()
    second = ext().RingWriter(n)
    assert not second.open(64, 48, 4)
    assert "written by a live process" in second.last_error and str(os.getpid()) in second.last_error
    first.close()
    assert second.open(64, 48, 4), second.last_error
    second.close()


def _shm_unlink(ring_name: str) -> None:
    import _posixshmem

    _posixshmem.shm_unlink(ring_name)


def _v1_ring(ring_name: str, writer_pid: int, size: int = 4096) -> None:
    """A ring as the writer before this layout left it: its pid at offset 36."""
    import _posixshmem          # shm_open is variadic: its mode needs the C wrapper, not ctypes

    fd = _posixshmem.shm_open(ring_name, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
    try:
        os.ftruncate(fd, size)
        with mmap.mmap(fd, size) as mm:
            struct.pack_into("<QIIIIIIII", mm, 0, 7, 64, 48, 4, 5, 0, 0, 64 * 48 * 4, writer_pid)
    finally:
        os.close(fd)


def _dead_pid() -> int:
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def test_a_ring_left_by_a_dead_writer_of_the_old_layout_is_reclaimed():
    n = name()
    _v1_ring(n, _dead_pid())
    writer = ext().RingWriter(n)
    try:
        assert writer.open(64, 48, 4), writer.last_error
        writer.write(frame_of(9), 9)
        got, _ = reader_of(n).read_latest(0, False)
        assert (got == 9).all()
    finally:
        writer.close()


def test_a_ring_of_the_old_layout_with_a_live_writer_is_neither_reclaimed_nor_read():
    n = name()
    _v1_ring(n, os.getpid())
    try:
        writer = ext().RingWriter(n)
        assert not writer.open(64, 48, 4) and "live process" in writer.last_error
        reader = ext().RingReader(n)
        assert not reader.open() and "not of this layout" in reader.last_error
    finally:
        _shm_unlink(n)


def test_no_ring_is_said_plainly():
    reader = ext().RingReader(name())
    assert not reader.open() and reader.last_error.startswith("no ring ")


# ------------------------------------------------------------------ the Python reader is the native one

def test_the_python_reader_reads_through_the_native_reader(ring):
    from backend.vision.shm_frame_reader import ShmFrameReader

    writer, n = ring()
    reader = ShmFrameReader(n.encode())
    assert reader.open() and (reader.width, reader.height, reader.channels) == (64, 48, 4)
    assert reader.read_latest() == (None, 0)                  # nothing committed yet
    writer.write(frame_of(5), 5)
    assert reader.has_new_frame()
    frame, counter = reader.read_latest(rgb=True)
    assert frame.shape == (48, 64, 3) and (frame == 5).all() and counter == 1
    assert not reader.has_new_frame() and reader.read_latest()[0] is None
    assert reader.last_info["capture_ns"] == 5


def test_the_python_reader_says_why_it_cannot_open():
    from backend.vision.shm_frame_reader import ShmFrameReader

    reader = ShmFrameReader(name().encode())
    assert not reader.open() and reader.last_error.startswith("no ring ")


def test_a_stream_says_why_its_start_failed():
    stream_type = ext().CaptureStream
    assert hasattr(stream_type, "last_error")


def test_a_ring_whose_writer_cannot_be_read_is_not_taken():
    """Whose a ring is cannot be told (no read permission): never reclaimed."""
    import _posixshmem

    n = name()
    fd = _posixshmem.shm_open(n, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o200)    # write-only: unreadable
    try:
        os.ftruncate(fd, 4096)
        writer = ext().RingWriter(n)
        assert not writer.open(64, 48, 4) and "cannot be read" in writer.last_error
    finally:
        os.close(fd)
        _shm_unlink(n)


def test_a_slot_the_writer_is_inside_is_never_read(ring):
    """The writer marks a slot odd while it is inside it; a reader that finds
    the newest slot odd reads nothing rather than a half-written frame. Done
    deterministically: the slot is marked by hand, at the offsets the
    extension reports for its own layout (ring_layout)."""
    import _posixshmem

    writer, n = ring()
    writer.write(frame_of(3), 3)
    layout = ext().ring_layout()
    reader = reader_of(n)
    fd = _posixshmem.shm_open(n, os.O_RDWR, 0)
    try:
        with mmap.mmap(fd, layout["header_bytes"]) as mm:
            latest = struct.unpack_from("<I", mm, layout["offsets"]["latest_index"])[0]
            seq_at = (layout["offsets"]["slots"] + latest * layout["slot_meta_size"]
                      + layout["offsets"]["slot_seq"])
            seq = struct.unpack_from("<Q", mm, seq_at)[0]
            assert seq % 2 == 0
            struct.pack_into("<Q", mm, seq_at, seq + 1)          # the writer is inside it
            assert reader.read_latest(0, False) is None
            struct.pack_into("<Q", mm, seq_at, seq)              # and has left it
            got, info = reader.read_latest(0, False)
            assert (got == 3).all() and info["slot"] == latest
    finally:
        os.close(fd)
