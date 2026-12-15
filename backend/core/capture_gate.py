"""capture_gate - every picture of the screen is taken through here (the operator's "stop looking").

WHY
---
"Stop looking" (``leases.revoke_all_sight_leases``) stops the streams the
lease registries hold. But JARVIS also took pictures directly, at some forty
places (``screencapture``, ``CGWindowListCreateImage``, ``ImageGrab``,
``pyautogui.screenshot``), and a refused stream lease sent its caller to just
such a "next capture tier". Revoking only the leases would have left a
stopped JARVIS still taking screenshots.

WHAT
----
Every capture primitive is called through :func:`take` (a picture-taking
function and its arguments) and every ``screencapture`` command names its
program through :func:`screencapture`. Both raise :class:`CapturePaused`
while the operator's pause is latched (``leases.SIGHT``), at the very place
the picture would have been taken -- so each site's own handling of a
capture that failed applies, and every "next tier" refuses too: there is no
tier left that looks. ``tests/core/test_capture_gate_coverage.py`` fails on
any capture primitive called anywhere else (a short list of named probes,
each with its reason, aside).

A refusal is said once per site per revocation (not once per frame).
Python 3.9+.
"""
from __future__ import annotations

import functools
import inspect
import logging
import threading
from typing import Any, Callable, Set, Tuple, TypeVar

from backend.core.leases import SIGHT, SightPaused

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: The program every ``screencapture`` command runs (found on PATH, as before).
SCREENCAPTURE = "screencapture"


class CapturePaused(SightPaused):
    """A picture of the screen was refused: the operator stopped sight."""


_said: Set[Tuple[str, int]] = set()
_said_guard = threading.Lock()


def _refuse(site: str, why: SightPaused) -> CapturePaused:
    epoch = SIGHT.epoch
    with _said_guard:
        first = (site, epoch) not in _said
        _said.add((site, epoch))
    if first:
        logger.info("[CaptureGate] refused %s (epoch %d): %s", site, epoch, why)
    return CapturePaused(f"{site}: {why}")


def may_capture(site: str) -> None:
    """Return when a picture may be taken now; raise :class:`CapturePaused` while sight is paused."""
    try:
        SIGHT.check()
    except SightPaused as why:
        raise _refuse(site, why) from None


def _site(capture: Callable[..., Any]) -> str:
    return f"{getattr(capture, '__module__', None) or '?'}.{getattr(capture, '__qualname__', None) or capture!r}"


def take(capture: Callable[..., T], *args: Any, **kwargs: Any) -> T:
    """``capture(*args, **kwargs)`` -- a capture primitive -- unless sight is paused (raises)."""
    may_capture(_site(capture))
    return capture(*args, **kwargs)


def screencapture() -> str:
    """The ``screencapture`` program for a command about to run, unless sight is paused (raises)."""
    may_capture(SCREENCAPTURE)
    return SCREENCAPTURE


def gated(fn: Callable[..., Any]) -> Callable[..., Any]:
    """*fn* (sync or async) refused at entry while sight is paused: for a function that IS a
    capture as a whole (a capture session started again by its supervisor asks each time)."""
    site = _site(fn)

    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def checked(*args: Any, **kwargs: Any) -> Any:
            may_capture(site)
            return await fn(*args, **kwargs)
        return checked

    @functools.wraps(fn)
    def checked_sync(*args: Any, **kwargs: Any) -> Any:
        may_capture(site)
        return fn(*args, **kwargs)
    return checked_sync


def reset_for_tests() -> None:
    with _said_guard:
        _said.clear()


__all__ = ["CapturePaused", "SCREENCAPTURE", "gated", "may_capture", "screencapture", "take"]
