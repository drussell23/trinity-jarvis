"""
user_screens - the user's screens stay as the user set them when JARVIS's own display comes and goes.

WHY
---
macOS remembers every screen's mode PER SET of connected displays and
re-applies it whenever that set forms. JARVIS's virtual display ("ghost
display", ``phantom_hardware_manager``) attaching forms a set of its own
(built-in + ghost), so whatever macOS has stored for THAT set is applied to
the user's screen -- each time. On 2026-11-16 the stored entry said the
built-in screen was 1920x1200 at 1x (written by an unnamed BetterDisplay
command, since fixed); with nothing sent at all, launching BetterDisplay
alone changed the user's screen. The user's words: "i want the screen to stay
the same even when it is using the BetterDisplay".

WHAT
----
:class:`UserScreenKeeper` subscribes to the desktop watch's
``displays_changed`` events (each carries the displays before and after: id,
size in points, backing scale, and which is JARVIS's own). When the set of
displays changes ONLY by JARVIS's display joining or leaving, any user screen
whose mode differs from what it was before that burst of changes is put back
-- through CoreGraphics, permanently, so macOS's stored entry for the set is
corrected and it does not happen again.

What is NOT undone: a mode the user changes themselves (no ghost joined or
left), and the modes macOS applies when a display of the USER's is plugged in
or removed -- those stored arrangements are the user's own.

A burst: macOS reports one reconfiguration as several events, in no fixed
order (the mode change may be reported before the new display). Events closer
together than ``JARVIS_USER_SCREEN_SETTLE_S`` are one burst; the modes before
its first event are what is kept.

THE POINTER STAYS ON THE USER'S SCREENS
---------------------------------------
macOS places a display that attaches wherever it last was, or beside the
main one -- along a whole edge. JARVIS's display is not seen by the user, so
an edge shared with it is a hole in their screen: the pointer slides through
and is gone. 2026-11-18: "the cursor vanished and i couldn't find it at all"
-- the ghost stood at (-1920, 0), the full left edge of the built-in screen,
with JARVIS not even running. The pointer crosses between two displays only
where their borders overlap, so the same keeper holds a second fact: JARVIS's
display shares NO border with a user's screen. Whenever the displays are
reported and it does, it is moved to meet a user's screen at a corner only
(macOS keeps every display touching another; a corner is the least it
allows) -- through CoreGraphics, permanently, so the arrangement macOS stores
for that set of displays is the corrected one. What macOS then reports is
the evidence: a corner it did not keep is not tried again, and when none
holds that is said once.

Python 3.9+. NEVER raises.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: (width, height) in points and the backing scale (pixels per point).
Mode = Tuple[int, int, float]
#: Puts display *id* in *mode*; True when macOS accepted it.
Applier = Callable[[int, Mode], Awaitable[bool]]
#: A display's place: x, y, width, height in global points, top-left origin
#: (as the desktop watch reports it).
Frame = Tuple[int, int, int, int]
Origin = Tuple[int, int]
#: Moves display *id*'s top-left corner to *origin*; True when macOS accepted it.
Placer = Callable[[int, Origin], Awaitable[bool]]

#: The corners of a screen a display can meet it at, by name
#: (``JARVIS_GHOST_DISPLAY_CORNER`` names the one to try first).
CORNERS = ("top-left", "top-right", "bottom-left", "bottom-right")


def settle_s() -> float:
    """How close together display events are one reconfiguration
    (``JARVIS_USER_SCREEN_SETTLE_S``)."""
    try:
        return max(0.5, float(os.environ.get("JARVIS_USER_SCREEN_SETTLE_S", "") or 8.0))
    except ValueError:
        return 8.0


def ready_wait_s() -> float:
    """How long arming waits for the desktop watch's first state
    (``JARVIS_USER_SCREEN_WATCH_WAIT_S``)."""
    try:
        return max(0.1, float(os.environ.get("JARVIS_USER_SCREEN_WATCH_WAIT_S", "") or 5.0))
    except ValueError:
        return 5.0


def enabled() -> bool:
    return (os.environ.get("JARVIS_KEEP_USER_SCREENS", "") or "true").strip().lower() not in ("0", "false", "no", "off")


def apart_enabled() -> bool:
    """Is JARVIS's display kept off the borders of the user's screens
    (``JARVIS_GHOST_DISPLAY_KEEP_APART``)?"""
    return (os.environ.get("JARVIS_GHOST_DISPLAY_KEEP_APART", "") or "true").strip().lower() not in (
        "0", "false", "no", "off")


def preferred_corner() -> str:
    """The corner to try first (``JARVIS_GHOST_DISPLAY_CORNER``), or '' --
    then the one farthest from where the user's main screen begins. A value
    that names no corner is '' (said once by the caller's ordering, never
    guessed)."""
    named = (os.environ.get("JARVIS_GHOST_DISPLAY_CORNER", "") or "").strip().lower()
    return named if named in CORNERS else ""


def _frame(display: Dict[str, Any]) -> Optional[Frame]:
    frame = display.get("frame")
    if not frame or len(frame) != 4:
        return None                                   # not reported: never assumed
    x, y, w, h = (int(v) for v in frame)
    return (x, y, w, h) if w > 0 and h > 0 else None


def shared_border(a: Frame, b: Frame) -> int:
    """How many points of border two displays share: where the pointer can
    cross from one to the other. 0 when they meet at a corner only, or not at
    all."""
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    if ax + aw == bx or bx + bw == ax:                # side by side
        return max(0, min(ay + ah, by + bh) - max(ay, by))
    if ay + ah == by or by + bh == ay:                # one above the other
        return max(0, min(ax + aw, bx + bw) - max(ax, bx))
    return 0


def _overlap(a: Frame, b: Frame) -> bool:
    return a[0] < b[0] + b[2] and b[0] < a[0] + a[2] and a[1] < b[1] + b[3] and b[1] < a[1] + a[3]


def corner_origins(size: Tuple[int, int], users: Sequence[Frame], *, first: str = "") -> List[Origin]:
    """Every place a display of *size* meets one of the user's screens
    (*users*, the main one first) at a corner and nothing more: it shares no
    border with any of them and covers none. Ordered: the corner named
    *first*, then farthest from the top-left of the main screen -- where the
    menu bar starts and the pointer is thrown most."""
    if not users:
        return []
    width, height = size
    home = users[0][:2]
    found: Dict[Origin, Tuple[bool, float]] = {}
    for ux, uy, uw, uh in users:
        corners = {"top-left": ((ux - width, uy - height), (ux, uy)),
                   "top-right": ((ux + uw, uy - height), (ux + uw, uy)),
                   "bottom-left": ((ux - width, uy + uh), (ux, uy + uh)),
                   "bottom-right": ((ux + uw, uy + uh), (ux + uw, uy + uh))}
        for name, (origin, meets) in corners.items():
            placed = (origin[0], origin[1], width, height)
            if any(shared_border(placed, u) or _overlap(placed, u) for u in users):
                continue
            away = float((meets[0] - home[0]) ** 2 + (meets[1] - home[1]) ** 2)
            rank = (name != first, -away)
            if origin not in found or rank < found[origin]:
                found[origin] = rank
    return sorted(found, key=lambda origin: found[origin])


def _mode(display: Dict[str, Any]) -> Optional[Mode]:
    frame, scale = display.get("frame"), display.get("scale")
    if not frame or len(frame) != 4 or not isinstance(scale, (int, float)) or scale <= 0:
        return None                                   # not reported: never assumed
    return int(frame[2]), int(frame[3]), float(scale)


def _by_id(displays: Iterable[Dict[str, Any]]) -> Dict[int, Dict[str, Any]]:
    return {int(d["id"]): d for d in displays if d.get("id") is not None}


def user_modes(state: Any) -> Dict[int, Mode]:
    """display id -> mode, for the user's displays whose mode is reported."""
    if state is None:
        return {}
    return {i: m for i, d in _by_id(state.user_displays()).items() for m in (_mode(d),) if m is not None}


def only_jarviss_display_came_or_went(previous: Any, state: Any) -> bool:
    """Did the set of displays change, and only by JARVIS's own joining or leaving?"""
    if previous is None or state is None:
        return False
    before, after = _by_id(previous.displays), _by_id(state.displays)
    moved = set(before) ^ set(after)
    return bool(moved) and all(state.is_jarviss(before.get(i) or after.get(i)) for i in moved)


def describe(mode: Mode) -> str:
    return f"{mode[0]}x{mode[1]} at {mode[2]:g}x"


# -- CoreGraphics ------------------------------------------------------------

def _apply_with_coregraphics(display_id: int, mode: Mode) -> bool:
    """Put *display_id* in *mode*, permanently (blocking; run off the loop).
    The mode chosen is the display's own mode of that size and scale, at the
    refresh rate nearest the one it is running at. NEVER raises."""
    try:
        import Quartz as cg

        width, height, scale = mode
        current = cg.CGDisplayCopyDisplayMode(display_id)
        hz = cg.CGDisplayModeGetRefreshRate(current) if current is not None else 0.0
        options = {cg.kCGDisplayShowDuplicateLowResolutionModes: True}     # HiDPI modes are listed only with it
        fitting = [m for m in (cg.CGDisplayCopyAllDisplayModes(display_id, options) or ())
                   if cg.CGDisplayModeGetWidth(m) == width and cg.CGDisplayModeGetHeight(m) == height
                   and cg.CGDisplayModeGetPixelWidth(m) == round(width * scale)
                   and cg.CGDisplayModeIsUsableForDesktopGUI(m)]
        if not fitting:
            logger.warning("[UserScreens] display %s offers no %s mode", display_id, describe(mode))
            return False
        chosen = min(fitting, key=lambda m: abs(cg.CGDisplayModeGetRefreshRate(m) - hz))
        err, config = cg.CGBeginDisplayConfiguration(None)
        if err != 0:
            return False
        if cg.CGConfigureDisplayWithDisplayMode(config, display_id, chosen, None) != 0:
            cg.CGCancelDisplayConfiguration(config)
            return False
        return cg.CGCompleteDisplayConfiguration(config, cg.kCGConfigurePermanently) == 0
    except Exception as exc:  # noqa: BLE001 -- Quartz absent, or the display gone meanwhile
        logger.warning("[UserScreens] display %s could not be put back: %r", display_id, exc)
        return False


async def _apply(display_id: int, mode: Mode) -> bool:
    return await asyncio.to_thread(_apply_with_coregraphics, display_id, mode)


def _place_with_coregraphics(display_id: int, origin: Origin) -> bool:
    """Move *display_id*'s top-left corner to *origin*, permanently (blocking;
    run off the loop). True when macOS accepted the arrangement -- where it
    then PUT the display is what the desktop watch reports. NEVER raises."""
    try:
        import Quartz as cg

        err, config = cg.CGBeginDisplayConfiguration(None)
        if err != 0:
            return False
        if cg.CGConfigureDisplayOrigin(config, display_id, int(origin[0]), int(origin[1])) != 0:
            cg.CGCancelDisplayConfiguration(config)
            return False
        return cg.CGCompleteDisplayConfiguration(config, cg.kCGConfigurePermanently) == 0
    except Exception as exc:  # noqa: BLE001 -- Quartz absent, or the display gone meanwhile
        logger.warning("[UserScreens] display %s could not be moved: %r", display_id, exc)
        return False


async def _place(display_id: int, origin: Origin) -> bool:
    return await asyncio.to_thread(_place_with_coregraphics, display_id, origin)


# -- the keeper --------------------------------------------------------------

class UserScreenKeeper:
    """Keeps the user's screens in their mode across JARVIS's display joining
    and leaving, and JARVIS's display off their borders (module docstring)."""

    def __init__(self, *, apply: Optional[Applier] = None, place: Optional[Placer] = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._apply: Applier = apply or _apply
        self._place: Placer = place or _place
        self._clock = clock
        self._unsubscribe: Optional[Callable[[], None]] = None
        self._last_event_at: Optional[float] = None
        self._burst_modes: Dict[int, Mode] = {}       # the user's modes before the current burst
        self._keeping: Dict[int, Mode] = {}           # what a ghost join/leave in this burst must not change
        self._restoring: Dict[int, Mode] = {}         # in flight
        self.restored = 0
        #: JARVIS's display, per arrangement of the user's screens (display
        #: id, its size, their frames): the corners asked for that macOS did
        #: not keep, and whether "none holds" was said.
        self._corners_tried: Dict[Tuple[Any, ...], List[Origin]] = {}
        self._said_no_corner: Optional[Tuple[Any, ...]] = None
        self._latest: Any = None                      # the newest reading of the displays
        self._judging = False                         # one judge at a time
        self.placed = 0

    @property
    def armed(self) -> bool:
        return self._unsubscribe is not None

    async def arm(self) -> bool:
        """Start keeping (once): the desktop watch is started and its first
        state awaited, so the modes BEFORE JARVIS's display attaches are
        known. False where the watch cannot run -- said once, not guessed
        around. NEVER raises."""
        if self.armed or not enabled():
            return self.armed
        try:
            from backend.core import desktop_watch as dw

            watch = dw.get_desktop_watch()
            if not watch.start():
                logger.info("[UserScreens] the desktop watch is off: the user's screen modes are not kept")
                return False
            self._unsubscribe = watch.subscribe(self.on_event)
            if not watch.live:
                await watch.wait_ready(ready_wait_s())
            # A display that is already there (BetterDisplay restores it at
            # login, wherever macOS last had it) is judged now, not at the
            # next change.
            await self._keep_apart(watch.state)
            return True
        except Exception:  # noqa: BLE001
            logger.debug("[UserScreens] not armed", exc_info=True)
            return False

    def disarm(self) -> None:
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None

    async def on_event(self, event: Any) -> None:
        """One desktop event. NEVER raises."""
        try:
            from backend.core import desktop_watch as dw

            if event.kind != dw.DISPLAYS_CHANGED:
                return
            if event.previous is not None:
                await self._displays_changed(event.previous, event.state)
            await self._keep_apart(event.state)
        except Exception:  # noqa: BLE001
            logger.debug("[UserScreens] event not handled", exc_info=True)

    async def _displays_changed(self, previous: Any, state: Any) -> None:
        now = self._clock()
        if self._last_event_at is None or now - self._last_event_at > settle_s():
            # A new burst: what the user's screens were before it began.
            self._burst_modes, self._keeping = user_modes(previous), {}
        self._last_event_at = now
        if only_jarviss_display_came_or_went(previous, state):
            self._keeping = dict(self._burst_modes)
        if not self._keeping:
            return
        names = {i: str(d.get("name") or i) for i, d in _by_id(state.displays).items()}
        for display_id, mode in user_modes(state).items():
            kept = self._keeping.get(display_id)
            if kept is None or kept == mode or self._restoring.get(display_id) == kept:
                continue
            await self._put_back(display_id, names.get(display_id, str(display_id)), mode, kept)

    async def _put_back(self, display_id: int, name: str, found: Mode, kept: Mode) -> None:
        self._restoring[display_id] = kept
        try:
            done = await self._apply(display_id, kept)
        finally:
            self._restoring.pop(display_id, None)
        if done:
            self.restored += 1
            logger.info("[UserScreens] %s was changed to %s when JARVIS's display came or went; put back to %s",
                        name, describe(found), describe(kept))
        else:
            logger.warning("[UserScreens] %s was changed to %s when JARVIS's display came or went and could "
                           "not be put back to %s", name, describe(found), describe(kept))


    async def _keep_apart(self, state: Any) -> None:
        """JARVIS's display sharing a border with a user's screen is moved to
        meet one at a corner only. One judge at a time: a report that arrives
        while a move is in flight is judged once the move has returned, so
        what macOS did with the move is always read. NEVER raises."""
        self._latest = state
        if self._judging:
            return
        self._judging = True
        try:
            while True:
                judged = self._latest
                await self._judge_arrangement(judged)
                if self._latest is judged:
                    return
        except Exception:  # noqa: BLE001
            logger.debug("[UserScreens] arrangement not kept", exc_info=True)
        finally:
            self._judging = False

    async def _judge_arrangement(self, state: Any) -> None:
        """One reading of the displays. What macOS reports after a move is the
        evidence: still on a border, the next corner is asked for; none left,
        said once."""
        if state is None or not apart_enabled():
            return
        users = [f for f in (_frame(d) for d in state.user_displays()) if f is not None]
        for display in state.displays:
            frame = _frame(display)
            if frame is None or display.get("id") is None or not state.is_jarviss(display):
                continue
            key = (int(display["id"]), frame[2], frame[3], tuple(users))
            border = max((shared_border(frame, user) for user in users), default=0)
            if not border:
                # Held (or never beside a screen): were it to return to a
                # border, every corner is open again.
                self._corners_tried.pop(key, None)
                continue
            tried = self._corners_tried.setdefault(key, [])
            open_corners = [o for o in corner_origins((frame[2], frame[3]), users, first=preferred_corner())
                            if o not in tried]
            name = str(display.get("name") or display["id"])
            if not open_corners:
                if self._said_no_corner != key:
                    self._said_no_corner = key
                    logger.warning("[UserScreens] %s shares %d points of border with your screen and macOS kept "
                                   "it there at every corner asked for (%d): the pointer can cross onto it",
                                   name, border, len(tried))
                continue
            origin = open_corners[0]
            tried.append(origin)
            if await self._place(key[0], origin):
                self.placed += 1
                logger.info("[UserScreens] %s shared %d points of border with your screen (the pointer could "
                            "cross onto it); moved to meet it at a corner only, at %s", name, border, origin)
            else:
                logger.warning("[UserScreens] %s shares %d points of border with your screen and could not be "
                               "moved to %s", name, border, origin)


_keeper: Optional[UserScreenKeeper] = None


def get_user_screen_keeper() -> UserScreenKeeper:
    global _keeper
    if _keeper is None:
        _keeper = UserScreenKeeper()
    return _keeper


def reset_for_tests() -> None:
    global _keeper
    if _keeper is not None:
        _keeper.disarm()
    _keeper = None


__all__ = ["CORNERS", "Frame", "Mode", "Origin", "UserScreenKeeper", "apart_enabled", "corner_origins", "describe",
           "enabled", "get_user_screen_keeper", "only_jarviss_display_came_or_went", "preferred_corner",
           "reset_for_tests", "settle_s", "shared_border", "user_modes"]
