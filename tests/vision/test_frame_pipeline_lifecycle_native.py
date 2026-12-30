"""The SHM capture loop follows the stream's lifecycle, said in its ring.

Against the capture extension built from this tree. No screen is captured:
the SCK thread is replaced by one that owns a ``RingWriter`` of the
pipeline's own ring (in this process, so its wake reaches the loop) and does
what the native stream does -- write frames, beat, say its state.
"""
from __future__ import annotations

import asyncio
import importlib
import os
import threading
import types

import numpy as np
import pytest

from backend.core import desktop_watch
from backend.vision import stream_liveness
from backend.vision.realtime.frame_pipeline import FramePipeline
from tests import native_products

pytestmark = pytest.mark.native("fast-capture-stream")


def ext():
    native_products.product("fast-capture-stream")
    return importlib.import_module("backend.native_extensions.fast_capture_stream")


@pytest.fixture(autouse=True)
def no_sight_daemon(monkeypatch):
    """The ring's writer is in this process (scripted): no sight daemon is started."""
    from backend.vision.realtime.frame_pipeline import FramePipeline

    async def none(_self):
        pass
    monkeypatch.setattr(FramePipeline, "_ready_sight", none)


@pytest.fixture
def harness(monkeypatch, tmp_path):
    """A pipeline whose SCK thread is a scripted RingWriter."""
    ext()
    from backend.core import native_build

    async def built(_artifact):
        return types.SimpleNamespace(ok=True, reason="")
    monkeypatch.setattr(native_build, "ensure", built)
    monkeypatch.setenv("JARVIS_STREAM_LIVENESS_STATE_PATH", str(tmp_path / "cadence.json"))
    monkeypatch.setenv("VISION_CAPTURE_BACKEND", "shm")
    stream_liveness.reset_for_tests()
    desktop_watch.reset_for_tests()
    writers = []

    def start_thread(self, target_fps, buffer_frames):
        writer = ext().RingWriter(self._ring.decode())
        assert writer.open(32, 16, 4), writer.last_error
        writers.append(writer)
        self._sck_thread_stop = threading.Event()
        running = threading.Event()
        running.set()
        self._native_stream = types.SimpleNamespace(is_active=running.is_set)

        def own():
            self._sck_thread_stop.wait()
            running.clear()
            writer.close()                              # the stream's stop: readers see STOPPED, then EOF
        threading.Thread(target=own, daemon=True).start()
        return True
    monkeypatch.setattr(FramePipeline, "_start_sck_background_thread", start_thread)
    # A display of this test's own: its ring name is unique to the run.
    display = 3_000_000_000 + os.getpid()
    yield types.SimpleNamespace(writers=writers, display=display)
    for writer in writers:
        writer.close()
    stream_liveness.reset_for_tests()
    desktop_watch.reset_for_tests()


def px(value):
    return np.full((16, 32, 4), value, dtype=np.uint8)


async def until(condition, budget_s=5.0):
    from backend.core.adaptive_poll import until as poll
    return await poll(lambda: _now(condition), budget_s=budget_s, first_pause_s=0.005)


async def _now(condition):
    return True if condition() else None


def test_frames_wake_the_loop_and_a_user_stop_ends_it_terminally(harness):
    async def go():
        pipeline = FramePipeline(use_sck=True, display_id=harness.display)
        await pipeline.start()
        assert await until(lambda: harness.writers)
        writer = harness.writers[0]
        writer.beat(ext().ring_clock_ns())
        writer.write(px(5), 1)
        assert await until(lambda: pipeline.latest_frame is not None)
        assert stream_liveness.of(pipeline._ring) is pipeline.liveness
        writer.set_state(ext().ring_layout()["states"]["user_stopped"], -3817)
        assert await until(lambda: pipeline.failure)
        failure, terminal = pipeline.failure, pipeline.failure_terminal
        await pipeline.stop()
        return failure, terminal, stream_liveness.of(pipeline._ring)
    failure, terminal, registered = asyncio.run(go())
    assert "stopped by the user" in failure and terminal and registered is None


def test_an_error_stop_ends_the_loop_recoverably_with_its_code(harness):
    async def go():
        pipeline = FramePipeline(use_sck=True, display_id=harness.display)
        await pipeline.start()
        assert await until(lambda: harness.writers)
        writer = harness.writers[0]
        writer.write(px(1), 1)
        assert await until(lambda: pipeline.latest_frame is not None)
        writer.set_state(ext().ring_layout()["states"]["stopped_error"], -3821)
        assert await until(lambda: pipeline.failure)
        out = pipeline.failure, pipeline.failure_terminal
        await pipeline.stop()
        return out
    failure, terminal = asyncio.run(go())
    assert "-3821" in failure and not terminal


def test_its_own_stop_is_not_a_failure(harness):
    async def go():
        pipeline = FramePipeline(use_sck=True, display_id=harness.display)
        await pipeline.start()
        assert await until(lambda: harness.writers)
        harness.writers[0].write(px(1), 1)
        assert await until(lambda: pipeline.latest_frame is not None)
        await pipeline.stop()
        return pipeline.failure
    assert asyncio.run(go()) is None


def test_a_still_screen_wakes_nothing_but_a_change_does(harness):
    async def go():
        pipeline = FramePipeline(use_sck=True, display_id=harness.display)
        await pipeline.start()
        assert await until(lambda: harness.writers)
        writer = harness.writers[0]
        writer.write(px(1), 1)
        assert await until(lambda: pipeline.latest_frame is not None)
        seen = pipeline._frame_counter
        # Deliveries of an unchanged picture; fewer than the ring holds, since one that lapped counts as changed.
        for i in range(ext().ring_layout()["slot_count"] - 1):
            writer.beat(ext().ring_clock_ns())
            writer.write(px(1), 2 + i, status=0, dirty=[(0, 0, 0, 0)])
        await asyncio.sleep(0.05)                        # (nothing to wait for: it must NOT wake)
        quiet = pipeline._frame_counter
        writer.write(px(9), 50, status=0, dirty=[(1, 1, 4, 4)])
        assert await until(lambda: pipeline._frame_counter > quiet)
        await pipeline.stop()
        return seen, quiet
    seen, quiet = asyncio.run(go())
    assert quiet == seen


def test_the_screens_sleeping_or_the_space_changing_suspends_what_is_learned(harness):
    async def go():
        pipeline = FramePipeline(use_sck=True, display_id=harness.display)
        await pipeline.start()
        assert await until(lambda: harness.writers)
        writer = harness.writers[0]
        writer.beat(ext().ring_clock_ns())
        writer.write(px(1), 1)
        assert await until(lambda: pipeline.liveness is not None and pipeline.liveness._prev is not None)
        watch = desktop_watch.get_desktop_watch()
        watch._deliver(desktop_watch.DesktopEvent(desktop_watch.SCREENS_SLEPT, desktop_watch.DesktopState(),
                                                  None))
        suspended = pipeline.liveness._prev is None
        await pipeline.stop()
        return suspended, len(watch._subscribers)
    suspended, left = asyncio.run(go())
    assert suspended and left == 0                       # told, and unsubscribed at the end


def test_a_capture_not_authorised_is_terminal_and_no_other_backend_stands_in(monkeypatch):
    """Not native: the start fails before any ring."""
    from backend.vision import capture_extension

    async def loaded():
        return types.SimpleNamespace()                   # a machine that cannot build it stops there, before the start
    monkeypatch.setattr(capture_extension, "ensure_loaded", loaded)
    monkeypatch.setenv("VISION_CAPTURE_BACKEND", "auto")

    def refused(self, target_fps, buffer_frames):
        self._start_state, self._start_error = "permission_denied", "the stream did not start: declined (-3801)"
        return False

    monkeypatch.setattr(FramePipeline, "_start_sck_background_thread", refused)
    pipeline = FramePipeline(use_sck=False)
    with pytest.raises(RuntimeError, match="-3801"):
        asyncio.run(pipeline._sck_capture_loop())
    assert pipeline.failure_terminal and "-3801" in pipeline.failure
