"""What the one way out asks of a stream: is it readable, a reader of its own, a picture taken now."""
from __future__ import annotations

from types import SimpleNamespace as NS

import pytest

from backend.core import capture_gate
from backend.vision import shm_frame_reader
from backend.vision.realtime.frame_pipeline import FramePipeline
from backend.vision.vision_activator import VisionActivator


def pipeline(**said) -> FramePipeline:
    made = object.__new__(FramePipeline)
    made.__dict__.update({"_display_id": 7, "_window_id": 0, "_native_stream": NS(take_now=lambda: None),
                          "supervisor": NS(readable=True), "_ring": "/a-ring", "_wake_dir": "/wake", **said})
    return made


def test_it_says_what_it_streams():
    assert (pipeline().display_id, pipeline().window_id, pipeline(_window_id=9).window_id) == (7, 0, 9)


@pytest.mark.parametrize("said, expected", [
    ({}, True), ({"_native_stream": None}, False), ({"supervisor": None}, False),
    ({"supervisor": NS(readable=False)}, False)])
def test_it_is_readable_only_while_it_runs_and_its_supervisor_trusts_it(said, expected):
    assert pipeline(**said).readable is expected


@pytest.mark.parametrize("opens", [True, False])
def test_each_task_gets_an_open_reader_of_its_own_or_none(monkeypatch, opens):
    made = []

    class Reader:
        def __init__(self, ring, wake_dir):
            made.append((ring, wake_dir))

        def open(self):
            return opens
    monkeypatch.setattr(shm_frame_reader, "ShmFrameReader", Reader)
    one, two = pipeline().new_reader(), pipeline().new_reader()
    assert made == [("/a-ring", "/wake")] * 2
    assert (one is not two and isinstance(one, Reader)) if opens else (one is None and two is None)


def test_a_picture_taken_now_is_asked_of_the_running_stream_and_never_while_paused(monkeypatch):
    asked = []
    streaming = pipeline(_native_stream=NS(take_now=lambda: asked.append("taken")))
    streaming.take_now()
    pipeline(_native_stream=None).take_now()                  # stopped meanwhile: nothing to ask
    assert asked == ["taken"]

    def paused(site):
        raise capture_gate.CapturePaused(site)
    monkeypatch.setattr(capture_gate, "may_capture", paused)
    with pytest.raises(capture_gate.CapturePaused):
        streaming.take_now()
    assert asked == ["taken"]


def test_the_running_main_display_stream_is_told_without_starting_one():
    owner = object.__new__(VisionActivator)
    owner._frame_pipeline = None
    assert owner.running is None
    owner._frame_pipeline = "the stream"
    assert owner.running == "the stream"
