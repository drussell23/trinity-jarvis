"""The frame ring, v4, and a window settling on the capture stream's own changes.

Against the capture extension built from this tree. No screen is captured:
rings are written by ``RingWriter`` (the stream's own rule for a change) and
read by ``RingReader``; the end-to-end settle runs a real ``FramePipeline``
whose SCK thread is a scripted writer of its ring, so the wake, the commit
tap (``ring_commits``) and ``changes_since`` are the real ones.
"""
from __future__ import annotations

import asyncio
import importlib
import itertools
import mmap
import os
import struct
import threading
import types

import numpy as np
import pytest

from backend.vision import ring_commits, stream_liveness, window_settle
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
        name = f"/jfb4.{os.getpid()}.{next(_SEQ)}"
        writer = ext().RingWriter(name)
        made.append(writer)
        assert writer.open(W, H, 4), writer.last_error
        reader = ext().RingReader(name)
        assert reader.open(), reader.last_error
        return writer, reader, name
    yield make
    for writer in made:
        writer.close()


# ------------------------------------------------------------------ the layout
def test_the_layout_keeps_v4_and_each_slot_says_which_frame_it_holds():
    layout = ext().ring_layout()
    assert layout["version"] >= 4                      # v5 kept every v4 field (test_capture_filter_gate_native)
    assert layout["flags"]["picture_changed"] not in (layout["flags"]["dirty_overflow"],
                                                       layout["flags"]["status_given"],
                                                       layout["flags"]["dirty_given"])
    slot = layout["slot_offsets"]
    assert slot["counter"] == slot["seq"] + 8                # right after the seqlock, 8-byte aligned
    assert slot["capture_ns"] > slot["counter"]


def _raw(name, writable=False):
    """The ring's bytes by name (shm_open is variadic: Python's own C wrapper)."""
    import _posixshmem
    fd = _posixshmem.shm_open(name, os.O_RDWR if writable else os.O_RDONLY, 0)
    try:
        return mmap.mmap(fd, os.fstat(fd).st_size, prot=mmap.PROT_READ | (mmap.PROT_WRITE if writable else 0))
    finally:
        os.close(fd)


def test_the_bytes_at_the_new_offsets_match(ring):
    writer, reader, name = ring()
    writer.write(px(1), 1, status=0, dirty=[(0, 0, 4, 4)])
    writer.write(px(1), 2, status=0, dirty=[])
    layout = ext().ring_layout()
    mm = _raw(name)
    try:
        base, size = layout["offsets"]["slots"], layout["slot_meta_size"]
        counters = [struct.unpack_from("<Q", mm, base + i * size + layout["slot_offsets"]["counter"])[0] for i in range(2)]
        flags = [struct.unpack_from("<I", mm, base + i * size + layout["slot_offsets"]["flags"])[0] for i in range(2)]
    finally:
        mm.close()
    changed = layout["flags"]["picture_changed"]
    assert counters == [1, 2]
    assert bool(flags[0] & changed) and not flags[1] & changed
    got = reader.changes_since(0)
    assert [c["counter"] for c in got["changes"]] == [1, 2] and [c["changed"] for c in got["changes"]] == [True, False]


# ------------------------------------------------------------------ changes_since
def test_changes_since_gives_every_frame_after_a_number_oldest_first_with_its_regions(ring):
    writer, reader, _ = ring()
    writer.write(px(1), 1, status=0, dirty=[(1, 2, 3, 4)], content_scale=1.0, scale_factor=2.0)
    writer.write(px(2), 2, status=0, dirty=[(5, 6, 7, 8), (0, 0, 1, 1)])
    writer.write(px(3), 3)                                     # nothing said: a picture, changed throughout
    got = reader.changes_since(0)
    assert got["counter"] == 3 and not got["lapped"]
    first, second, third = got["changes"]
    assert first["dirty"] == [(1.0, 2.0, 3.0, 4.0)] and first["scale_factor"] == 2.0 and first["changed"]
    assert second["dirty"] == [(5.0, 6.0, 7.0, 8.0), (0.0, 0.0, 1.0, 1.0)]
    assert not third["dirty_given"] and third["changed"]
    assert first["source_size"] == (W, H) and first["size"] == (W, H)
    assert [c["counter"] for c in reader.changes_since(2)["changes"]] == [3]
    assert reader.changes_since(3) == {"counter": 3, "lapped": False, "changes": []}


def test_changes_since_never_guesses_frames_the_ring_no_longer_holds(ring):
    writer, reader, _ = ring()
    slots = ext().ring_layout()["slot_count"]
    for i in range(slots + 3):
        writer.write(px(i), i + 1, status=0, dirty=[(i, 0, 1, 1)])
    got = reader.changes_since(0)
    assert got["lapped"] and got["counter"] == slots + 3
    assert [c["counter"] for c in got["changes"]] == list(range(4, slots + 4))   # what it holds, said
    exact = reader.changes_since(slots + 3 - slots)              # exactly what it holds: not lapped
    assert not exact["lapped"] and len(exact["changes"]) == slots


def test_a_frame_being_overwritten_or_replaced_is_never_given_as_the_one_asked_for(ring):
    """Done deterministically, at the offsets the extension reports: a slot
    the writer is inside (its sequence odd), and a slot that holds another
    frame than the one its place in the ring says (the writer came round)."""
    writer, reader, name = ring()
    for i in range(3):
        writer.write(px(i), i + 1, status=0, dirty=[(i, 0, 1, 1)])
    layout = ext().ring_layout()
    base, size, off = layout["offsets"]["slots"], layout["slot_meta_size"], layout["slot_offsets"]
    mm = _raw(name, writable=True)
    try:
        seq_at = base + 1 * size + off["seq"]                         # frame 2's slot
        seq = struct.unpack_from("<Q", mm, seq_at)[0]
        struct.pack_into("<Q", mm, seq_at, seq + 1)                   # the writer is inside it
        inside = reader.changes_since(0)
        struct.pack_into("<Q", mm, seq_at, seq)
        counter_at = base + 0 * size + off["counter"]                 # frame 1's slot now holds "frame 99"
        struct.pack_into("<Q", mm, counter_at, 99)
        replaced = reader.changes_since(0)
    finally:
        mm.close()
    assert inside["lapped"] and [c["counter"] for c in inside["changes"]] == [1, 3]
    assert replaced["lapped"] and [c["counter"] for c in replaced["changes"]] == [2, 3]


def test_a_ring_never_written_has_no_changes_and_a_closed_reader_says_none(ring):
    writer, reader, _ = ring()
    assert reader.changes_since(0) == {"counter": 0, "lapped": False, "changes": []}
    reader.close()
    assert reader.changes_since(0) is None


def test_the_python_reader_wraps_changes_without_a_pixel(ring):
    from backend.vision.shm_frame_reader import ShmFrameReader
    writer, _, name = ring()
    reader = ShmFrameReader(name.encode())
    assert reader.changes_since(0) is None                       # not open yet
    assert reader.open()
    writer.write(px(4), 1, status=0, dirty=[(2, 2, 2, 2)], source_size=(64, 32))
    got = reader.changes_since(0)
    (change,) = got.changes
    assert change.localized and change.dirty == ((2.0, 2.0, 2.0, 2.0),) and change.source_size == (64, 32)
    assert change.size == (W, H) and change.counter == 1 and change.changed
    writer.write(px(4), 2, status=0, dirty=[(0, 0, 1, 1)] * 40)  # more than fit: overflow
    (over,) = reader.changes_since(1).changes
    assert over.dirty_overflow and not over.localized
    reader.close()


# ------------------------------------------------------------------ end to end
@pytest.fixture(autouse=True)
def no_sight_daemon(monkeypatch):
    """The ring's writer is in this process (scripted): no sight daemon is started."""
    from backend.vision.realtime.frame_pipeline import FramePipeline

    async def none(_self):
        pass
    monkeypatch.setattr(FramePipeline, "_ready_sight", none)


@pytest.fixture
def pipeline_harness(monkeypatch, tmp_path):
    ext()
    from backend.core import desktop_watch, native_build
    from backend.vision.realtime.frame_pipeline import FramePipeline

    async def built(_artifact):
        return types.SimpleNamespace(ok=True, reason="")
    monkeypatch.setattr(native_build, "ensure", built)
    monkeypatch.setenv("JARVIS_STREAM_LIVENESS_STATE_PATH", str(tmp_path / "cadence.json"))
    monkeypatch.setenv("JARVIS_WINDOW_SETTLE_STATE_DIR", str(tmp_path / "settle"))
    monkeypatch.setenv("VISION_CAPTURE_BACKEND", "shm")
    stream_liveness.reset_for_tests()
    desktop_watch.reset_for_tests()
    ring_commits.reset_for_tests()
    window_settle.reset_for_tests()
    writers = []

    def start_thread(self, target_fps, buffer_frames):
        writer = ext().RingWriter(self._ring.decode())
        assert writer.open(W, H, 4), writer.last_error
        writers.append(writer)
        self._sck_thread_stop = threading.Event()
        running = threading.Event()
        running.set()
        self._native_stream = types.SimpleNamespace(is_active=running.is_set)

        def own():
            self._sck_thread_stop.wait()
            running.clear()
            writer.close()
        threading.Thread(target=own, daemon=True).start()
        return True
    monkeypatch.setattr(FramePipeline, "_start_sck_background_thread", start_thread)
    display = 3_100_000_000 + os.getpid()
    yield types.SimpleNamespace(writers=writers, display=display, FramePipeline=FramePipeline)
    for writer in writers:
        writer.close()
    stream_liveness.reset_for_tests()
    desktop_watch.reset_for_tests()
    ring_commits.reset_for_tests()
    window_settle.reset_for_tests()


SETTINGS = {"first_change_initial_s": 0.3, "quiet_initial_s": 0.08, "learned_min_samples": 50,
            "flicker_max_window_fraction": 0.05, "flicker_overlap": 0.5, "flicker_repeats": 2,
            "flicker_max_per_window": 16}


async def _until(condition, budget_s=5.0):
    from backend.core.adaptive_poll import until

    async def probe():
        return True if condition() else None
    return await until(probe, budget_s=budget_s, first_pause_s=0.005)


def test_a_window_settles_on_the_real_ring_out_of_window_redraws_do_not_count_and_the_end_ends_it(pipeline_harness):
    """The display is 16 x 8 points as 32 x 16 pixels; the window is (2, 2, 8, 4) points = pixels (4, 4)-(20, 12)."""
    from backend.vision.shm_frame_reader import ring_name

    async def go():
        pipeline = pipeline_harness.FramePipeline(use_sck=True, display_id=pipeline_harness.display)
        await pipeline.start()
        assert await _until(lambda: pipeline_harness.writers)
        writer = pipeline_harness.writers[0]
        writer.write(px(1), 1)
        assert await _until(lambda: ring_commits.watch(pipeline._ring) is not None
                            and ring_commits.watch(pipeline._ring).generation > 0)
        source = window_settle.Source(ring=ring_name(pipeline_harness.display), display_id=pipeline_harness.display,
                                      origin=(0.0, 0.0), size_points=lambda: (16.0, 8.0))
        target = window_settle.Target(pid=0, window_id=None, frame=(2.0, 2.0, 8.0, 4.0), bundle="com.test.app")
        outcomes = []
        # 1. Only the menu-bar clock redraws (outside the window): unchanged, nothing counted.
        async with window_settle.arming(source, target, settings=SETTINGS) as settler:
            loop = asyncio.get_running_loop()
            for i in range(4):
                loop.call_later(0.02 * (i + 1), writer.write, px(2 + i), 10 + i, 0, [(28, 0, 4, 2)])
            outcomes.append(await settler.settled(2.0))
        # 2. The action changes the window during its making, then it holds still: settled.
        async with window_settle.arming(source, target, settings=SETTINGS) as settler:
            writer.write(px(7), 20, 0, [(4, 4, 16, 8)])               # committed before settled() is awaited
            outcomes.append(await settler.settled(2.0))
        # 3. The stream ends mid-settle: said at once, not timed out.
        async with window_settle.arming(source, target, settings=SETTINGS) as settler:
            asyncio.get_running_loop().call_later(0.03, lambda: asyncio.ensure_future(pipeline.stop()))
            outcomes.append(await settler.settled(5.0))
        return outcomes
    unchanged, settled, ended = asyncio.run(go())
    assert ended.why == "the capture stream stopped"                      # its owner stopped it
    assert unchanged.outcome == window_settle.UNCHANGED and unchanged.changes == 0 and not unchanged.moved
    assert settled.outcome == window_settle.SETTLED and settled.changes == 1 and settled.waited_s < 1.0
    assert ended.outcome == window_settle.STREAM_ENDED and ended.waited_s < 1.0


@pytest.mark.parametrize("how, why", [("user_stopped", "stopped by the user"), ("closed", "the capture was stopped")])
def test_the_stream_ending_says_why_to_every_settle_waiting_on_it(pipeline_harness, how, why):
    from backend.vision.shm_frame_reader import ring_name

    async def go():
        pipeline = pipeline_harness.FramePipeline(use_sck=True, display_id=pipeline_harness.display)
        await pipeline.start()
        assert await _until(lambda: pipeline_harness.writers)
        writer = pipeline_harness.writers[0]
        writer.write(px(1), 1)
        assert await _until(lambda: ring_commits.watch(pipeline._ring) is not None
                            and ring_commits.watch(pipeline._ring).generation > 0)
        source = window_settle.Source(ring=ring_name(pipeline_harness.display), display_id=pipeline_harness.display,
                                      origin=(0.0, 0.0), size_points=lambda: (16.0, 8.0))
        target = window_settle.Target(pid=0, window_id=None, frame=(2.0, 2.0, 8.0, 4.0))
        async with window_settle.arming(source, target, settings=SETTINGS) as settler:
            if how == "user_stopped":
                loop = asyncio.get_running_loop()
                loop.call_later(0.02, writer.set_state, ext().ring_layout()["states"]["user_stopped"], -3817)
            else:
                asyncio.get_running_loop().call_later(0.02, writer.close)
            result = await settler.settled(5.0)
        await pipeline.stop()
        return result
    result = asyncio.run(go())
    assert result.outcome == window_settle.STREAM_ENDED and why in result.why
