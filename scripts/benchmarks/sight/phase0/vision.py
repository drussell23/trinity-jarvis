"""vision -- the recogniser, asked for more than its text: where each line is, and on what it ran.

The request is the production one (``ocr_adapter._text_request``, at the level
``JARVIS_VISION_OCR_LEVEL`` names), so what is timed here is what a live
session runs. Which compute device a request ran on cannot be read back after
the fact; what the OS does say is which devices each stage of a request MAY
use and which is set, and a request can be told to use one. So the audit is:
the devices offered, the one set by default, and the time on each device
forced in turn beside the time left to the OS.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Tuple

import numpy as np

from .. import level2
from ..settings import Refused

Box = Tuple[float, float, float, float]
AUTOMATIC = "automatic"
INDISTINCT = "indistinct"


@dataclass(frozen=True)
class Line:
    text: str
    box: Box                         # fractions of the picture, from its BOTTOM-left
    confidence: float


def _adapter() -> Any:
    from backend.vision import ocr_adapter

    if not ocr_adapter._load_vision_framework():
        raise Refused("the Vision framework did not load: nothing can be recognised here")
    return ocr_adapter


def request(level: str) -> Any:
    """The production text request at *level* (``fast`` / ``accurate``)."""
    adapter = _adapter()
    with level2.recognition_level(level):
        return adapter._text_request()


def _line(observation: Any) -> Any:
    candidates = observation.topCandidates_(1)
    if not candidates or len(candidates) == 0:
        return None
    box = observation.boundingBox()
    return Line(str(candidates[0].string()), (float(box.origin.x), float(box.origin.y), float(box.size.width),
                                              float(box.size.height)), float(candidates[0].confidence()))


def read(asked: Any, bgra: np.ndarray) -> Tuple[List[Line], float]:
    """The lines *asked* (a request) finds in the pixels, top line first, and the milliseconds
    the recognition took (the picture is wrapped before the clock starts: no encoding)."""
    image = level2.cgimage(bgra)
    # No options, and never a Python dict: on macOS 27.3.1 with PyObjC 12.2.1 even an empty one makes
    # every request raise "NSInvalidArgumentException - key does not exist" (measured 2026-12-28).
    # ``ocr_adapter.recognize_cgimage`` had that fault; it now passes the framework's own empty
    # dictionary. Neither names an option, so the recognition asked for is the same.
    handler = _adapter()._vision_modules["VNImageRequestHandler"].alloc().initWithCGImage_options_(image, None)
    started = time.perf_counter_ns()
    handler.performRequests_error_([asked], None)
    took = round((time.perf_counter_ns() - started) / 1e6, 3)
    lines = [line for line in map(_line, asked.results() or []) if line is not None]
    return sorted(lines, key=lambda line: (-(line.box[1] + line.box[3]), line.box[0])), took


def said(lines: List[Line]) -> str:
    return " ".join(line.text for line in lines)


def _name(device: Any) -> str:
    return str(device.className()) if device is not None else AUTOMATIC


def offered(asked: Any) -> Dict[str, List[str]]:
    """Per stage of *asked*, the devices it may run on (their class names); {} when this OS does not say."""
    ask = getattr(asked, "supportedComputeStageDevicesAndReturnError_", None)
    if ask is None:
        return {}
    found = ask(None)
    stages = found[0] if isinstance(found, tuple) else found
    return {str(stage): [_name(device) for device in devices] for stage, devices in dict(stages or {}).items()}


def chosen(asked: Any) -> Dict[str, str]:
    """Per stage, the device set on *asked* (``automatic``: left to the OS)."""
    return {stage: _name(asked.computeDeviceForComputeStage_(stage)) for stage in offered(asked)}


def forced(asked: Any, class_name: str) -> List[str]:
    """Tell *asked* to use the device of *class_name* on every stage that offers it; the stages told."""
    ask = getattr(asked, "supportedComputeStageDevicesAndReturnError_", None)
    found = ask(None) if ask is not None else None
    stages = (found[0] if isinstance(found, tuple) else found) or {}
    told = []
    for stage, devices in dict(stages).items():
        match = next((device for device in devices if _name(device) == class_name), None)
        if match is not None:
            asked.setComputeDevice_forComputeStage_(match, stage)
            told.append(str(stage))
    return told


def nearest(default_ms: float, by_device: Mapping[str, float], apart: float) -> str:
    """The device whose time is closest to the time left to the OS: '' when none was timed, and
    ``indistinct`` unless the next closest is farther off by more than *apart* (a share of the
    time left to the OS). Devices that all take the same time say nothing about which was used."""
    ranked = sorted(by_device, key=lambda name: abs(by_device[name] - default_ms))
    if len(ranked) < 2:
        return ranked[0] if ranked else ""
    gap = abs(by_device[ranked[1]] - default_ms) - abs(by_device[ranked[0]] - default_ms)
    return ranked[0] if gap > apart * default_ms else INDISTINCT


__all__ = ["AUTOMATIC", "Box", "INDISTINCT", "Line", "chosen", "forced", "nearest", "offered", "read", "request", "said"]
