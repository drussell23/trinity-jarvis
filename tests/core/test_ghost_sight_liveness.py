"""Ghost sight and its stream's liveness.

A look that finds nothing newer asks the stream whether it is alive (one
shared, non-destructive check) rather than calling an unchanged display
current on faith; a wedged stream is marked failed so the next reader starts
it again; and a stream the user stopped, or one not authorised, is said --
never started again. Every test fakes the stream.
"""
from __future__ import annotations

import asyncio
import types
from typing import List, Optional

import numpy as np
import pytest

from backend.core import ghost_geometry, ghost_sight
from backend.vision.stream_liveness import Verdict

GHOST = ghost_geometry.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(1440, 0, 1920, 1080),
                                     visible=(1440, 0, 1920, 1080), scale=1.0)


def frame(at: float):
    return types.SimpleNamespace(data=np.zeros((108, 192, 3), dtype=np.uint8), width=192, height=108,
                                 timestamp=at, frame_number=1)


class Liveness:
    def __init__(self, verdict: Verdict) -> None:
        self.verdict, self.checks = verdict, 0

    async def check(self) -> Verdict:
        self.checks += 1
        return self.verdict


class Pipeline:
    made: List["Pipeline"] = []

    def __init__(self, display_id: int) -> None:
        self.display_id = display_id
        self.latest_frame = frame(100.0)
        self.failure: Optional[str] = None
        self.failure_terminal = False
        self.liveness: Optional[Liveness] = None
        self.started = self.stopped = 0
        Pipeline.made.append(self)

    async def start(self):
        self.started += 1

    async def stop(self):
        self.stopped += 1


@pytest.fixture(autouse=True)
def stream(monkeypatch):
    Pipeline.made = []
    ghost_sight.reset_for_tests()
    monkeypatch.setattr(ghost_sight, "_pipeline_for", Pipeline)
    monkeypatch.setattr(ghost_sight, "_bounds", lambda: ghost_sight._Bounds(first_frame_s=0.2, first_pause_s=0.02,
                                                                         linger_s=60.0))
    yield
    ghost_sight.reset_for_tests()


async def look_after(verdict: Verdict):
    async with ghost_sight.watching(GHOST) as eyes:
        live = Liveness(verdict)
        eyes._shared.pipeline.liveness = live
        try:
            return await eyes.look(after=200.0, budget_s=0.01), live
        except ghost_sight.SightUnavailable as exc:
            return exc, live


def test_an_unchanged_display_of_a_live_stream_is_the_latest_picture_unchanged():
    sight, live = asyncio.run(look_after(Verdict(True, "active")))
    assert isinstance(sight, ghost_sight.Sight) and not sight.changed and live.checks == 1


def test_a_wedged_stream_is_said_and_marked_failed_so_the_next_reader_starts_it_again():
    async def go():
        got, live = await look_after(Verdict(False, "active", "wedged: no delivery", recoverable=True))
        first = Pipeline.made[0]
        async with ghost_sight.watching(GHOST):
            pass
        return got, first
    got, first = asyncio.run(go())
    assert isinstance(got, ghost_sight.SightUnavailable) and "wedged" in str(got)
    assert first.failure and not first.failure_terminal
    assert len(Pipeline.made) == 2 and Pipeline.made[1].started == 1


@pytest.mark.parametrize("state, reason", [("user_stopped", "the capture was stopped by the user"),
                                           ("permission_denied", "screen capture is not authorised")])
def test_a_stream_the_user_stopped_or_not_authorised_is_never_started_again(state, reason):
    async def go():
        got, _live = await look_after(Verdict(False, state, reason, terminal=True))
        try:
            async with ghost_sight.watching(GHOST):
                pass
        except ghost_sight.SightUnavailable as exc:
            return got, exc
        return got, None
    got, again = asyncio.run(go())
    assert isinstance(got, ghost_sight.SightUnavailable) and reason in str(got)
    assert again is not None and reason in str(again)
    assert len(Pipeline.made) == 1 and Pipeline.made[0].failure_terminal


def test_a_newer_frame_needs_no_check():
    async def go():
        async with ghost_sight.watching(GHOST) as eyes:
            live = Liveness(Verdict(False, "active", "never asked"))
            eyes._shared.pipeline.liveness = live
            eyes._shared.pipeline.latest_frame = frame(300.0)
            return await eyes.look(after=200.0, budget_s=0.01), live
    sight, live = asyncio.run(go())
    assert sight.changed and live.checks == 0
