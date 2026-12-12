"""
window_fullscreen - a window out of macOS full screen, settled, before it moves; and back into it after.

2026-11-30 (live): "put the video on your display" left a full-screen Safari
where it was. JARVIS reported "Safari's window did not end on my display"
and then said it was out of full screen, which it was not. A window in
macOS full screen has a Space of its own: nothing moves it to another
display until it leaves full screen, and the move must wait for the Space
animation to finish.

:func:`kind_of` reads what a window is:

* ``NATIVE``: its ``AXFullScreen`` is true.
* ``BORDERLESS``: not native, but its frame IS a display's whole frame (a
  game or a player that covers a display by itself). Nothing can be exited:
  it is moved like any window, and refused as ``blocked_by_fullscreen`` when
  it does not move.
* ``WINDOWED``: anything else.

:func:`leave` takes a NATIVE window out of full screen.

* It does so ONLY by writing ``AXFullScreen = False``, and only when it is
  true (``ax_windows.set_fullscreen``). Its green button is never clicked.
  Asked again, it reads false and writes nothing, so a second call can
  never toggle it back into full screen.
* Then it waits for the Space animation to finish, driven by the desktop
  watch's ``space_changed`` event (``adaptive_poll.until``'s *wake*). The
  doubling pauses are only a backstop, off the loop, never a fixed sleep.
* Settled means two things read from the worker: ``AXFullScreen`` false,
  AND the window server's bounds for the window the same on two readings in
  a row. Both must hold within ``window_fullscreen.space_settle_max_s``.

:func:`restore` puts a window back into full screen in the same way, only
when it is not already: "bring it back" returns a window to the state it
was taken from (``ghost_placement.hand_back``, from the lease's
``was_fullscreen``).

Every failure is a :class:`FullScreenReason`, said as what it is.
"""
from __future__ import annotations

import asyncio
import enum
import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger(__name__)

NATIVE = "native"
BORDERLESS = "borderless"
WINDOWED = "windowed"


class FullScreenReason(str, enum.Enum):
    """Why a full-screen window was not made movable, or not moved."""
    BLOCKED_BY_FULLSCREEN = "blocked_by_fullscreen"
    SPACE_TRANSITION_TIMEOUT = "space_transition_timeout"
    AX_ATTRIBUTE_READONLY = "ax_attribute_readonly"

    @property
    def said(self) -> str:
        return _SAID[self]


_SAID = {
    FullScreenReason.BLOCKED_BY_FULLSCREEN: "it fills a display by itself and macOS would not move it",
    FullScreenReason.SPACE_TRANSITION_TIMEOUT: "macOS did not finish taking it out of full screen in time",
    FullScreenReason.AX_ATTRIBUTE_READONLY: "the app does not let its full screen be changed",
}


@dataclass(frozen=True)
class Reading:
    """One window's full screen and frames, as the worker read them."""
    fullscreen: Optional[bool]
    settable: bool
    frame: Optional[List[int]]
    server_frame: Optional[List[int]]


@dataclass(frozen=True)
class Outcome:
    """What :func:`leave` or :func:`restore` did. ``ok``: the window is in
    the state asked for and settled; ``changed``: whether it was written."""
    ok: bool
    changed: bool
    frame: Optional[List[int]] = None
    reason: Optional[FullScreenReason] = None
    detail: str = ""


def _policy() -> Dict[str, float]:
    """``window_fullscreen`` from the policy. Raises when it is missing or
    malformed: nothing is changed on a guess."""
    from backend.core import policy_file

    raw = policy_file.section("window_fullscreen") or {}
    out = {}
    for key in ("space_settle_max_s", "settle_first_pause_s"):
        value = float(raw[key])
        if not value > 0:
            raise ValueError(f"window_fullscreen.{key} must be above 0")
        out[key] = value
    return out


async def read(actuator: Any, pid: Optional[int], window_id: Optional[int]) -> Optional[Reading]:
    """The window's full screen, asked of the worker; None when it cannot be."""
    if pid is None or window_id is None:
        return None
    reply = await actuator.request({"cmd": "ax_fullscreen", "pid": int(pid), "window_id": int(window_id)})
    if not reply.get("ok"):
        return None
    full = reply.get("fullscreen")
    return Reading(fullscreen=None if full is None else bool(full), settable=bool(reply.get("settable")),
                   frame=_box(reply.get("frame")), server_frame=_box(reply.get("server_frame")))


def _box(value: Any) -> Optional[List[int]]:
    try:
        box = [int(v) for v in value]
    except (TypeError, ValueError):
        return None
    return box if len(box) == 4 else None


def kind_of(reading: Optional[Reading], frame: Optional[Sequence[int]],
            display_frames: Sequence[Sequence[int]]) -> str:
    """NATIVE, BORDERLESS or WINDOWED (module docstring). A window whose
    full screen cannot be read is judged by its frame alone."""
    if reading is not None and reading.fullscreen:
        return NATIVE
    box = _box(frame)
    if box is not None and any(_box(d) == box for d in display_frames):
        return BORDERLESS
    return WINDOWED


async def leave(actuator: Any, pid: Optional[int], window_id: Optional[int], *, watch: Any = None) -> Outcome:
    """The window out of full screen and settled (module docstring); its
    frame then. Not in full screen: nothing is written. NEVER raises."""
    return await _to(actuator, pid, window_id, False, watch)


async def restore(actuator: Any, pid: Optional[int], window_id: Optional[int], *, watch: Any = None) -> Outcome:
    """The window back into full screen and settled, only when it is not
    already. NEVER raises."""
    return await _to(actuator, pid, window_id, True, watch)


async def _to(actuator: Any, pid: Optional[int], window_id: Optional[int], want: bool, watch: Any) -> Outcome:
    try:
        policy = _policy()
    except Exception as exc:  # noqa: BLE001
        logger.warning("[FullScreen] window_fullscreen policy unreadable (%s): full screen left as it is", exc)
        return Outcome(False, False, reason=FullScreenReason.BLOCKED_BY_FULLSCREEN,
                       detail="how long to wait for macOS is not in the policy")
    if pid is None or window_id is None:
        return Outcome(False, False, reason=FullScreenReason.BLOCKED_BY_FULLSCREEN,
                       detail="which window it is is not known")
    try:
        before = await read(actuator, pid, window_id)
        if before is None:
            return Outcome(False, False, reason=FullScreenReason.BLOCKED_BY_FULLSCREEN,
                           detail="its full screen could not be read")
        if bool(before.fullscreen) == want:
            return Outcome(True, False, before.frame)
        if before.fullscreen is None or not before.settable:
            return Outcome(False, False, before.frame, FullScreenReason.AX_ATTRIBUTE_READONLY)
        return await _write_and_settle(actuator, pid, window_id, want, watch, policy)
    except Exception as exc:  # noqa: BLE001 -- a stop of the command is not caught here
        if type(exc).__name__ == "CommandInterrupted":
            raise
        logger.warning("[FullScreen] window %s not %s full screen: %s", window_id,
                       "put into" if want else "taken out of", exc)
        return Outcome(False, False, reason=FullScreenReason.BLOCKED_BY_FULLSCREEN, detail=str(exc))


async def _write_and_settle(actuator: Any, pid: int, window_id: int, want: bool, watch: Any,
                            policy: Dict[str, float]) -> Outcome:
    from backend.core import adaptive_poll

    wake = asyncio.Event()
    unsubscribe = _on_space_change(watch, wake)      # subscribed BEFORE the write: its event is not missed
    try:
        written = await actuator.request({"cmd": "ax_fullscreen", "pid": pid, "window_id": window_id,
                                          "set": bool(want)})
        if not written.get("ok"):
            return Outcome(False, False, reason=FullScreenReason.AX_ATTRIBUTE_READONLY,
                           detail=str(written.get("error") or ""))
        changed = bool(written.get("changed"))
        last: Dict[str, Optional[List[int]]] = {"server": None}

        async def settled() -> Optional[Reading]:
            now = await read(actuator, pid, window_id)
            if now is None or bool(now.fullscreen) != want or now.server_frame is None:
                last["server"] = None
                return None
            steady = now.server_frame == last["server"]
            last["server"] = now.server_frame
            return now if steady else None

        done = await adaptive_poll.until(settled, budget_s=policy["space_settle_max_s"],
                                         first_pause_s=policy["settle_first_pause_s"], wake=wake)
    finally:
        unsubscribe()
    if done is None:
        logger.info("[FullScreen] window %s did not settle %s full screen within %.1fs", window_id,
                    "in" if want else "out of", policy["space_settle_max_s"])
        return Outcome(False, changed, reason=FullScreenReason.SPACE_TRANSITION_TIMEOUT)
    logger.info("[FullScreen] window %s %s full screen, settled at %s", window_id,
                "into" if want else "out of", done.server_frame)
    return Outcome(True, changed, done.frame or done.server_frame)


def _on_space_change(watch: Any, wake: asyncio.Event) -> Any:
    """Sets *wake* on every Space change the desktop watch reports; returns
    its unsubscribe (a no-op without a watch)."""
    if watch is None or not hasattr(watch, "subscribe"):
        return lambda: None
    from backend.core.desktop_watch import SPACE_CHANGED

    def take(event: Any) -> None:
        if getattr(event, "kind", None) == SPACE_CHANGED:
            wake.set()
    return watch.subscribe(take)


__all__ = ["BORDERLESS", "FullScreenReason", "NATIVE", "Outcome", "Reading", "WINDOWED", "kind_of", "leave",
           "read", "restore"]
