"""The ring's wake between two processes: the writer in one (the sight daemon), the reader in another.

Against the capture extension built from this tree. The writer is a child
process with a ``RingWriter``; no screen is captured. The child does one
thing per line it is told, and answers each.
"""
from __future__ import annotations

import asyncio
import importlib
import itertools
import os
import select
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from backend.vision.shm_frame_reader import ShmFrameReader
from tests import native_products

pytestmark = pytest.mark.native("fast-capture-stream")

ROOT = Path(__file__).resolve().parents[2]
WAIT_S = 20.0
_SEQ = itertools.count()
CHILD = """
import sys
sys.path.insert(0, sys.argv[1])
import numpy as np
from backend.native_extensions import fast_capture_stream as f
w = f.RingWriter(sys.argv[2], sys.argv[3])
print(w.open(8, 6, 4), w.last_error, flush=True)
for line in sys.stdin:
    word, _, n = line.strip().partition(" ")
    if word == "write":
        for _ in range(int(n)): w.write(np.full((6, 8, 4), 9, dtype=np.uint8), f.ring_clock_ns())
    elif word == "beat": w.beat(int(n))
    elif word == "close": w.close()
    print("done", flush=True)
"""


def ext():
    native_products.product("fast-capture-stream")
    return importlib.import_module("backend.native_extensions.fast_capture_stream")


class Writer:
    def __init__(self, folder: Path, name: str = "") -> None:
        ext()
        self.name = name or f"/jwk.{os.getpid()}.{next(_SEQ)}"
        self.process = subprocess.Popen([sys.executable, "-c", CHILD, str(ROOT), self.name, str(folder)],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.opened = self.process.stdout.readline().strip()

    def do(self, what: str) -> None:
        self.process.stdin.write(what + "\n")
        self.process.stdin.flush()
        assert self.process.stdout.readline().strip() == "done"

    def end(self) -> None:
        self.process.kill()
        self.process.communicate()


@pytest.fixture
def across(tmp_path):
    writers, readers = [], []

    def make(name=""):
        writers.append(Writer(tmp_path, name))
        assert writers[-1].opened == "True", writers[-1].opened
        readers.append(ShmFrameReader(writers[-1].name.encode(), str(tmp_path)))
        assert readers[-1].open(), readers[-1].last_error
        return writers[-1], readers[-1]
    yield make
    for reader in readers:
        reader.close()
    for writer in writers:
        if writer.process.poll() is None:
            writer.do("close")
            writer.end()


def woken(reader, wait_s=0.0) -> bool:
    return bool(select.select([reader.wake_fd()], [], [], wait_s)[0])


def test_a_burst_is_taken_in_one_and_the_next_picture_wakes_again(across):
    writer, reader = across()
    assert reader.wake_fd() is not None, reader.last_error
    assert not woken(reader)
    writer.do("write 200")                             # more than one read's worth of bytes
    assert woken(reader) and reader.ack() and not woken(reader)
    assert reader.counter() == 200
    writer.do("write 1")
    assert woken(reader) and reader.ack()


def test_what_came_before_the_reader_looked_is_not_missed(across):
    writer, reader = across()
    writer.do("write 1")
    assert woken(reader) and reader.ack() and reader.has_new_frame()


def test_the_probe_and_the_longest_gap_cross_too(across):
    writer, reader = across()
    ms = 1_000_000
    for at in (100, 110, 150):
        writer.do(f"beat {at * ms}")
    assert not woken(reader)                           # idle deliveries cost readers nothing
    assert reader.take_beat_gap_max_s() == pytest.approx(0.040)
    assert reader.take_beat_gap_max_s() == 0.0
    assert reader.probe()
    writer.do(f"beat {155 * ms}")
    assert woken(reader) and reader.ack()
    writer.do(f"beat {160 * ms}")
    assert not woken(reader)


@pytest.mark.parametrize("killed", [True, False])
def test_the_writers_end_is_the_end_of_file(across, killed):
    writer, reader = across()
    assert not woken(reader)
    if killed:
        writer.end()
    else:
        writer.do("close")
    assert woken(reader, WAIT_S) and not reader.ack()


def test_the_event_loop_sleeps_on_it_and_hears_a_picture_and_a_death(across):
    writer, reader = across()

    async def listen():
        loop, woke = asyncio.get_running_loop(), asyncio.Event()
        loop.add_reader(reader.wake_fd(), woke.set)
        try:
            await asyncio.sleep(0)
            assert not woke.is_set()
            await asyncio.to_thread(writer.do, "write 1")
            await asyncio.wait_for(woke.wait(), WAIT_S)
            assert reader.ack()
            woke.clear()
            await asyncio.to_thread(writer.end)
            await asyncio.wait_for(woke.wait(), WAIT_S)
            assert not reader.ack()
        finally:
            loop.remove_reader(reader.wake_fd())
    asyncio.run(listen())


def test_only_this_user_can_open_them_and_a_stream_that_ends_leaves_none(across, tmp_path):
    writer, _reader = across()
    made = sorted(tmp_path.iterdir())
    assert [p.suffix for p in made] == [".notes", ".wake"]
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in made)
    writer.do("close")
    assert not list(tmp_path.iterdir())


def test_a_crashed_writers_files_are_made_anew(across, tmp_path):
    first, old = across()
    assert old.wake_fd() is not None
    first.end()
    assert list(tmp_path.iterdir())                    # nobody was there to remove them
    second, fresh = across(first.name)
    second.do("write 1")
    assert woken(fresh) and fresh.ack()
    assert not old.ack()                               # the old one's reader is not woken for the new one


def test_a_ring_that_cannot_be_waited_on_is_not_opened(tmp_path):
    writer = Writer(tmp_path / "missing")
    try:
        assert writer.opened.startswith("False") and "wake channel" in writer.opened
        assert not ext().RingReader(writer.name).open()   # and it left no ring behind
    finally:
        writer.end()


def test_asked_again_it_still_does_not_open(tmp_path):
    """The first refusal leaves nothing half made that the second would take for a ring."""
    writer = ext().RingWriter(f"/jwk.{os.getpid()}.{next(_SEQ)}", str(tmp_path / "missing"))
    assert [writer.open(8, 6, 4), writer.open(8, 6, 4)] == [False, False]
    assert not writer.is_open


def test_a_reader_without_the_folder_is_told_so(across, tmp_path):
    writer, _reader = across()
    plain = ShmFrameReader(writer.name.encode())
    assert plain.open()
    assert plain.wake_fd() is None and "in this process" in plain.last_error
    assert not plain.probe() and plain.take_beat_gap_max_s() == 0.0
    plain.close()
    lost = ShmFrameReader(writer.name.encode(), str(tmp_path / "elsewhere"))
    assert lost.open() and lost.wake_fd() is None and "elsewhere" in lost.last_error
    lost.close()
