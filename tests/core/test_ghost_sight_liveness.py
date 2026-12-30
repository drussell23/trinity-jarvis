"""Ghost sight reads its stream's state from the stream's one owner.

A look that finds nothing newer asks the pipeline's supervisor to judge the
stream (one shared request; nothing is changed by asking) rather than calling
an unchanged display current on faith. The reader never marks the stream
failed or starts another: a wedged stream is the supervisor's to restart, and
one it ended (the user stopped it, not authorised) is said by the pipeline and
never started again. Every test fakes the stream.
"""
from __future__ import annotations

import asyncio
import types
from typing import List, Optional

import numpy as np
import pytest

from backend.core import ghost_geometry, ghost_sight
from backend.vision import outgoing_picture
from backend.vision.stream_supervisor import Phase
from tests.support import painted_stand_in

GHOST = ghost_geometry.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(1440, 0, 1920, 1080),
                                     visible=(1440, 0, 1920, 1080), scale=1.0)


def frame(at: float):
    return types.SimpleNamespace(data=np.zeros((108, 192, 3), dtype=np.uint8), width=192, height=108,
                                 timestamp=at, frame_number=1)


class Supervisor:
    """The pipeline's supervisor as a reader sees it: a phase, why, and a request to judge."""

    def __init__(self, pipeline: "Pipeline", phase: Phase, why: str = "") -> None:
        self.pipeline, self.settles_on, self.why, self.asked = pipeline, phase, why, 0
        self.phase = Phase.ACTIVE

    @property
    def readable(self) -> bool:
        return self.phase is Phase.ACTIVE

    async def request_probe(self) -> Phase:
        self.asked += 1
        self.phase = self.settles_on
        if self.phase is Phase.TERMINATED:         # as the pipeline's capture task says an ended stream
            self.pipeline.failure, self.pipeline.failure_terminal = self.why, True
        return self.phase


class Pipeline:
    made: List["Pipeline"] = []

    def __init__(self, display_id: int) -> None:
        self.display_id = display_id
        self.latest_frame = frame(100.0)
        self.failure: Optional[str] = None
        self.failure_terminal = False
        self.supervisor: Optional[Supervisor] = None
        self.started = self.stopped = 0
        Pipeline.made.append(self)

    async def start(self):
        self.started += 1

    async def stop(self):
        self.stopped += 1


@pytest.fixture(autouse=True)
def stream(monkeypatch):
    monkeypatch.setattr(outgoing_picture, "of", painted_stand_in.of)
    Pipeline.made = []
    ghost_sight.reset_for_tests()
    monkeypatch.setattr(ghost_sight, "_pipeline_for", Pipeline)
    monkeypatch.setattr(ghost_sight, "_bounds", lambda: ghost_sight._Bounds(first_frame_s=0.2, first_pause_s=0.02,
                                                                         linger_s=60.0))
    yield
    ghost_sight.reset_for_tests()


async def look_after(phase: Phase, why: str = ""):
    async with ghost_sight.watching(GHOST) as eyes:
        pipeline = eyes._shared.pipeline
        pipeline.supervisor = supervisor = Supervisor(pipeline, phase, why)
        try:
            return await eyes.look(after=200.0, budget_s=0.01), supervisor
        except ghost_sight.SightUnavailable as exc:
            return exc, supervisor


def test_an_unchanged_display_of_a_live_stream_is_the_latest_picture_unchanged():
    sight, supervisor = asyncio.run(look_after(Phase.ACTIVE))
    assert isinstance(sight, ghost_sight.Sight) and not sight.changed and supervisor.asked == 1


def test_a_wedged_stream_is_said_but_left_to_its_supervisor_no_reader_marks_it_or_starts_another():
    async def go():
        got, _ = await look_after(Phase.STALLED_RECOVERING, "wedged: no delivery")
        first = Pipeline.made[0]
        async with ghost_sight.watching(GHOST):
            pass
        return got, first
    got, first = asyncio.run(go())
    assert isinstance(got, ghost_sight.SightUnavailable) and "wedged" in str(got)
    assert first.failure is None and not first.failure_terminal
    assert len(Pipeline.made) == 1                     # the same stream: its supervisor restarts it


def test_a_stream_paused_off_screen_is_said_as_paused_not_failed():
    got, _ = asyncio.run(look_after(Phase.PAUSED_OFFSCREEN, ""))
    assert isinstance(got, ghost_sight.SightUnavailable) and "paused_offscreen" in str(got)
    assert Pipeline.made[0].failure is None


@pytest.mark.parametrize("reason", ["the capture was stopped by the user", "screen capture is not authorised"])
def test_a_stream_the_user_stopped_or_not_authorised_is_never_started_again(reason):
    async def go():
        got, _ = await look_after(Phase.TERMINATED, reason)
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
            pipeline = eyes._shared.pipeline
            pipeline.supervisor = supervisor = Supervisor(pipeline, Phase.TERMINATED, "never asked")
            pipeline.latest_frame = frame(300.0)
            return await eyes.look(after=200.0, budget_s=0.01), supervisor
    sight, supervisor = asyncio.run(go())
    assert sight.changed and supervisor.asked == 0
