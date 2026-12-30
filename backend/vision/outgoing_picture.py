"""outgoing_picture -- the one way a picture of a screen becomes something that may be sent.

    the windows are judged            (window_facts, sending_rule)
    a picture is taken, and proved to show exactly those windows (capture_bracket, ring_shot)
    the windows are judged again      (a page may have changed while it was taken)
    everything not confirmed clean, and every field a secret was typed into, is painted out, at the
    size it was captured              (sending_mask, capture_mask)
    only then is it cut, shrunk and encoded (:func:`encoded`), and its bytes written down
                                      (painted_pictures)

The screen gate refuses a picture whose bytes are not written down (``painted_first``), and
``tests/core/test_picture_choke_point.py`` refuses code that shrinks or encodes one anywhere else on
the way out. There is no other tier: a picture that cannot be proved is :class:`NoPicture`, with a
fixed reason, and nothing is sent.
"""
from __future__ import annotations

import asyncio
import io
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.core.egress_verdict import CLEAN, Verdict, strictest, unknown
from backend.vision.capture_bracket import Bracketed, NotBracketed, bracketed, limits
from backend.vision.capture_geometry import Box, CaptureGeometry
from backend.vision.sending_mask import NotMasked, Window, masked
from backend.vision.sending_rule import Unreadable, secure_input_verdict
from backend.vision.window_facts import Glance

logger = logging.getLogger(__name__)


class NoPicture(RuntimeError):
    """There is no picture that may be sent. ``reason``: a fixed name, never a window's."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"no picture may be sent: {reason}")
        self.reason = reason


@dataclass(frozen=True)
class Painted:
    """A picture at its captured size with everything private painted out."""
    pixels: Any                                       # rows x columns x RGB
    place: CaptureGeometry
    boxes: Tuple[Box, ...]                            # what was painted
    secrets: Verdict                                  # clean: no field a secret was typed into can show


_mac: Any = None


def _this_mac() -> Any:
    global _mac
    if _mac is None:
        from backend.vision.window_facts import Mac
        _mac = Mac()
    return _mac


def _worker() -> Any:
    from backend.core import cursor_free
    return cursor_free.worker()


def _place_of(display_id: int) -> Any:
    """Where a picture of the whole of *display_id* (0: the main one) is, for its size in pixels."""
    import Quartz
    display = display_id or int(Quartz.CGMainDisplayID())
    bounds = Quartz.CGDisplayBounds(display)
    origin = (float(bounds.origin.x), float(bounds.origin.y))
    size = (float(bounds.size.width), float(bounds.size.height))
    if not (size[0] > 0 and size[1] > 0):
        raise NoPicture("display_unread")
    return lambda width, height: CaptureGeometry(display, origin, size, (width, height))


def _proved(stream: Any, mac: Any) -> Bracketed:
    """The picture of *stream* (a running ``FramePipeline`` of a whole display) and its windows."""
    from backend.vision.ring_shot import taker

    bounds, place = limits(), _place_of(stream.display_id)
    reader = stream.new_reader()
    if reader is None:
        raise NoPicture("stream_unreadable")
    try:
        return bracketed(taker(reader, stream.take_now, place, pause_s=bounds.poll_ms / 1000), mac.glance, bounds)
    finally:
        reader.close()


def _windows(seen: Glance, *judged: Dict[int, Verdict]) -> List[Window]:
    """Each window with the strictest of what every reading said of it; one a reading did not know
    was not there to be judged."""
    return [Window(w.window_id, w.frame, strictest(
        [*(said.get(w.window_id, unknown("appeared")) for said in judged),
         secure_input_verdict(w.pid, seen.secure_input)])) for w in seen.windows]


def _paint(proved: Bracketed, windows: Sequence[Window], secrets: Optional[Sequence[Box]]) -> Painted:
    from backend.vision.sending_mask import painted
    pixels, boxes = masked(proved.shot.pixels, windows, proved.shot.place)
    if secrets:
        painted(pixels, secrets)
    return Painted(pixels, proved.shot.place, tuple([*boxes, *(secrets or ())]),
                   CLEAN if secrets is not None else unknown("secret_field_unplaced"))


async def _take(stream: Any, mac: Any, worker: Any) -> Painted:
    from backend.vision import capture_mask, sending_rule
    from backend.vision.window_facts import verdicts

    known = await asyncio.to_thread(sending_rule.rule)
    fields = await capture_mask.before()
    first = await verdicts(await asyncio.to_thread(mac.glance), known, mac=mac, worker=worker)
    proved = await asyncio.to_thread(_proved, stream, mac)
    again = await verdicts(proved.glance, known, mac=mac, worker=worker)
    secrets = await capture_mask.after(fields, proved.shot.place)
    return await asyncio.to_thread(_paint, proved, _windows(proved.glance, first, again), secrets)


async def of(stream: Any, *, mac: Any = None, worker: Any = None) -> Painted:
    """What *stream*'s display shows now, painted. Raises :class:`NoPicture`."""
    from backend.core.capture_gate import CapturePaused
    if stream is None or stream.window_id or not stream.readable:
        raise NoPicture("stream_unreadable")
    try:
        return await _take(stream, mac or _this_mac(), worker or _worker())
    except NoPicture:
        raise
    except CapturePaused as exc:
        raise NoPicture("sight_paused") from exc
    except NotBracketed as exc:
        raise NoPicture(exc.reason) from exc
    except (Unreadable, NotMasked) as exc:
        logger.warning("[OutgoingPicture] none: %s", exc)
        raise NoPicture("screen_unread") from exc


async def of_main_display() -> Painted:
    """:func:`of` the main display, its stream started by its one owner when none runs. For something
    the user asked for: never from a background read."""
    from backend.vision.vision_activator import VisionActivator
    try:
        stream = await VisionActivator.get_instance().stream()
    except Exception as exc:  # noqa: BLE001 -- its owner says why; there is no other way to look
        logger.info("[OutgoingPicture] the main display is not streamed: %s", exc)
        raise NoPicture("stream_unreadable") from exc
    return await of(stream)


def _fitted(size: Tuple[int, int], longest: Optional[int]) -> Tuple[int, int]:
    if longest is None or max(size) <= longest:
        return size
    scale = longest / max(size)
    return max(1, round(size[0] * scale)), max(1, round(size[1] * scale))


def _quality(given: Optional[int]) -> Dict[str, int]:
    from backend.core import policy_file
    return {"quality": given if given is not None
            else int(policy_file.section("vision_egress")["sending"]["jpeg_quality"])}


def encoded(picture: Painted, *, box: Optional[Box] = None, size: Optional[Tuple[int, int]] = None,
            longest: Optional[int] = None, kind: str = "PNG",
            quality: Optional[int] = None) -> Tuple[bytes, Tuple[int, int]]:
    """*picture* -- or its part in *box* -- as *size*, or no longer than *longest* on its longer side,
    encoded; and the size it came to. The bytes may go to the screen gate. Blocking."""
    from PIL import Image

    from backend.core import painted_pictures, secret_vault
    left, top, right, bottom = box or (0, 0, *picture.place.pixels)
    out = Image.fromarray(picture.pixels[top:bottom, left:right])
    wanted = size or _fitted(out.size, longest)
    if wanted != out.size:
        out = out.resize(wanted, Image.Resampling.LANCZOS)
    buffer = io.BytesIO()
    out.save(buffer, format=kind, **(_quality(quality) if kind == "JPEG" else {}))
    data = buffer.getvalue()
    painted_pictures.record(data)
    if picture.secrets == CLEAN:
        secret_vault.clear_frame(data)
    return data, wanted


__all__ = ["NoPicture", "Painted", "encoded", "of", "of_main_display"]
