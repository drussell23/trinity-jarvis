"""Every vision caller asks the ONE vision client (backend.vision.local_vision_
client): the Mind picks the model and applies the spending switch. Three
callers named Qwen3-VL-235B in code and called DoubleWord themselves -- one of
them told a TEXT model a screenshot was attached and sent none (2026-11-14:
the 235B answered in 43-58 s; the Mind now serves Qwen3.6-35B in ~2 s)."""
from __future__ import annotations

import ast
import asyncio
import base64
import io
import pathlib
from typing import Any, List

import numpy as np
import pytest

from backend.vision import local_vision_client as lvc

REPO = pathlib.Path(__file__).resolve().parents[2]


def _png() -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (8, 8), "white").save(buf, "PNG")
    return buf.getvalue()


class _Client:
    """The vision client, scripted: what it was shown, what it answers."""

    def __init__(self, answer: Any = None, *, enabled: bool = True, delay: float = 0.0):
        self.answer = answer or lvc.VisionAnswer(ok=True, text="It shows a chat list.", model="mind")
        self.enabled, self.delay, self.model = enabled, delay, "jarvis-prime"
        self.asked: List[dict] = []

    async def describe(self, image, prompt, *, max_tokens=300, priority=None, role=None):
        self.asked.append({"image": image, "prompt": prompt, "priority": priority, "max_tokens": max_tokens})
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.answer


@pytest.fixture
def client(monkeypatch):
    c = _Client()
    monkeypatch.setattr(lvc, "get_local_vision_client", lambda: c)
    return c


# -- the tool-use screen analyzer: the screenshot itself is sent -----------------------

def _analyzer():
    from backend.hud.tool_use_orchestrator import ToolUseOrchestrator

    orch = ToolUseOrchestrator.__new__(ToolUseOrchestrator)
    return orch._make_vision_analyzer()


def test_the_screen_analyzer_sends_the_screenshot_to_the_vision_model(client):
    png = _png()
    text = asyncio.run(_analyzer()("What is on screen?", base64.b64encode(png).decode()))
    assert text == "It shows a chat list."
    assert client.asked[0]["image"] == png and client.asked[0]["priority"] == "foreground"


def test_a_screen_that_could_not_be_read_raises_rather_than_reading_as_an_analysis(monkeypatch):
    c = _Client(lvc.VisionAnswer(ok=False, error="http_503"))
    monkeypatch.setattr(lvc, "get_local_vision_client", lambda: c)
    with pytest.raises(RuntimeError, match="http_503"):
        asyncio.run(_analyzer()("x", base64.b64encode(_png()).decode()))


# -- the computer-use planner's System 1 ------------------------------------------------

# -- the vision reflex ------------------------------------------------------------------

def test_the_reflex_reads_its_frame_through_the_vision_client(client):
    from backend.vision.vision_reflex import VisionReflexCompiler

    reflex = VisionReflexCompiler.__new__(VisionReflexCompiler)
    png = _png()
    assert asyncio.run(reflex._read_frame(base64.b64encode(png).decode())) == "It shows a chat list."
    assert client.asked[0]["image"] == png
    client.answer = lvc.VisionAnswer(ok=False, error="disabled")
    assert asyncio.run(reflex._read_frame(base64.b64encode(png).decode())) is None


# -- no vision model is named in code ---------------------------------------------------

def test_no_vision_model_is_named_in_the_assistants_code():
    """Which model sees is the Mind's (J-Prime's DOUBLEWORD_VISION_MODEL).
    A model id in a string literal is a second answer to that question.
    O+V (backend/core/ouroboros) is outside this: its vision sensor and visual
    VERIFY record "qwen3-vl-235b" as the evidence LABEL when an answer names
    no model -- a schema its own graduation tests pin -- and call nothing."""
    offenders = []
    for path in (REPO / "backend").rglob("*.py"):
        rel = path.relative_to(REPO).as_posix()
        if rel.startswith("backend/core/ouroboros/") or "/venv/" in rel:
            continue
        try:
            tree = ast.parse(path.read_text(errors="replace"))
        except SyntaxError:
            continue
        # Prose (docstrings) may tell the history; only a value can choose.
        prose = {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant)}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose
                    and "qwen3-vl" in node.value.lower()):
                offenders.append(f"{rel}:{node.lineno}")
    assert not offenders, offenders
