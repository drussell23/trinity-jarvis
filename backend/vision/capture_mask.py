"""A picture of the screen, with every field this turn typed a secret into
masked out of it -- or, when that cannot be done exactly, not cleared to
leave at all.

The rule (secret_vault.frames_leave_unmasked): a field that shows a secret
shows it in pixels, past every redaction of text. A picture may leave the
Mac only when it was CLEARED: taken while no field was tainted, or taken
with each tainted field masked where the picture shows it.

Exact masking, never a guess:

1. Each tainted field (``tainted_fields``: this turn's or an earlier one's
   -- the digits outlive the turn) has its live frame read
   (``cursor_free.pinned``: the worker kept the field when the secret was
   typed) just BEFORE the capture and just AFTER it, so a field that moved while the picture was taken is
   covered where it was and where it went: the union of the two.
2. The union, grown by the policy's padding, is projected into the
   picture's pixels by its :class:`CaptureGeometry` -- the one projection --
   and painted out.
3. Any doubt is a refusal: a field whose place cannot be read, a capture
   whose geometry is unknown, a picture that cannot be redrawn. That picture
   is not cleared (it stays on the Mac: the loop may still judge progress
   with it), and it is not written to disk either.

A field the worker says is GONE is no longer on the screen: nothing of it to
mask. One outside the picture: nothing to mask either.
"""
from __future__ import annotations

import asyncio
import base64
import io
import logging
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Tuple

from backend.vision.capture_geometry import Box, CaptureGeometry, union

logger = logging.getLogger(__name__)


def padding_points() -> float:
    """``vision_loop.capture_mask.padding_pt`` from the policy. Raises when
    missing: no padding is not a default to fall back on."""
    from backend.core import policy_file

    # The policy file parsed once per change (policy_file), never per call.
    section = policy_file.section("vision_loop")
    value = (section.get("capture_mask") or {}).get("padding_pt")
    if value is None or float(value) < 0:
        raise ValueError("vision_loop.capture_mask.padding_pt is not in the policy")
    return float(value)


def plan(before: Sequence[Mapping[str, Any]], after: Sequence[Mapping[str, Any]],
         geometry: Optional[CaptureGeometry], pad_points: float) -> Optional[List[Box]]:
    """The pixel boxes to paint out of a picture: one per tainted field still
    there and in the picture (the union of where it was before and after the
    capture). None when any of it cannot be told -- the picture is then not
    cleared."""
    if geometry is None or len(before) != len(after):
        return None
    boxes: List[Box] = []
    for seen in zip(before, after):
        rects = []
        for reading in seen:
            if reading.get("ok") and reading.get("frame") and len(reading["frame"]) == 4:
                rects.append(reading["frame"])
            elif reading.get("gone"):
                continue
            else:
                return None                   # there, but where cannot be told
        where = union(rects)
        if where is None:
            continue                          # gone before and after: not on the screen
        box = geometry.to_pixels(where, pad_points)
        if box is not None:
            boxes.append(box)
    return boxes


def paint(png_b64: str, boxes: Sequence[Box]) -> Optional[str]:
    """*png_b64* with *boxes* filled black, as base64 PNG; None when it
    cannot be redrawn. CPU work: call it off the loop."""
    try:
        from PIL import Image, ImageDraw
        image = Image.open(io.BytesIO(base64.b64decode(png_b64)))
        image.load()
        if image.mode not in ("RGB", "RGBA", "L"):
            image = image.convert("RGB")
        draw = ImageDraw.Draw(image)
        for left, top, right, bottom in boxes:
            draw.rectangle((left, top, right - 1, bottom - 1), fill=0 if image.mode == "L" else (0, 0, 0))
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        return base64.b64encode(buffer.getvalue()).decode("ascii")
    except Exception:  # noqa: BLE001 -- an unredrawable picture is not cleared
        return None


#: The reading for a field that could not be kept when its secret was typed:
#: where it is can never be told, so no picture is cleared while it lasts.
_UNLOCATED = {"ok": False, "error": "the field was not kept when the secret was typed"}


async def _read_all(fields: Sequence[Any]) -> List[Dict[str, Any]]:
    from backend.core import cursor_free
    return [await cursor_free.pinned(field.pin) if field.pin else dict(_UNLOCATED) for field in fields]


async def capture(take: Callable[[], Awaitable[Optional[str]]],
                  geometry_of: Callable[[], Optional[CaptureGeometry]]) -> Tuple[Optional[str], bool]:
    """Take a picture through *take* (base64 PNG) and say whether it is
    cleared to leave: ``(picture, cleared)``. With no tainted field it is
    cleared as taken; with one, bracketed by the field reads and masked, or
    -- when that cannot be done exactly -- returned as taken and NOT cleared.
    *geometry_of* is asked after the capture (its scale is the capture's)."""
    from backend.core import secret_vault, tainted_fields

    fields = tainted_fields.active()
    if not fields:
        picture = await take()
        if picture:
            secret_vault.clear_frame(picture)
        return picture, bool(picture)
    before = await _read_all(fields)
    picture = await take()
    if not picture:
        return picture, False
    after = await _read_all(fields)
    for field, reading in zip(fields, after):
        tainted_fields.observed(field, reading)          # gone or emptied: released; still there: renewed
    try:
        pad = padding_points()
    except (OSError, ValueError) as exc:
        logger.warning("[CaptureMask] no padding in the policy (%s): the picture is not cleared", exc)
        return picture, False
    boxes = plan(before, after, geometry_of(), pad)
    if boxes is None:
        logger.info("[CaptureMask] a tainted field's place could not be told: the picture is not cleared")
        return picture, False
    masked = await asyncio.to_thread(paint, picture, boxes) if boxes else picture
    if masked is None:
        logger.info("[CaptureMask] the picture could not be redrawn: it is not cleared")
        return picture, False
    secret_vault.clear_frame(masked)
    logger.info("[CaptureMask] %d field(s) masked out of the picture", len(boxes))
    return masked, True


__all__ = ["capture", "paint", "padding_points", "plan"]
