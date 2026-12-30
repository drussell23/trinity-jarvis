"""capture_bracket -- a picture of the screen with proof of what was on the screen when it was taken.

A mask is drawn where the windows are said to be. If the picture is even one frame older than that
list, a private window that just moved is painted in the wrong place and shows. So alignment is
proved while the picture is taken, never afterwards against a later list (operator lock, 2026-12-29):

    t0  the windows are read
        ... one composition of the screen passes ...
        a frame is shown at t_frame
    t1  the windows are read again

and the picture stands only when t0 + one composition <= t_frame <= t1, the whole of it took no longer
than the policy allows, and the two readings are the same: every window, its owner, its order, its
place, and who holds the keyboard in secure entry.

The composition matters. The window server knows a window's new place before the screen shows it: a
frame shown just after t0 can still have been drawn with the old one.

A frame is judged by its own display time, so one kept from before is refused as stale, whatever the
screen has done since. Anything that fails is tried again on a new picture, as often as the policy
says, and then there is none (:class:`NotBracketed`, with a fixed reason).
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass
from typing import Any, Callable, Optional

from backend.vision.capture_geometry import CaptureGeometry
from backend.vision.sending_rule import Unreadable
from backend.vision.window_facts import Glance

_MS = 1_000_000


class NotBracketed(RuntimeError):
    """No picture could be proved to match the windows read around it. ``reason``: a fixed name."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"no picture matched the windows around it: {reason}")
        self.reason = reason


@dataclass(frozen=True)
class Limits:
    """The policy's ``vision_egress.bracket``."""
    max_bracket_ms: float
    compose_ms: float
    attempts: int
    poll_ms: float


@dataclass(frozen=True)
class Shot:
    """A captured picture at full size, when the screen showed it, and where it is. A stream's frame
    has its one display time; a picture taken on request was shown between asking and the answer."""
    pixels: Any
    shown_from_ns: int                                # on time.monotonic_ns's clock
    shown_until_ns: int
    place: CaptureGeometry


@dataclass(frozen=True)
class Bracketed:
    shot: Shot
    glance: Glance                                    # the windows, the same on either side


#: Takes a frame shown at or after a moment, giving up at another: ``take(not_before_ns, until_ns)``.
Take = Callable[[int, int], Optional[Shot]]


def limits() -> Limits:
    """Raises :class:`Unreadable`: without its limits no picture is taken to be sent."""
    from backend.core import policy_file
    try:
        said = policy_file.section("vision_egress")["bracket"]
        given = Limits(float(said["max_bracket_ms"]), float(said["compose_ms"]), int(said["attempts"]),
                       float(said["poll_ms"]))
        if not (math.isfinite(given.max_bracket_ms) and 0 < given.compose_ms < given.max_bracket_ms and given.attempts >= 1
                and 0 < given.poll_ms < given.max_bracket_ms):
            raise ValueError("out of range")
        return given
    except Exception as exc:  # noqa: BLE001 -- no limits: no picture
        raise Unreadable(f"vision_egress.bracket cannot be read ({type(exc).__name__})") from None


def _wrong(shot: Shot, ready: int, began_after: int) -> str:
    """Why the frame is not one shown between the two readings, or ''."""
    if shot.shown_until_ns < shot.shown_from_ns:
        return "frame_time_unread"
    if shot.shown_from_ns < ready:
        return "stale_frame"
    return "frame_after_bracket" if shot.shown_until_ns > began_after else ""


def _once(take: Take, glance: Callable[[], Glance], bounds: Limits, clock: Callable[[], int]) -> Any:
    """One try: the picture with its windows, or why there is none."""
    began = clock()
    until = began + round(bounds.max_bracket_ms * _MS)
    before = glance()
    ready = clock() + round(bounds.compose_ms * _MS)
    shot = take(ready, until)
    if shot is None:
        return "no_frame_in_time"
    began_after = clock()
    after = glance()
    if clock() > until:
        return "bracket_too_long"
    wrong = _wrong(shot, ready, began_after)
    return wrong or ("screen_changed" if before != after else Bracketed(shot, before))


def bracketed(take: Take, glance: Callable[[], Glance], bounds: Limits,
              clock: Callable[[], int] = time.monotonic_ns) -> Bracketed:
    """A picture and the windows it shows, proved to match. Blocking: call it off the event loop, so
    nothing else runs between the readings. Raises :class:`NotBracketed` or :class:`Unreadable`."""
    why = "not_tried"
    for _attempt in range(bounds.attempts):
        got = _once(take, glance, bounds, clock)
        if isinstance(got, Bracketed):
            return got
        why = got
    raise NotBracketed(why)


__all__ = ["Bracketed", "Limits", "NotBracketed", "Shot", "Take", "bracketed", "limits"]
