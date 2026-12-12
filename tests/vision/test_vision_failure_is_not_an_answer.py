"""A vision failure is reported as a failure, never spoken as what the screen
shows.

Live log 2026-10-19 21:35-21:38: with the vision lane failing, every screen
request came back as "I'm having temporary difficulty..." (breaker open) or a
randomly generated "mock" reading ("I can see your battery is at 57%") -- as a
successful answer. The continuous analyzer would have recorded that as an
analysis, and the error path asked the vision model to explain an error with
no image at all (``bad_image: 'NoneType' ... __array_interface__``), which
itself tripped the breaker guarding real analyses.
"""

from __future__ import annotations

import asyncio

import pytest
from PIL import Image

pytest.importorskip("numpy")

from backend.api.pure_vision_intelligence import (  # noqa: E402
    PureVisionIntelligence,
    VisionCircuitBreaker,
)
from backend.vision.local_vision_client import VisionUnavailable  # noqa: E402


class _Client:
    def __init__(self, error: Exception | None = None) -> None:
        self.error = error
        self.images = []

    async def analyze_image_with_prompt(self, image, prompt, max_tokens=500):
        self.images.append(image)
        if self.error is not None:
            raise self.error
        return {"content": "a terminal with a failing test"}


def _intelligence(client) -> PureVisionIntelligence:
    intel = PureVisionIntelligence(client, enable_multi_space=False)
    intel._circuit_breaker = VisionCircuitBreaker(failure_threshold=2, recovery_timeout=60.0)
    return intel


def _frame() -> Image.Image:
    return Image.new("RGB", (64, 64), (30, 30, 30))


def test_a_model_error_raises_instead_of_inventing_a_reading():
    intel = _intelligence(_Client(VisionUnavailable("bad_image", "jarvis-vision:8b")))
    with pytest.raises(VisionUnavailable):
        asyncio.run(intel._get_claude_vision_response(_frame(), "battery level?"))
    assert not hasattr(intel, "_get_mock_response")


def test_an_open_breaker_raises_and_does_not_call_the_model():
    client = _Client(RuntimeError("connection refused"))
    intel = _intelligence(client)

    async def run():
        for _ in range(2):
            with pytest.raises(VisionUnavailable):
                await intel._get_claude_vision_response(_frame(), "what is on screen?")
        with pytest.raises(VisionUnavailable, match="circuit open"):
            await intel._get_claude_vision_response(_frame(), "what is on screen?")

    asyncio.run(run())
    assert len(client.images) == 2, "the open breaker still called the model"


def test_no_client_is_unavailable_not_mocked():
    intel = _intelligence(None)
    with pytest.raises(VisionUnavailable):
        asyncio.run(intel._get_claude_vision_response(_frame(), "can you see my screen?"))


def test_a_real_answer_still_comes_back():
    intel = _intelligence(_Client())
    answer = asyncio.run(intel._get_claude_vision_response(_frame(), "what is on screen?"))
    assert answer["response"] == "a terminal with a failing test"


# ---------------------------------------------------------------------------
# The handler
# ---------------------------------------------------------------------------

def _handler(intelligence=None):
    from backend.api.vision_command_handler import VisionCommandHandler

    handler = VisionCommandHandler.__new__(VisionCommandHandler)
    handler.intelligence = intelligence
    handler.monitoring_active = False
    return handler


def test_the_error_reply_never_asks_a_vision_model():
    client = _Client()
    handler = _handler(_intelligence(client))
    reply = asyncio.run(handler._get_error_response("screenshot_failed", "what's on my screen?"))
    assert reply["error"] and reply["response"]
    assert client.images == [], "an error reply sent an image-less request to the vision model"


def test_describe_screen_reports_an_unavailable_lane_as_a_failure():
    class _Down:
        async def understand_and_respond(self, screenshot, query, *, about_frame=False):
            raise VisionUnavailable("circuit open after 3 failures; next probe within 60s")

    handler = _handler(_Down())
    result = asyncio.run(handler.describe_screen({"query": "describe", "screenshot": _frame()}))
    assert not result.success
    assert result.error == "vision_lane_unavailable"


def test_describe_screen_success_rearms_the_outage_report():
    class _Up:
        async def understand_and_respond(self, screenshot, query, *, about_frame=False):
            return "a desktop"

    handler = _handler(_Up())
    handler._vision_lane_unavailable_reported = "earlier outage"
    result = asyncio.run(handler.describe_screen({"query": "describe", "screenshot": _frame()}))
    assert result.success and result.description == "a desktop"
    assert handler._vision_lane_unavailable_reported is None


def test_cached_capture_comes_from_the_vision_cortex_pipeline(monkeypatch):
    """Before: the cache was read through the published vision_analyzer, a
    ghost on a host without the Claude analyzer, so it was always empty."""
    import time

    import numpy as np

    from backend.vision.realtime.frame_pipeline import FrameData
    from backend.vision.realtime.vision_cortex import VisionCortex

    cortex = VisionCortex()

    class _Pipeline:
        latest_frame = FrameData(
            data=np.zeros((9, 16, 3), dtype=np.uint8), width=16, height=9,
            timestamp=time.time(), frame_number=1,
        )

    cortex._frame_pipeline = _Pipeline()
    VisionCortex.set_instance(cortex)
    try:
        handler = _handler()
        handler.vision_manager = None
        frame = handler._get_cached_capture()
        assert isinstance(frame, Image.Image) and frame.size == (16, 9)

        # Older than the cortex's own perception interval: stale.
        _Pipeline.latest_frame = FrameData(
            data=np.zeros((9, 16, 3), dtype=np.uint8), width=16, height=9,
            timestamp=time.time() - cortex.perception_interval - 1.0, frame_number=2,
        )
        assert handler._get_cached_capture() is None
    finally:
        VisionCortex.set_instance(None)


# ---------------------------------------------------------------------------
# A frame the caller owns is what the model is shown
# ---------------------------------------------------------------------------

_CONTINUOUS_PROMPT = (
    "Analyze the current screen and provide:\n1. Currently active application\n"
    "2. Key UI elements visible\n5. What the user appears to be doing"
)


def _routed(monkeypatch, about_frame):
    """Run understand_and_respond with the multi-space detector saying yes
    (as it did live for the continuous prompt); report which route ran and
    what the vision client was shown."""
    client = _Client()
    intel = PureVisionIntelligence(client, enable_multi_space=True)
    intel._circuit_breaker = VisionCircuitBreaker(failure_threshold=2, recovery_timeout=60.0)
    intel.context_bridge = None
    monkeypatch.setattr(intel, "_should_use_multi_space", lambda q: True)
    routes = []

    async def window_titles_only(screenshot, query):
        routes.append("multi_space")
        return "From window data: 2 spaces, 7 windows"

    monkeypatch.setattr(intel, "_multi_space_understand_and_respond", window_titles_only)
    frame = _frame()
    answer = asyncio.run(intel.understand_and_respond(frame, _CONTINUOUS_PROMPT,
                                                      about_frame=about_frame))
    return routes, client.images, frame, answer


def test_a_frame_handed_in_to_be_described_reaches_the_model(monkeypatch):
    """2026-10-19 22:42-22:45: five continuous analyses, every one
    "[FAST PATH] Multi-space query without screenshot capture - using window
    data" -- the frame the analyzer passed in was never shown to the model."""
    routes, images, frame, answer = _routed(monkeypatch, about_frame=True)
    assert routes == [] and images == [frame]
    assert answer == "a terminal with a failing test"


def test_an_open_question_keeps_its_multi_space_route(monkeypatch):
    """A user's "which desktop has Chrome?" still needs every space's window
    data even when the capture returned one image: scope stays the caller's
    to declare, not inferred from a single frame."""
    routes, images, _frame_, _answer = _routed(monkeypatch, about_frame=False)
    assert routes == ["multi_space"] and images == []


def test_describe_screen_declares_the_frame_its_subject():
    seen = {}

    class _Recorder:
        async def understand_and_respond(self, screenshot, query, *, about_frame=False):
            seen["about_frame"] = about_frame
            return "a desktop"

    handler = _handler(_Recorder())
    asyncio.run(handler.describe_screen({"query": "describe", "screenshot": _frame()}))
    assert seen == {"about_frame": True}
