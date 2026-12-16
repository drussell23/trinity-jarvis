"""crops -- the changed regions of a kept frame, cut out at the resolution a cloud model needs.

A crop goes at points (1x: the frame scaled down by its pixels per point) by default, and at the
display's pixels (2x) only when it is shorter than ``sight.small_crop_retina_pt`` points or the
local reader's confidence in it is under ``sight.ocr_confidence_retina_threshold`` (operator lock,
fourth round, decision 2). More regions than ``max_crops`` are sent as the one box that holds
them all. Each crop keeps its box in the frame's pixels and in points, so whatever a model says
of it is placed on the screen by one mapping (pixels = points x pixels per point).
"""
from __future__ import annotations

import io
from dataclasses import dataclass
from typing import Any, List, Mapping, Optional, Sequence, Tuple

from . import policy

PART = "crops"
POINTS = "points"
PIXELS = "pixels"
Box = Tuple[int, int, int, int]


@dataclass(frozen=True)
class Settings:
    small_crop_retina_pt: float
    ocr_confidence_retina_threshold: float
    max_crops: int
    jpeg_quality: int


def settings(given: Optional[Mapping[str, Any]] = None, top: Optional[Mapping[str, Any]] = None) -> Settings:
    """``sight.small_crop_retina_pt`` / ``sight.ocr_confidence_retina_threshold`` (the lock's own
    names) and ``sight.understand.crops`` (``max_crops``, ``jpeg_quality``)."""
    if top is None:
        from backend.core import policy_file
        top = policy_file.section(policy.SECTION) or {}
    found = policy.numbers(PART, ("small_crop_retina_pt", "ocr_confidence_retina_threshold"), given=top)
    found.update(policy.numbers(PART, (), ("max_crops", "jpeg_quality"), given=given))
    if found["small_crop_retina_pt"] < 0 or not 0 <= found["ocr_confidence_retina_threshold"] <= 1:
        raise policy.refuse(PART, "small_crop_retina_pt >= 0, ocr_confidence_retina_threshold in [0, 1]")
    if found["max_crops"] < 1 or not 1 <= found["jpeg_quality"] <= 95:
        raise policy.refuse(PART, "max_crops >= 1, jpeg_quality in [1, 95]")
    return Settings(**found)


@dataclass(frozen=True)
class Crop:
    box_px: Box
    box_pt: Tuple[float, float, float, float]
    resolution: str                       # POINTS or PIXELS
    size: Tuple[int, int]                 # as sent, width and height
    jpeg: bytes


def on_screen(crop: Crop) -> Tuple[float, float, float, float]:
    """Where *crop* was cut, ``(x, y, width, height)`` in points."""
    x0, y0, x1, y1 = crop.box_pt
    return x0, y0, x1 - x0, y1 - y0


def hull(boxes: Sequence[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def resolution(box: Box, per_point: float, bounds: Settings, confidence: Optional[float] = None) -> str:
    """Pixels for a short crop or one the local reader was unsure of; points otherwise."""
    if per_point <= 1.0:
        return POINTS                     # a display without Retina: points are its pixels
    short = (box[3] - box[1]) / per_point < bounds.small_crop_retina_pt
    unsure = confidence is not None and confidence < bounds.ocr_confidence_retina_threshold
    return PIXELS if short or unsure else POINTS


def _encode(part: Any, scale: float, quality: int) -> Tuple[bytes, Tuple[int, int]]:
    from PIL import Image

    picture = Image.fromarray(part)
    if scale < 1.0:
        size = (max(1, round(picture.width * scale)), max(1, round(picture.height * scale)))
        picture = picture.resize(size, Image.LANCZOS)
    out = io.BytesIO()
    picture.convert("RGB").save(out, format="JPEG", quality=quality)
    return out.getvalue(), (picture.width, picture.height)


def cut(pixels: Any, regions: Sequence[Box], per_point: float, bounds: Settings,
        confidence: Optional[float] = None) -> List[Crop]:
    """The crops of *regions* (boxes in *pixels*' own pixels) of the frame *pixels* (H x W x 3)."""
    boxes = [b for b in regions if b[2] > b[0] and b[3] > b[1]]
    if len(boxes) > bounds.max_crops:
        boxes = [hull(boxes)]
    per_point = per_point if per_point > 0 else 1.0
    out = []
    for box in boxes:
        how = resolution(box, per_point, bounds, confidence)
        jpeg, size = _encode(pixels[box[1]:box[3], box[0]:box[2]], 1.0 if how == PIXELS else 1.0 / per_point,
                             bounds.jpeg_quality)
        out.append(Crop(box, tuple(v / per_point for v in box), how, size, jpeg))   # type: ignore[arg-type]
    return out


__all__ = ["Crop", "PIXELS", "POINTS", "Settings", "cut", "hull", "on_screen", "resolution", "settings"]
