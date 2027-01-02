"""ghost_sight's read surface (Ferrari PR2-4): reads that never start a stream, pixels without a JPEG, bounds from the policy.

reports/ferrari-pr2-audit-2026-11-25.md §7.4. A reader that only looks while
JARVIS already looks (the O+V vision sensor, PR2-5) needs the latest frame of
a running stream (:func:`ghost_sight.peek`) and whether it changed since a
moment (:func:`ghost_sight.changed_since`), and must never start the capture
itself. An OCR-only reader takes the pixels (``encode=False``) without paying
for a JPEG no model is shown. The stream's bounds come from the policy
(``vision_loop.ghost_sight``), not from env defaults.

Every test fakes the stream; nothing is captured.
"""
from __future__ import annotations

import asyncio
import logging
import types
from typing import List, Optional

import numpy as np
import pytest

from backend.core import ghost_geometry, ghost_sight, policy_file
from backend.vision import outgoing_picture
from tests.support import painted_stand_in

GHOST = ghost_geometry.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(1440, 0, 1920, 1080),
                                     visible=(1440, 0, 1920, 1080), scale=1.0)


def frame(at: float, size=(64, 48)):
    w, h = size
    return types.SimpleNamespace(data=np.full((h, w, 3), 7, dtype=np.uint8), width=w, height=h, timestamp=at)


class Pipeline:
    made: List["Pipeline"] = []

    def __init__(self, display_id: int, first=None, failure: Optional[str] = None) -> None:
        self.display_id, self.latest_frame, self.failure = display_id, first, failure
        self.started = self.stopped = 0
        Pipeline.made.append(self)

    async def start(self):
        self.started += 1

    async def stop(self):
        self.stopped += 1


BOUNDS = {"first_frame_s": 0.2, "first_pause_s": 0.01, "linger_s": 60.0}


@pytest.fixture
def declared(monkeypatch):
    """The policy's vision_loop.ghost_sight, as each test declares it."""
    found = {"ghost_sight": dict(BOUNDS)}
    real = policy_file.section

    def section(name):
        if name != "vision_loop":
            return real(name)
        out = dict(real(name))
        out.pop("ghost_sight", None)
        if found["ghost_sight"] is not None:
            out["ghost_sight"] = found["ghost_sight"]
        return out
    monkeypatch.setattr(policy_file, "section", section)
    return found


@pytest.fixture
def stream(monkeypatch, declared):
    Pipeline.made = []
    ghost_sight.reset_for_tests()
    settings = {"first": frame(100.0), "failure": None}
    monkeypatch.setattr(ghost_sight, "_pipeline_for",
                        lambda display_id: Pipeline(display_id, settings["first"], settings["failure"]))
    yield settings
    ghost_sight.reset_for_tests()


def jpeg_calls(monkeypatch):
    """The pictures made for a model: what of, and how."""
    calls = []
    real = outgoing_picture.encoded
    monkeypatch.setattr(outgoing_picture, "of", painted_stand_in.of)
    monkeypatch.setattr(outgoing_picture, "encoded", lambda painted, **how: calls.append(how) or real(painted, **how))
    return calls


# ------------------------------------------------------------------ reads never start a stream
def test_with_no_stream_running_peek_and_changed_since_say_unknown_and_start_nothing(stream):
    assert ghost_sight.peek(21) is None
    assert ghost_sight.changed_since(21, 0.0) is None                   # unknown, never "unchanged"
    assert Pipeline.made == [] and ghost_sight._STREAMS == {}


def test_a_running_stream_is_read_without_a_second_start(stream, monkeypatch):
    calls = jpeg_calls(monkeypatch)

    async def go():
        async with ghost_sight.watching(GHOST):
            return ghost_sight.peek(21), ghost_sight.changed_since(21, 99.0), ghost_sight.changed_since(21, 100.0)
    seen, newer, same = asyncio.run(go())
    assert len(Pipeline.made) == 1 and Pipeline.made[0].started == 1
    assert seen.changed is True and seen.at == 100.0                     # a peek is the first look: news
    assert seen.jpeg_b64 == "" and calls == [] and seen.sent == seen.captured == (64, 48)
    assert seen.pixels is Pipeline.made[0].latest_frame.data
    assert newer is True and same is False


def test_a_stream_of_another_display_is_not_this_ones(stream):
    async def go():
        async with ghost_sight.watching(GHOST):
            return ghost_sight.peek(22), ghost_sight.changed_since(22, 0.0)
    assert asyncio.run(go()) == (None, None)


def test_a_stream_with_no_frame_yet_is_unknown_not_unchanged(stream):
    async def go():
        async with ghost_sight.watching(GHOST) as eyes:
            eyes._shared.pipeline.latest_frame = None
            return ghost_sight.peek(21), ghost_sight.changed_since(21, 0.0)
    assert asyncio.run(go()) == (None, None)


def test_a_failed_stream_is_said_so_by_the_reads(stream):
    async def go():
        async with ghost_sight.watching(GHOST) as eyes:
            eyes._shared.pipeline.failure = "the capture was stopped"
            for read in (lambda: ghost_sight.peek(21), lambda: ghost_sight.changed_since(21, 0.0)):
                with pytest.raises(ghost_sight.SightUnavailable, match="the capture was stopped"):
                    read()
            eyes._shared.pipeline.failure = None
    asyncio.run(go())


def test_a_lingering_stream_is_still_read_after_its_last_reader_left(stream):
    async def go():
        async with ghost_sight.watching(GHOST):
            pass
        return ghost_sight.peek(21)                        # linger 60 s: still running
    assert asyncio.run(go()).at == 100.0


# ------------------------------------------------------------------ look without the JPEG
def test_look_without_encoding_gives_the_pixels_and_never_a_jpeg(stream, monkeypatch):
    calls = jpeg_calls(monkeypatch)

    async def go():
        async with ghost_sight.watching(GHOST) as eyes:
            latest = await eyes.look(encode=False)
            eyes._shared.pipeline.latest_frame = frame(105.0)
            fresh = await eyes.look(after=104.0, budget_s=0.05, encode=False)
            same = await eyes.look(after=200.0, budget_s=0.03, encode=False)
            shown = await eyes.look()
            return latest, fresh, same, shown
    latest, fresh, same, shown = asyncio.run(go())
    assert latest.jpeg_b64 == fresh.jpeg_b64 == same.jpeg_b64 == "" and latest.changed and fresh.at == 105.0
    assert same.changed is False and same.at == 105.0
    assert shown.jpeg_b64 and [c["longest"] for c in calls] == [1536]                            # one JPEG, at the shared max side


# ------------------------------------------------------------------ what a model may be shown
def look_at(monkeypatch, painted, do):
    """*do* with the eyes of a running stream whose one way out hands over *painted* (or raises it)."""
    async def of(pipeline):
        assert pipeline is Pipeline.made[0]
        if isinstance(painted, Exception):
            raise painted
        return painted
    monkeypatch.setattr(outgoing_picture, "of", of)

    async def go():
        async with ghost_sight.watching(GHOST) as eyes:
            return await do(eyes)
    return asyncio.run(go())


def half_painted():
    """JARVIS's display, 1440 points along the desk: its left half kept home, its right half 200."""
    from backend.vision.capture_geometry import CaptureGeometry
    pixels = np.zeros((108, 192, 3), np.uint8)
    pixels[:, 96:] = 200
    pixels[::4, 96:] = 160                               # something to see
    return painted_stand_in.painted(pixels, CaptureGeometry(21, (1440.0, 0.0), (1920.0, 1080.0), (192, 108)))


def opened(jpeg: bytes):
    import io
    from PIL import Image
    return np.asarray(Image.open(io.BytesIO(jpeg)))


def test_a_look_for_a_model_gives_the_painted_picture_and_its_pixels_never_the_frames(stream, monkeypatch):
    import base64
    shown = half_painted()
    seen = look_at(monkeypatch, shown, lambda eyes: eyes.look())
    assert seen.pixels is shown.pixels and seen.captured == seen.sent == (192, 108) and seen.at == 100.0
    assert opened(base64.b64decode(seen.jpeg_b64)).shape == (108, 192, 3)


def test_the_part_of_the_display_asked_for_is_what_is_sent(stream, monkeypatch):
    used = []

    async def send(eyes):
        before = eyes._lease.last_activity_mono_ns
        jpeg = await eyes.to_send((2400, 100, 500, 300))
        used.append(eyes._lease.last_activity_mono_ns > before)          # a read is the lease's use
        return jpeg
    part = opened(look_at(monkeypatch, half_painted(), send))
    assert part.shape == (30, 50, 3) and part.mean() > 150 and used == [True]


def test_what_is_judged_empty_is_that_window_and_no_other_part(stream, monkeypatch):
    shown = half_painted()
    shown.pixels[:] = 0
    shown.pixels[:, 100] = 255                           # one column, at the window's left edge
    assert look_at(monkeypatch, shown, lambda eyes: eyes.to_send((2440, 1050, 40, 30)))


@pytest.mark.parametrize("rect", [(1440, 100, 500, 300), (0, 0, 100, 100)])
def test_a_window_all_painted_out_or_not_on_that_display_is_never_sent(stream, monkeypatch, rect):
    with pytest.raises(ghost_sight.SightUnavailable, match="nothing of that window"):
        look_at(monkeypatch, half_painted(), lambda eyes: eyes.to_send(rect))


@pytest.mark.parametrize("ask", [lambda eyes: eyes.look(), lambda eyes: eyes.to_send((1500, 0, 10, 10))])
def test_no_provable_picture_is_said_as_a_display_that_cannot_be_shown(stream, monkeypatch, ask):
    with pytest.raises(ghost_sight.SightUnavailable, match="screen_changed"):
        look_at(monkeypatch, outgoing_picture.NoPicture("screen_changed"), ask)


# ------------------------------------------------------------------ the bounds come from the policy
def test_the_shipped_policy_declares_the_streams_bounds():
    declared = policy_file.section("vision_loop")["ghost_sight"]
    found = ghost_sight._bounds()
    assert (found.first_frame_s, found.first_pause_s, found.linger_s) == (
        float(declared["first_frame_s"]), float(declared["first_pause_s"]), float(declared["linger_s"]))
    assert found.first_frame_s > 0 and found.first_pause_s > 0 and found.linger_s >= 0


def test_the_policys_bounds_are_the_ones_used(stream, declared, monkeypatch):
    from backend.core import adaptive_poll
    asked = []
    real = adaptive_poll.until

    async def until(probe, *, budget_s, first_pause_s, **kw):
        asked.append((budget_s, first_pause_s))
        return await real(probe, budget_s=budget_s, first_pause_s=first_pause_s, **kw)
    monkeypatch.setattr(adaptive_poll, "until", until)
    declared["ghost_sight"] = {"first_frame_s": 0.3, "first_pause_s": 0.015, "linger_s": 0.0}

    async def go():
        async with ghost_sight.watching(GHOST) as eyes:
            await eyes.look(after=0.0, budget_s=0.05, encode=False)
        await asyncio.sleep(0.05)                                        # linger 0: stopped at once
    asyncio.run(go())
    assert asked == [(0.3, 0.015), (0.05, 0.015)]
    assert Pipeline.made[0].stopped == 1 and ghost_sight._STREAMS == {}


def test_a_first_frame_that_never_comes_is_waited_for_only_the_policys_bound(stream, declared):
    import time
    stream.update(first=None)
    declared["ghost_sight"] = {"first_frame_s": 0.15, "first_pause_s": 0.01, "linger_s": 0.0}

    async def go():
        async with ghost_sight.watching(GHOST):
            pass
    began = time.monotonic()
    with pytest.raises(ghost_sight.SightUnavailable, match="no frame came"):
        asyncio.run(go())
    assert 0.1 <= time.monotonic() - began < 1.5 and Pipeline.made[0].stopped == 1


@pytest.mark.parametrize("bad", [None, {}, {"first_frame_s": 1.0, "first_pause_s": 0.01},
                                 {"first_frame_s": 0, "first_pause_s": 0.01, "linger_s": 1},
                                 {"first_frame_s": 1, "first_pause_s": -0.1, "linger_s": 1},
                                 {"first_frame_s": 1, "first_pause_s": 0.01, "linger_s": -1},
                                 {"first_frame_s": "soon", "first_pause_s": 0.01, "linger_s": 1},
                                 {"first_frame_s": True, "first_pause_s": 0.01, "linger_s": 1}])
def test_without_its_bounds_in_the_policy_the_display_is_not_seen_and_nothing_is_started(stream, declared, bad):
    declared["ghost_sight"] = bad

    async def go():
        async with ghost_sight.watching(GHOST):
            pass
    with pytest.raises(ghost_sight.SightUnavailable, match="vision_loop.ghost_sight .* is not in the policy"):
        asyncio.run(go())
    assert Pipeline.made == []


def test_a_stream_whose_bounds_vanish_stops_with_its_last_reader_and_says_why(stream, declared, caplog):
    caplog.set_level(logging.WARNING, logger="backend.core.ghost_sight")

    async def go():
        async with ghost_sight.watching(GHOST):
            declared["ghost_sight"] = None
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert Pipeline.made[0].stopped == 1 and ghost_sight._STREAMS == {}
    assert any("stops with its last reader" in r.getMessage() for r in caplog.records)


def test_no_env_knob_of_the_stream_is_read_any_more():
    from pathlib import Path
    source = Path(ghost_sight.__file__).read_text(encoding="utf-8")
    for gone in ("JARVIS_GHOST_SIGHT_FIRST_FRAME_S", "JARVIS_GHOST_SIGHT_POLL_S", "JARVIS_GHOST_SIGHT_LINGER_S"):
        assert gone not in source, gone


# ------------------------------------------------------------------ which streams run, told as they change (PR2-5b)
def test_a_signal_wakes_every_waiter_at_its_next_step_and_never_ends():
    from backend.vision.ring_commits import Signal

    async def go():
        signal = Signal()
        first, second = signal.watch(), signal.watch()
        seen = first.generation
        a, b = first.waiter(seen), second.waiter(seen)
        assert not a.done() and not b.done()
        signal.tell()
        await asyncio.sleep(0)
        assert a.done() and b.done() and first.generation == seen + 1 and first.ended == ""
        assert signal.watch().waiter(seen).done()                          # a step since: at once
        c = first.waiter(first.generation)
        signal.close()
        await asyncio.sleep(0)
        return c.done()
    assert asyncio.run(go()) is True


def test_the_streams_are_told_after_they_are_registered_and_after_they_are_let_go(stream):
    told: List[tuple] = []

    async def go():
        watch = ghost_sight.streams_changed()
        seen = watch.generation

        def note(_future):
            told.append(ghost_sight.running())                            # read when woken: already as it is
        waiter = watch.waiter(seen)
        waiter.add_done_callback(note)
        async with ghost_sight.watching(GHOST):
            await asyncio.sleep(0)
            assert ghost_sight.geometry_of(21) is GHOST
            seen = watch.generation
            stopped = watch.waiter(seen)
            stopped.add_done_callback(note)
        await ghost_sight.stop_all()
        await asyncio.sleep(0)
        return watch.generation
    assert asyncio.run(go()) == 2
    assert told == [(21,), ()]


def test_a_failed_stream_is_not_running_and_its_drop_is_told(stream):
    async def go():
        async with ghost_sight.watching(GHOST):
            pass
        ghost_sight._STREAMS[21].pipeline.failure = "wedged"
        assert ghost_sight.running() == ()                                 # failed: not to be read
        with pytest.raises(ghost_sight.SightUnavailable):
            ghost_sight.geometry_of(21)
        watch = ghost_sight.streams_changed()
        seen = watch.generation
        async with ghost_sight.watching(GHOST):                            # dropped, then started again
            pass
        return watch.generation - seen
    assert asyncio.run(go()) == 2
    assert ghost_sight.geometry_of(99) is None


def test_reset_wakes_whoever_waited_on_the_old_streams(stream):
    async def go():
        watch = ghost_sight.streams_changed()
        waiter = watch.waiter(watch.generation)
        ghost_sight.reset_for_tests()
        await asyncio.sleep(0)
        return waiter.done(), ghost_sight.streams_changed().generation
    assert asyncio.run(go()) == (True, 0)
