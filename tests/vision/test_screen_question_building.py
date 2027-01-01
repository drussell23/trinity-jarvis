"""A look that fails while a part of JARVIS's sight is still being built says so.

Live 2026-12-31 22:35: "can you see my screen" came while the screen capture
extension was being rebuilt after an update; JARVIS said only that the capture
had failed, and the build finished 23 s later.
"""
from __future__ import annotations

import asyncio

import pytest

from backend.core import native_build
from backend.vision import lean_loop, local_vision_client
from backend.vision import screen_question as sq


@pytest.fixture
def unseen(monkeypatch):
    """A screen that cannot be captured, and the names of the artifacts being built."""
    names = set()

    class Loop:
        async def capture_screen(self):
            return None

    class Client:
        enabled = True
    monkeypatch.setattr(lean_loop.LeanVisionLoop, "get_instance", classmethod(lambda cls: Loop()))
    monkeypatch.setattr(local_vision_client, "get_local_vision_client", lambda: Client())
    monkeypatch.setattr(native_build, "building", lambda artifact: artifact.name in names)
    return names


def ask():
    return asyncio.run(sq.answer_about_screen("can you see my screen"))


@pytest.mark.parametrize("name, title", [("fast-capture-stream", "the screen capture extension"),
                                         ("jarvis-sightd", "the sight daemon")])
def test_a_part_still_being_built_is_the_reason_given(unseen, name, title):
    unseen.add(name)
    reply = ask()
    assert reply["success"] is False
    assert reply["response"] == f"I can't see your screen yet: {title} is still being built. Ask me again once it's done."


def test_with_nothing_of_sights_being_built_the_capture_failed(unseen):
    unseen.add("jarvis-hud")
    assert ask()["response"] == "I tried to look, but I couldn't capture your screen."
