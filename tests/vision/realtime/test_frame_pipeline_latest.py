"""The pipeline keeps the latest changed frame -- no queue (Memory Sovereign A2).

A reader asks for what the screen shows now; nothing read the queue the
pipeline used to fill with every frame (``get_frame`` had no caller), so it
held up to ten whole frames for nobody.
"""
from __future__ import annotations

import asyncio
import logging

import numpy as np
import pytest

from backend.vision.realtime.frame_pipeline import FrameData, FramePipeline


@pytest.fixture
def pipeline():
    return FramePipeline(use_sck=False, motion_detect=False)


def _make_frame(n: int) -> FrameData:
    return FrameData(
        data=np.zeros((100, 100, 3), dtype=np.uint8),
        width=100, height=100,
        timestamp=float(n), frame_number=n,
    )


def test_latest_frame_is_none_initially(pipeline):
    assert pipeline.latest_frame is None


def test_latest_frame_updates_when_kept(pipeline):
    frame = _make_frame(1)
    pipeline._keep_frame(frame)
    assert pipeline.latest_frame is frame


def test_latest_frame_is_most_recent(pipeline):
    for n in (1, 2, 3):
        pipeline._keep_frame(_make_frame(n))
    assert pipeline.latest_frame.frame_number == 3


def test_there_is_no_frame_queue_and_no_way_to_ask_for_a_backlog(pipeline):
    assert not hasattr(pipeline, "_frame_queue")
    assert not hasattr(pipeline, "get_frame")
    with pytest.raises(TypeError):
        FramePipeline(use_sck=False, max_queue_size=3)          # the knob went with the queue


def test_a_kept_frame_holds_only_itself(pipeline):
    """Ten frames kept: only the last is referenced by the pipeline."""
    frames = [_make_frame(n) for n in range(10)]
    for frame in frames:
        pipeline._keep_frame(frame)
    held = [v for v in vars(pipeline).values() if isinstance(v, FrameData)]
    assert held == [frames[-1]]


def test_deliver_hands_the_frame_to_every_subscriber_sync_and_async(pipeline):
    got = []

    def sync_sub(data, number, at):
        got.append(("sync", number, at))

    async def async_sub(data, number, at):
        got.append(("async", number, at))
    pipeline.subscribe(sync_sub)
    pipeline.subscribe(async_sub)
    frame = _make_frame(7)
    asyncio.run(pipeline._deliver(frame))
    assert got == [("sync", 7, 7.0), ("async", 7, 7.0)]
    assert pipeline.latest_frame is frame


def test_a_failing_subscriber_is_said_once_and_never_stops_the_others(pipeline, caplog):
    got = []

    def broken(*_):
        raise ValueError("bad module")

    def fine(data, number, at):
        got.append(number)
    pipeline.subscribe(broken)
    pipeline.subscribe(fine)

    async def go():
        for n in range(3):
            await pipeline._deliver(_make_frame(n))
    with caplog.at_level(logging.DEBUG, logger="backend.vision.realtime.frame_pipeline"):
        asyncio.run(go())
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING and "bad module" in r.getMessage()]
    again = [r for r in caplog.records if r.levelno == logging.DEBUG and "failed again" in r.getMessage()]
    assert got == [0, 1, 2]
    assert len(warnings) == 1 and "broken" in warnings[0].getMessage()
    assert len(again) == 2


def test_a_cancelled_delivery_is_not_swallowed(pipeline):
    async def stalls(*_):
        await asyncio.Event().wait()
    pipeline.subscribe(stalls)

    async def go():
        task = asyncio.ensure_future(pipeline._deliver(_make_frame(1)))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    asyncio.run(go())
