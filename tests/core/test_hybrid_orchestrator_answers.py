"""The hybrid orchestrator never makes an answer up.

It runs one kind of model, the YOLO detectors. For a "Claude Vision" or an embedding model it used to
return "[Vision model ... would process the query]" as a success, which a caller read as what was on
the screen (found 2026-12-29). A model nothing here runs is now refused, before anything is loaded.
"""
from __future__ import annotations

import asyncio
import base64
import io
import sys
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from backend.core.hybrid_orchestrator import HybridOrchestrator

YOLO = SimpleNamespace(name="yolov8m", model_type="vision")


def _run(model, query="what is on my screen", manager=None, **more):
    manager = manager or SimpleNamespace(get_model=AsyncMock(return_value=object()))
    orchestrator = HybridOrchestrator.__new__(HybridOrchestrator)
    return asyncio.run(orchestrator._execute_with_model(model, query, manager, **more)), manager


@pytest.mark.parametrize("name, kind", [
    ("claude_vision", "vision"), ("semantic_search", "embedding"), ("claude", "llm"), ("wake", "voice"),
    ("yolov8m", "llm"),
])
def test_a_model_nothing_here_runs_is_refused_before_it_is_loaded(name, kind):
    said, manager = _run(SimpleNamespace(name=name, model_type=kind))
    assert said["success"] is False and said["text"] == "" and name in said["error"]
    manager.get_model.assert_not_awaited()


def _detector(monkeypatch, found=(), error=None):
    seen = []

    async def detect(image):
        seen.append(image)
        if error:
            raise error
        return SimpleNamespace(detections=list(found))
    module = ModuleType("vision.yolo_vision_detector")
    module.get_yolo_detector = lambda: SimpleNamespace(detect_ui_elements=detect)
    monkeypatch.setitem(sys.modules, "vision.yolo_vision_detector", module)
    return seen


def _picture():
    out = io.BytesIO()
    Image.new("RGB", (3, 2)).save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


BUTTON = SimpleNamespace(class_name="button", confidence=0.9, bbox=SimpleNamespace(x=1, y=2, width=3, height=4))


@pytest.mark.parametrize("given", ["in the query", "beside it"])
def test_a_detector_still_answers_with_what_it_found(monkeypatch, given):
    seen = _detector(monkeypatch, [BUTTON])
    part = {"type": "image", "source": {"data": _picture()}}
    said, manager = (_run(YOLO, [{"type": "text", "text": "find"}, part]) if given == "in the query"
                     else _run(YOLO, "find", image_data=_picture()))
    assert said == {"success": True, "text": "Detected 1 objects", "model": "yolov8m", "detections": [
        {"class": "button", "confidence": 0.9, "bbox": {"x": 1, "y": 2, "width": 3, "height": 4}}]}
    assert seen[0].size == (3, 2)
    manager.get_model.assert_awaited_once_with("yolov8m", required_by="orchestrator")


def test_a_picture_already_open_is_used_as_it_is(monkeypatch):
    seen, picture = _detector(monkeypatch), Image.new("RGB", (5, 5))
    assert _run(YOLO, "find", image_data=picture)[0]["success"] is True
    assert seen == [picture]


@pytest.mark.parametrize("query, error, expect", [
    ("no picture here", None, "No image data"), ([{"type": "text", "text": "x"}], None, "No image data"),
    ([{"type": "image", "source": {"data": _picture()}}], RuntimeError("boom"), "boom"),
])
def test_a_detector_that_cannot_answer_says_why(monkeypatch, query, error, expect):
    _detector(monkeypatch, error=error)
    said, _ = _run(YOLO, query)
    assert said["success"] is False and expect in said["error"]


def test_a_detector_that_will_not_load_says_so():
    said, _ = _run(YOLO, manager=SimpleNamespace(get_model=AsyncMock(return_value=None)))
    assert said == {"success": False, "error": "Failed to load yolov8m"}
