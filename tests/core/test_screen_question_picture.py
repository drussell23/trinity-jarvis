"""What is on my screen?" -- the picture asked about is the painted one, or the user is told there is none."""
from __future__ import annotations

import asyncio
import base64
from types import SimpleNamespace as NS

import numpy as np
import pytest

from backend.api.unified_command_processor import UnifiedCommandProcessor
from backend.core import painted_pictures, prime_client
from backend.vision import outgoing_picture
from tests.support.painted_stand_in import painted


@pytest.fixture
def asked(monkeypatch):
    """The pictures the model was sent; nothing is spoken."""
    from backend.core.supervisor import unified_voice_orchestrator
    pictures = []

    async def ask(*, image_base64, **_how):
        pictures.append(image_base64)
        return NS(content="a form", source="mind_vision")

    async def say(*_a, **_k):
        return None
    monkeypatch.setattr(prime_client, "get_prime_client", lambda: NS(send_vision_request=ask))
    monkeypatch.setattr(unified_voice_orchestrator, "safe_say", say)
    monkeypatch.delenv("JARVIS_SCREENSHOT_MAX_DIM", raising=False)
    return pictures


def question(**how):
    return asyncio.run(UnifiedCommandProcessor._handle_screen_observation(
        object.__new__(UnifiedCommandProcessor), "what is on my screen", **how))


def shows(monkeypatch):
    async def shown():
        return painted(np.zeros((900, 2880, 3), np.uint8))
    monkeypatch.setattr(outgoing_picture, "of_main_display", shown)


@pytest.mark.parametrize("declared, size", [(None, (1536, 480)), ("300", (300, 94))])
def test_it_is_made_as_small_as_the_setting_says(asked, monkeypatch, declared, size):
    import io

    from PIL import Image
    if declared:
        monkeypatch.setenv("JARVIS_SCREENSHOT_MAX_DIM", declared)
    shows(monkeypatch)
    question()
    assert Image.open(io.BytesIO(base64.b64decode(asked[0]))).size == size


@pytest.mark.parametrize("left, given", [(None, 8.0), (30.0, 25.0), (4.0, 2.0)])
def test_the_picture_is_waited_for_only_as_long_as_the_turn_can_spare(asked, monkeypatch, left, given):
    from backend.api import unified_command_processor as ucp
    waits, real = [], asyncio.wait_for

    async def wait_for(work, timeout):
        waits.append(timeout)
        return await real(work, 5)
    shows(monkeypatch)
    monkeypatch.setattr(ucp.time, "monotonic", lambda: 1000.0)
    monkeypatch.setattr(ucp.asyncio, "wait_for", wait_for)
    question(deadline=None if left is None else 1000.0 + left)
    assert waits[0] == given


def test_when_the_first_model_cannot_answer_claude_is_shown_the_same_painted_picture(asked, monkeypatch):
    from backend.core import frame_gate, voice_brain_lane
    sent = []

    async def refuses(**_how):
        raise RuntimeError("not there")

    async def claude(job, *, max_tokens, messages):
        sent.append((job, messages))
        return "a form"
    shows(monkeypatch)
    monkeypatch.setattr(prime_client, "get_prime_client", lambda: NS(send_vision_request=refuses))
    monkeypatch.setattr(frame_gate, "require_payload_egress", lambda caller, messages: (caller, messages))
    monkeypatch.setattr(voice_brain_lane, "claude_message", claude)
    assert question()["response"] == "a form"
    [(job, (caller, [message]))] = sent
    picture, words = message["content"]
    assert job == caller == "screen_observation" and message["role"] == "user" and words["type"] == "text"
    assert picture["type"] == "image" and picture["source"]["type"] == "base64"
    assert picture["source"]["media_type"] == "image/png"
    assert painted_pictures.all_painted([base64.b64decode(picture["source"]["data"])])


def test_the_model_is_asked_about_the_painted_picture(asked, monkeypatch):
    async def shown():
        return painted(np.zeros((900, 2880, 3), np.uint8))
    monkeypatch.setattr(outgoing_picture, "of_main_display", shown)
    answer = question()
    assert answer["success"] is True and answer["response"] == "a form" and len(asked) == 1
    assert painted_pictures.all_painted([base64.b64decode(asked[0])])


def test_without_a_provable_picture_the_user_is_told_and_no_model_is_asked(asked, monkeypatch):
    async def none():
        raise outgoing_picture.NoPicture("screen_changed")
    monkeypatch.setattr(outgoing_picture, "of_main_display", none)
    answer = question()
    assert answer["success"] is False and "screen_changed" in answer["error"] and asked == []
