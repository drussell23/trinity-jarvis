"""
ghost_placement - putting a window on JARVIS's own display, and nothing of the user's moving with it.

The Ghost Workspace (docs/architecture/GHOST_WORKSPACE.md), Part 3: how a
window gets to JARVIS's display ("JARVIS GHOST") so the hands can work in it
out of the user's sight (backend.core.ghost_mode).

:func:`to_ghost` moves one window there:

* A window on the user's screen moves only with CONSENT -- the operator's
  decision 1 (2026-11-15): "Ask first before pulling a window off my active
  display (unless my command explicitly told you to take or background that
  window)". The caller says which: NAMED (the command named it), ASKED (the
  user said yes), OWN (a window JARVIS's own launch made). Without one the
  answer is NEEDS_CONSENT with the question to ask; asking is the task
  flow's (Part 4), never assumed here.
* Its lease is recorded BEFORE it moves (``ghost_persistence_manager``): a
  crash or a disconnect leaves its way home on disk, and ``ghost_guard``
  leaves a leased window where JARVIS put it.
* It is moved by the window manager that owns it (``desktop_open.
  move_to_display``: yabai for a window it tiles, else Accessibility), sized
  to fit the ghost display's visible area, and CONFIRMED there by asking the
  app where its window is -- a window that is not in front is not in the
  desktop watch's reports. Never brought into sight.
* A window on a Space that is not in view is never fetched: with SIP on no
  command moves it from there, and the user's screen is never switched to
  reach it (2026-11-16: two Space flicks, 19 s, for a task that needed no
  window of theirs). The refusal says where it is and offers a window of
  JARVIS's own.
* A window in macOS FULL SCREEN (``window_fullscreen``) is first taken out
  of it -- by writing ``AXFullScreen`` only, never its green button -- and
  moved once the Space animation has settled. The lease records
  ``was_fullscreen``, so :func:`hand_back` puts it back into full screen. A
  move that then fails puts it back as it was. Each failure is said as what
  it is (``FullScreenReason``: blocked_by_fullscreen,
  space_transition_timeout, ax_attribute_readonly), never "did not end on
  my display" (live 2026-11-30: a full-screen Safari did not move, and
  JARVIS then said it was out of full screen).
* The user's keyboard never stays pointed at a window that left: when the
  window moved was in front, the user's front window becomes the frontmost
  one left on their displays; when the move made JARVIS's app jump in front,
  the user's app is given back -- each with a brief spoken note.

:func:`own_window_on_ghost` gives a background task a window of its OWN
on JARVIS's display -- the user's windows untouched: one already there; the
app launched out of sight when it is not running; else its own "new window"
command (the menu item it binds to ``JARVIS_GHOST_NEW_WINDOW_SHORTCUT``,
pressed through Accessibility, the app not brought forward) and the window it
makes caught and moved there.

:func:`kept_on_ghost` holds for a task's whole run: every window the app
makes meanwhile -- a document, a dialog -- goes to JARVIS's display and into
the task's own windows (``ghost_mode.OwnWindows``) and its lease; focus the
app grabs is given back.

:func:`launch_on_ghost` starts an app WITHOUT bringing it forward (``open
-g``) and routes the windows it creates to JARVIS's display as they appear
(the desktop watcher observes the app: ``watch_app`` -> ``window_created``).
An app that activates itself anyway is given back at once, on the watch's
own event, with a spoken note (decision 4). Windows it makes within
``JARVIS_GHOST_LAUNCH_GUARD_S`` follow the first.

Evidence everywhere: the desktop watch, the app's own answer, yabai's --
never a fixed wait (``adaptive_poll``) and never a value assumed.

Configuration:
  JARVIS_GHOST_PLACE_CONFIRM_S   how long a moved window may take to be seen on the ghost display (5)
  JARVIS_GHOST_PLACE_POLL_S      the first pause between those readings (0.05; doubling)
  JARVIS_GHOST_LAUNCH_WAIT_S     how long a background launch may take to show its first window (20)
  JARVIS_GHOST_LAUNCH_GUARD_S    after it, how long the app's new windows (and focus grabs) are followed (20)
  JARVIS_GHOST_NEW_WINDOW_SHORTCUT the app's "new window" command, as its menu binds it (cmd+n)
  JARVIS_GHOST_NEW_WINDOW_WAIT_S how long that command's window may take to appear (10)

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import enum
import logging
import math
import os
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

# -- consent (decision 1)
NAMED = "named"          # the command named this window ("background my Notes")
ASKED = "asked"          # the user was asked and said yes
OWN = "own"              # a window JARVIS made (its launch, its new-window command, a task's)

# -- outcomes
PLACED = "placed"
ALREADY = "already"                  # it was on JARVIS's display already
NEEDS_CONSENT = "needs_consent"      # it is the user's: ask first (Placement.question)
REFUSED = "refused"                  # it cannot be done here (said why)
FAILED = "failed"                    # tried, and it did not end on JARVIS's display
NO_OWN_WINDOW = "no_own_window"      # the app offers no way to make a window of JARVIS's own


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


class PlacementError(str, enum.Enum):
    """Why a window's place could not be told (with REFUSED): closed, and each
    said as what it is -- a planner told "the screens may be asleep" chased
    caffeinate for ten rounds (live 2026-11-27, L3) when the truth was that
    the window manager was not running."""
    WINDOW_SERVER_UNREADABLE = "window_server_unreadable"
    DISPLAYS_UNKNOWN = "displays_unknown"
    WINDOW_BOUNDS_UNKNOWN = "window_bounds_unknown"
    OFF_EVERY_DISPLAY = "off_every_display"

    @property
    def said(self) -> str:
        return _PLACEMENT_ERROR_SAID[self]


_PLACEMENT_ERROR_SAID = {
    PlacementError.WINDOW_SERVER_UNREADABLE: "macOS's window server could not be asked where it is",
    PlacementError.DISPLAYS_UNKNOWN: "which display is which is not being reported right now",
    PlacementError.WINDOW_BOUNDS_UNKNOWN: "macOS gave no position for it",
    PlacementError.OFF_EVERY_DISPLAY: "its position is on none of the displays",
}


@dataclass(frozen=True)
class Placement:
    ended: str
    app: str
    summary: str
    pid: Optional[int] = None
    window_id: Optional[int] = None
    frame: Optional[List[int]] = None
    question: str = ""                   # with NEEDS_CONSENT: what to ask the user
    serves: Optional[int] = None         # a dependent window (a dialog): the window it belongs to
    error: Optional[Any] = None   # why: a PlacementError (its place could not be told) or a
    #                               window_fullscreen.FullScreenReason (its full screen stopped it)

    @property
    def ok(self) -> bool:
        return self.ended in (PLACED, ALREADY)


# ---------------------------------------------------------------------------
# One window
# ---------------------------------------------------------------------------

async def to_ghost(app: str, *, consent: Optional[str] = None, pid: Optional[int] = None,
                   window: Optional[Dict[str, Any]] = None, target: Optional[List[int]] = None,
                   actuator: Any = None) -> Placement:
    """Move *app*'s window (*window*: a particular one, as the watch reported
    it; else the one the app works in) to JARVIS's display (fitted, or to
    *target* when tiling multiple windows). NEVER raises (a stop of the caller
    does)."""
    from backend.core import desktop_watch as dw, ghost_mode, window_fullscreen as wf

    actuator = actuator or _actuator()
    watch = dw.get_desktop_watch()
    state = watch.state
    if not (watch.live and state is not None and state.displays):
        return Placement(REFUSED, app, "the desktop is not being watched, so a move could not be confirmed")
    ghost = next((d for d in state.displays if state.is_jarviss(d)), None)
    if ghost is None:
        return Placement(REFUSED, app, "JARVIS's own display is not there")
    want_wid = window.get("window_id") if window else None
    found = window if window and window.get("frame") else await _window(actuator, app, pid, want_wid)
    if not found or not found.get("frame"):
        return Placement(FAILED, app, f"{app} has no window I can find")
    frame = [int(v) for v in found["frame"]]
    pid = found.get("pid") or pid
    wid = found.get("window_id")
    moving = replace(state, app=app, pid=pid, window=str(found.get("window") or ""), window_id=wid,
                     frame=tuple(frame))
    if state.display_of(tuple(frame)) == ghost:
        await _lease(app, wid, frame, state, ghost, already=True)
        if target is not None and list(frame) != [int(v) for v in target]:
            placed = await _move(moving, ghost, actuator, target=target)
            if placed:
                return Placement(PLACED, app, f"{app} is on my display", pid, wid, placed)
        return Placement(ALREADY, app, f"{app} is on my display already", pid, wid, frame)
    if wid is None:
        return Placement(FAILED, app, f"I can't tell which of {app}'s windows that is, so I couldn't promise to "
                                      "bring it back -- it was not moved")
    if consent not in (NAMED, ASKED, OWN):
        return Placement(NEEDS_CONSENT, app, f"{app}'s window is on your screen", pid, wid, frame,
                         question=f"{app} is on your screen. Shall I move it to my display while I work in it?")
    where = await _where_in_truth(wid)
    hidden = _on_a_hidden_space(app, where, pid, wid, frame, offer_own=True)
    if hidden is not None:
        return hidden
    kind = wf.kind_of(await wf.read(actuator, pid, wid), frame,
                      [d.get("frame") for d in state.displays if d.get("frame")])
    before = await ghost_mode.input_state(actuator)
    user_front = before.get("front_pid") if before.get("ok") else None
    if not await _lease(app, wid, frame, state, ghost, space=where.get("space"), display=where.get("display"),
                        was_fullscreen=kind == wf.NATIVE):
        return Placement(FAILED, app, f"its way back could not be recorded, so {app} was not moved")
    left = None
    if kind == wf.NATIVE:
        left = await wf.leave(actuator, pid, wid, watch=watch)
        if not left.ok:
            if left.changed:
                await wf.restore(actuator, pid, wid, watch=watch)      # put back as it was
            await _unlease(wid, actuator)
            ended = REFUSED if left.reason == wf.FullScreenReason.AX_ATTRIBUTE_READONLY else FAILED
            return Placement(ended, app, f"{app}'s window is in full screen and {left.reason.said}, so it was "
                                         "not moved", pid, wid, frame, error=left.reason)
        if left.frame:
            moving = replace(moving, frame=tuple(left.frame))
    placed = await _move(moving, ghost, actuator, target=target)
    if not placed:
        if left is not None and left.changed:
            await wf.restore(actuator, pid, wid, watch=watch)          # put back as it was
        await _unlease(wid, actuator)
        if kind == wf.WINDOWED:
            return Placement(FAILED, app, f"{app}'s window did not end on my display", pid, wid, frame)
        why = wf.FullScreenReason.BLOCKED_BY_FULLSCREEN
        return Placement(FAILED, app, f"{app}'s window {'was in full screen' if left else 'fills a display'} and "
                                      f"{why.said}; it is where it was", pid, wid, frame, error=why)
    await _keep_keyboard_with_user(actuator, state, pid, wid, user_front, app)
    logger.info("[GhostPlacement] %s's window %s -> JARVIS's display %s", app, frame, placed)
    return Placement(PLACED, app, f"{app} is on my display", pid, wid, placed)


def _on_a_hidden_space(app: str, where: Dict[str, Any], pid: Optional[int], wid: Optional[int],
                       frame: List[int], *, offer_own: bool) -> Optional[Placement]:
    """The refusal for a window on a Space the user is not viewing, or None.
    With SIP on, no command moves a window from there (yabai's --space does
    nothing, Accessibility cannot see it -- docs/architecture/
    GHOST_WORKSPACE.md), and the user's own screen is never switched to reach
    it (2026-11-16: two Space flicks, 19 s, for a task that needed no window
    of theirs). Said, not done."""
    if not where.get("hidden"):
        return None
    space = where.get("space")
    own = f" -- or I can work in a {app} window of my own" if offer_own else ""
    return Placement(REFUSED, app,
                     f"{app}'s window is on Space {space}, which you're not viewing, and I won't switch your "
                     f"screen to reach it. Bring it into view and ask again{own}", pid, wid, frame)


async def _window(actuator: Any, app: str, pid: Optional[int], window_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
    cmd: Dict[str, Any] = {"cmd": "ax_window", **({"pid": pid} if pid else {"app": app})}
    if window_id is not None:
        cmd["window_id"] = int(window_id)
    reply = await actuator.request(cmd)
    return reply if reply.get("ok") and reply.get("frame") else None


async def _move(moving: Any, ghost: Dict[str, Any], actuator: Any, *,
                target: Optional[List[int]] = None) -> Optional[List[int]]:
    """The window onto *ghost* (``desktop_open.move_to_display``), confirmed by
    asking the app where its window is."""
    from backend.core import desktop_open

    goal_frame = [int(v) for v in target] if target is not None else desktop_open.fit_into(moving.frame, ghost)
    return await desktop_open.move_to_display(moving, ghost, goal_frame, _seen_on(actuator, ghost))


def _seen_on(actuator: Any, display: Dict[str, Any]) -> Callable[[Any], Awaitable[Optional[List[int]]]]:
    """The evidence a move landed: the app, asked directly where its window
    is, puts it on *display* -- read until it does (adaptive), within
    ``JARVIS_GHOST_PLACE_CONFIRM_S``. The ONE confirmation for every move,
    whichever display it is to."""
    from backend.core.adaptive_poll import until

    async def seen(st: Any) -> Optional[List[int]]:
        async def probe() -> Optional[List[int]]:
            now = await _window(actuator, st.app, st.pid, st.window_id)
            if now and now.get("window_id") in (st.window_id, None) and st.display_of(tuple(now["frame"])) == display:
                return [int(v) for v in now["frame"]]
            return None
        return await until(probe, budget_s=_num("JARVIS_GHOST_PLACE_CONFIRM_S", 5, 0.1, 120),
                           first_pause_s=_num("JARVIS_GHOST_PLACE_POLL_S", 0.05, 0.005, 5))
    return seen


async def _where_in_truth(window_id: int) -> Dict[str, Any]:
    """The window's Space and display as yabai knows them, and whether that
    Space is out of view (``desktop_truth``). {} when unknown."""
    from backend.core.desktop_truth import bounded_truth

    truth = await bounded_truth()
    if truth is None:
        return {}
    w = next((w for w in truth.windows if w.id == int(window_id)), None)
    if w is None:
        return {}
    display = next((d for d in truth.displays if d.id == w.display_id), None)
    return {"space": w.space, "display": w.display_id, "hidden": not w.reachable and not w.minimized,
            "display_space_in_view": display.space_in_view if display is not None else None}


async def _keep_keyboard_with_user(actuator: Any, state: Any, moved_pid: Optional[int], moved_window: Any,
                                   user_front: Optional[int], app: str) -> None:
    """After the move, the user's keyboard on THEIR screen: the moved window's
    app was in front -> the frontmost window left on their displays takes the
    focus (that app's own other window, when it is the one in front: focused
    by yabai); the move made JARVIS's app jump in front -> the user's app is
    given back. Each with a brief note."""
    from backend.core import ghost_mode

    now = await ghost_mode.input_state(actuator)
    front = now.get("front_pid") if now.get("ok") else None
    if moved_pid is None or front != moved_pid:
        return
    if user_front is not None and user_front != moved_pid:
        await ghost_mode.give_back_front(actuator, user_front, why=f"{app} jumped in front")
        return
    frames = [list(d.get("frame")) for d in state.user_displays()]
    nxt = await actuator.request({"cmd": "topmost_window", "frames": frames, "exclude_window": moved_window})
    if not (nxt.get("ok") and nxt.get("pid")):
        return
    if nxt["pid"] == moved_pid and nxt.get("window_id") is not None:
        # The same app's other window: THAT window takes the focus (activating
        # the app would leave its key window -- the one moved -- in front).
        from backend.core.desktop_truth import yabai_ask
        reply = await yabai_ask("window", "--focus", str(int(nxt["window_id"])))
        if reply.ok:
            await ghost_mode.say(f"{app}'s window is on my display now; your other one is in front.")
        return
    await ghost_mode.give_back_front(actuator, nxt["pid"], why=f"{app} is on my display now")


# ---------------------------------------------------------------------------
# The lease (crash-safe: written before the move)
# ---------------------------------------------------------------------------

async def _lease(app: str, window_id: Optional[int], frame: List[int], state: Any, ghost: Dict[str, Any], *,
                 space: Optional[int] = None, display: Optional[int] = None, already: bool = False,
                 was_fullscreen: bool = False) -> bool:
    """Record where the window came from, before it moves (or, already on the
    ghost display and not yet leased, that it is JARVIS's now -- so
    ``ghost_guard`` leaves it). True when recorded."""
    if window_id is None:
        return False
    try:
        from backend.core.desktop_truth import bounded_truth
        from backend.vision.ghost_persistence_manager import get_persistence_manager

        manager = get_persistence_manager()
        if already and await manager.get_window_state(int(window_id)) is not None:
            return True
        truth = await bounded_truth()
        g = truth.ghost() if truth is not None else None
        if display is None:
            home = state.display_of(tuple(frame))
            display = home.get("id") if home is not None and not already else None
        x, y, w, h = frame
        await manager.record_teleportation(
            window_id=int(window_id), app_name=app, original_space=int(space) if space is not None else -1,
            original_x=x, original_y=y, original_width=w, original_height=h,
            ghost_space=int(g.space_in_view) if g is not None and g.space_in_view is not None else -1,
            original_display=display, was_fullscreen=bool(was_fullscreen))
        return True
    except Exception as exc:  # noqa: BLE001 -- unrecorded: the caller does not move it
        logger.warning("[GhostPlacement] lease for %s not recorded: %s", app, exc)
        return False


async def _unlease(window_id: int, actuator: Any) -> None:
    """A move that did not happen: its lease is dropped -- only once the
    window is SEEN not on the ghost display (``where_is``)."""
    try:
        from backend.vision.ghost_persistence_manager import ON_GHOST, UNKNOWN, get_persistence_manager

        manager = get_persistence_manager()
        if await manager.where_is(int(window_id)) not in (ON_GHOST, UNKNOWN):
            await manager.record_return(int(window_id))
    except Exception as exc:  # noqa: BLE001
        logger.debug("[GhostPlacement] lease of %s kept: %s", window_id, exc)


# ---------------------------------------------------------------------------
# A launch out of sight
# ---------------------------------------------------------------------------

async def launch_on_ghost(app: str, *, consent: Optional[str] = None, actuator: Any = None) -> Placement:
    """Start *app* without bringing it forward and put the window it makes on
    JARVIS's display. An app already running with its window on the user's
    screen is :func:`to_ghost` with the caller's *consent* (decision 1 holds
    for it). NEVER raises (a stop of the caller does)."""
    from backend.core import desktop_open, desktop_watch as dw, ghost_mode
    from backend.core.action_contract import names_match

    actuator = actuator or _actuator()
    existing = await _window(actuator, app, None)
    if existing:
        return await to_ghost(app, consent=consent, window=existing, actuator=actuator)
    # Running without a window: no launch event will come -- its pid is asked
    # (a read: ax_front without "bring" changes nothing).
    running = await actuator.request({"cmd": "ax_front", "app": app})
    running_pid = running.get("pid") if running.get("ok") else None
    watch = dw.get_desktop_watch()
    if not (watch.start() and watch.live):
        return Placement(REFUSED, app, "the desktop is not being watched, so a launch out of sight could not be "
                                       "followed")
    before = await ghost_mode.input_state(actuator)
    user_front = before.get("front_pid") if before.get("ok") else None
    follow = _Follow(app, user_front, actuator, names_match, pid=running_pid)
    unsubscribe = watch.subscribe(follow.observe)
    try:
        opened = await desktop_open.open_app(app, background=True)
        if not opened.ok:
            return Placement(REFUSED, app, opened.describe())
        pid = running_pid or await follow.launched(_num("JARVIS_GHOST_LAUNCH_WAIT_S", 20, 1, 300))
        if pid is None:
            return Placement(FAILED, app, f"{app} did not start")
        await watch.watch_app(pid)
        # A window made before the watcher began observing is asked for once
        # (the race closed by evidence); else the watcher's window_created.
        first = await _window(actuator, app, pid) or await follow.first_window(
            _num("JARVIS_GHOST_LAUNCH_WAIT_S", 20, 1, 300))
        if first is None:
            return Placement(FAILED, app, f"{app} started but showed no window", pid)
        placed = await to_ghost(app, consent=OWN, pid=pid, window=first, actuator=actuator)
        follow.placing = placed.ok
        if placed.ok:
            # The app's next windows (a document after a splash) and any focus
            # it grabs are followed a while longer -- on events, then let go.
            asyncio.ensure_future(follow.linger(watch, unsubscribe,
                                                _num("JARVIS_GHOST_LAUNCH_GUARD_S", 20, 0, 600)))
            unsubscribe = None
        return placed
    finally:
        if unsubscribe is not None:
            unsubscribe()
            if follow.pid is not None:
                await watch.unwatch_app(follow.pid)


class _Follow:
    """What a launch out of sight listens for on the desktop watch: the app
    launching, its windows appearing, and its activating itself."""

    def __init__(self, app: str, user_front: Optional[int], actuator: Any, names_match: Any, *,
                 pid: Optional[int] = None) -> None:
        self.app, self.user_front, self.actuator, self._names = app, user_front, actuator, names_match
        self.pid: Optional[int] = pid
        self.placing = False
        #: A task's own windows (ghost_mode.OwnWindows): each window placed is added.
        self.own: Any = None
        loop = asyncio.get_running_loop()
        self._launched: "asyncio.Future" = loop.create_future()
        self._window: "asyncio.Future" = loop.create_future()
        self._giving_back = False

    def _is_it(self, detail: Dict[str, Any]) -> bool:
        if self.pid is not None:
            return detail.get("pid") == self.pid
        return bool(self._names(self.app, detail.get("app")) or self._names(self.app, detail.get("bundle")))

    async def observe(self, event: Any) -> None:
        from backend.core import desktop_watch as dw

        if event.kind == dw.APP_LAUNCHED and self._is_it(event.detail) and not self._launched.done():
            self.pid = event.detail.get("pid")
            self._launched.set_result(self.pid)
        elif event.kind == dw.APP_ACTIVATED and self._is_it({"pid": event.state.pid, "app": event.state.app,
                                                             "bundle": event.state.bundle}):
            if self.pid is None and event.state.pid is not None and not self._launched.done():
                self.pid = event.state.pid
                self._launched.set_result(self.pid)
            await self._give_back()
        elif event.kind == dw.WINDOW_CREATED and self.pid is not None and event.detail.get("pid") == self.pid:
            if not self._window.done():
                self._window.set_result(dict(event.detail))
            elif self.placing:
                placed = await to_ghost(self.app, consent=OWN, pid=self.pid, window=dict(event.detail),
                                        actuator=self.actuator)
                if placed.ok and self.own is not None:
                    self.own.add(placed.window_id)

    async def _give_back(self) -> None:
        """The app took the front on its own: the user's app back, at once
        (decision 4)."""
        from backend.core import ghost_mode

        if self._giving_back or self.user_front is None or self.user_front == self.pid:
            return
        self._giving_back = True
        try:
            await ghost_mode.give_back_front(self.actuator, self.user_front, why=f"{self.app} jumped in front")
        finally:
            self._giving_back = False

    async def launched(self, timeout: float) -> Optional[int]:
        """The launched app's pid, from the watch's app_launched (or its
        activating), or None within *timeout*. Stopped with the command
        (``command_cancel``): the wait is cut off, the watch keeps its future."""
        from backend.core import command_cancel

        try:
            return await command_cancel.race(asyncio.wait_for(asyncio.shield(self._launched), timeout=timeout))
        except asyncio.TimeoutError:
            return None

    async def first_window(self, timeout: float) -> Optional[Dict[str, Any]]:
        """The launched app's first window, or None within *timeout*; stopped
        with the command, as :meth:`launched`."""
        from backend.core import command_cancel

        try:
            return await command_cancel.race(asyncio.wait_for(asyncio.shield(self._window), timeout=timeout))
        except asyncio.TimeoutError:
            return None

    async def linger(self, watch: Any, unsubscribe: Any, seconds: float) -> None:
        """Keep following the app's windows and focus for *seconds* (a period
        of attention, set by JARVIS_GHOST_LAUNCH_GUARD_S -- not a wait for
        anything to be ready), then let go."""
        try:
            await asyncio.sleep(seconds)
        finally:
            unsubscribe()
            if self.pid is not None:
                await watch.unwatch_app(self.pid)


def new_window_shortcut() -> Dict[str, Any]:
    """``JARVIS_GHOST_NEW_WINDOW_SHORTCUT`` ("cmd+n": the Mac's own "new
    window/document" binding) as the worker's ``ax_menu`` ``shortcut``: its key
    and Accessibility's modifier mask (shift 1, option 2, control 4; 8 when
    the command key is NOT part of it)."""
    raw = (os.environ.get("JARVIS_GHOST_NEW_WINDOW_SHORTCUT") or "cmd+n").strip().lower()
    parts = [p.strip() for p in raw.replace("-", "+").split("+") if p.strip()]
    key = parts[-1] if parts else "n"
    mods = set(parts[:-1])
    mask = (1 if "shift" in mods else 0) | (2 if mods & {"option", "opt", "alt"} else 0) | \
        (4 if mods & {"control", "ctrl"} else 0) | (0 if mods & {"cmd", "command"} else 8)
    return {"key": key, "modifiers": mask}


async def own_window_on_ghost(app: str, *, actuator: Any = None) -> Placement:
    """A window of JARVIS's OWN for *app* on JARVIS's display -- the user's
    windows left where they are (see the module docstring). PLACED / ALREADY
    with its window; NO_OWN_WINDOW when the app offers no way to make one
    (the caller may then ask for the user's); REFUSED / FAILED otherwise.
    NEVER raises (a stop of the caller does)."""
    from backend.core import desktop_watch as dw, ghost_mode
    from backend.core.action_contract import names_match
    from backend.vision.ghost_persistence_manager import ON_GHOST, get_persistence_manager

    actuator = actuator or _actuator()
    try:
        records = await get_persistence_manager().get_all_window_states()
    except Exception:  # noqa: BLE001 -- no record readable: none taken as JARVIS's
        records = {}
    for wid, rec in records.items():
        if names_match(app, rec.app_name) and await get_persistence_manager().where_is(int(wid)) == ON_GHOST:
            found = await _window(actuator, app, None, int(wid))
            if found and found.get("frame"):
                return Placement(ALREADY, app, f"{app} is on my display already", found.get("pid"), int(wid),
                                 [int(v) for v in found["frame"]])
    running = await actuator.request({"cmd": "ax_front", "app": app})
    pid = running.get("pid") if running.get("ok") else None
    if pid is None:
        return await launch_on_ghost(app, consent=OWN, actuator=actuator)
    watch = dw.get_desktop_watch()
    if not (watch.start() and watch.live):
        return Placement(REFUSED, app, "the desktop is not being watched, so a window of my own could not be "
                                       "followed")
    before = await ghost_mode.input_state(actuator)
    follow = _Follow(app, before.get("front_pid") if before.get("ok") else None, actuator, names_match, pid=pid)
    unsubscribe = watch.subscribe(follow.observe)
    await watch.watch_app(int(pid))
    try:
        pressed = await actuator.request({"cmd": "ax_menu", "pid": int(pid), "shortcut": new_window_shortcut()})
        if not pressed.get("ok"):
            return Placement(NO_OWN_WINDOW, app, f"{app} has no new-window command I can use "
                                                 f"({pressed.get('error') or 'refused'})", pid)
        made = await follow.first_window(_num("JARVIS_GHOST_NEW_WINDOW_WAIT_S", 10, 0.5, 120))
        if made is None:
            return Placement(FAILED, app, f"{app} made no new window", pid)
        return await to_ghost(app, consent=OWN, pid=pid, window=made, actuator=actuator)
    finally:
        unsubscribe()
        await watch.unwatch_app(int(pid))


@asynccontextmanager
async def kept_on_ghost(app: str, pid: Optional[int], own: Any, *, actuator: Any = None) -> AsyncIterator[bool]:
    """For a task's whole run in *app* (process *pid*): every window it makes
    goes to JARVIS's display -- leased, and added to *own*
    (``ghost_mode.OwnWindows``) -- and focus it grabs is given back. Yields
    whether it is kept (False: no watch, or no pid; the task still runs)."""
    from backend.core import desktop_watch as dw, ghost_mode
    from backend.core.action_contract import names_match

    actuator = actuator or _actuator()
    watch = dw.get_desktop_watch()
    if pid is None or not (watch.start() and watch.live):
        yield False
        return
    before = await ghost_mode.input_state(actuator)
    follow = _Follow(app, before.get("front_pid") if before.get("ok") else None, actuator, names_match,
                     pid=int(pid))
    follow.own, follow.placing = own, True
    follow._window.set_result(None)                 # every window from now on is placed, none awaited
    unsubscribe = watch.subscribe(follow.observe)
    await watch.watch_app(int(pid))
    try:
        yield True
    finally:
        unsubscribe()
        await watch.unwatch_app(int(pid))


_SELF_PRESERVATION = ("j.a.r.v.i.s", "jarvis", "localhost:3000", "localhost:8080", "127.0.0.1:3000", "127.0.0.1:8080")


def _is_jarvis_ui(title: Any) -> bool:
    low = str(title or "").lower()
    return any(k in low for k in _SELF_PRESERVATION)


def proportion_between(frame: Sequence[int], from_display: Dict[str, Any],
                       to_display: Dict[str, Any]) -> Optional[List[int]]:
    """Map *frame* ``[x, y, w, h]`` proportionally from *from_display*'s
    visible area onto *to_display*'s visible area."""
    if not frame or len(frame) != 4 or not from_display or not to_display:
        return None
    src = from_display.get("visible") or from_display.get("frame")
    dst = to_display.get("visible") or to_display.get("frame")
    if not src or not dst:
        return None
    fx, fy, fw, fh = (float(v) for v in src)
    tx, ty, tw, th = (int(v) for v in dst)
    if fw <= 0 or fh <= 0 or tw <= 0 or th <= 0:
        return None
    x, y, w, h = (float(v) for v in frame)
    min_w, min_h = min(40, tw), min(40, th)
    nw = max(min_w, min(tw, int(round(w * tw / fw))))
    nh = max(min_h, min(th, int(round(h * th / fh))))
    nx = max(tx, min(tx + tw - nw, int(round(tx + (x - fx) * tw / fw))))
    ny = max(ty, min(ty + th - nh, int(round(ty + (y - fy) * th / fh))))
    return [nx, ny, nw, nh]


def tile_into(count: int, display: Dict[str, Any]) -> List[List[int]]:
    """Divide *display*'s visible area into *count* non-overlapping tiles so
    multiple windows placed on JARVIS's display do not occlude each other."""
    if count <= 0 or not display:
        return []
    box = display.get("visible") or display.get("frame")
    if not box or len(box) != 4:
        return []
    vx, vy, vw, vh = (int(v) for v in box)
    cols = math.ceil(math.sqrt(count))
    rows = math.ceil(count / cols)
    cw, ch = max(1, vw // cols), max(1, vh // rows)
    tiles: List[List[int]] = []
    for i in range(count):
        r, c = divmod(i, cols)
        tiles.append([vx + c * cw, vy + r * ch, cw, ch])
    return tiles


async def all_to_ghost(app: str, *, consent: Optional[str] = None, actuator: Any = None) -> List[Placement]:
    """Place every open window of *app* on JARVIS's display (tiled so none
    occludes another in the shared stream), checking consent before any move.
    NEVER raises."""
    from backend.core import desktop_truth as dt, desktop_watch as dw
    from backend.core.action_contract import names_match

    actuator = actuator or _actuator()
    watch = dw.get_desktop_watch()
    state = watch.state
    if not (watch.live and state is not None and state.displays):
        return [Placement(REFUSED, app, "the desktop is not being watched, so a move could not be confirmed")]
    ghost = next((d for d in state.displays if state.is_jarviss(d)), None)
    if ghost is None:
        return [Placement(REFUSED, app, "JARVIS's own display is not there")]

    reply = await actuator.request({"cmd": "ax_window", "app": app, "all": True})
    found: List[Dict[str, Any]] = []
    seen_ids: set = set()
    raw_list: List[Dict[str, Any]] = []
    if reply.get("ok") and isinstance(reply.get("windows"), list):
        for w in reply["windows"]:
            if isinstance(w, dict) and w.get("frame"):
                raw_list.append({**w, "pid": w.get("pid") or reply.get("pid")})
    elif reply.get("ok") and reply.get("frame"):
        raw_list.append(dict(reply))

    for w in raw_list:
        if _is_jarvis_ui(w.get("window")):
            continue
        wid = w.get("window_id")
        if wid is not None:
            seen_ids.add(int(wid))
        found.append(w)

    truth = await dt.bounded_truth()
    fallback_pid = next((w.get("pid") for w in found if w.get("pid") is not None), None)
    if fallback_pid is None and state.running:
        fallback_pid = next((a.get("pid") for a in state.running if names_match(app, a.get("app"))), None)
    if truth is not None:
        for tw in truth.windows:
            if not names_match(app, tw.app) or tw.minimized or int(tw.id) in seen_ids:
                continue
            if _is_jarvis_ui(tw.title):
                continue
            disp = next((d for d in state.displays if d.get("id") == tw.display_id), None)
            frame = list(disp.get("frame") or (0, 0, 800, 600)) if disp is not None else [0, 0, 800, 600]
            seen_ids.add(int(tw.id))
            found.append({"ok": True, "pid": fallback_pid, "window": tw.title or "", "window_id": int(tw.id),
                          "frame": frame})

    if not found:
        return [Placement(FAILED, app, f"{app} has no window I can find")]

    if consent not in (NAMED, ASKED, OWN):
        for w in found:
            if state.display_of(tuple(int(v) for v in w["frame"])) != ghost:
                wid = w.get("window_id")
                frame = [int(v) for v in w["frame"]]
                return [Placement(NEEDS_CONSENT, app, f"{app}'s window is on your screen",
                                  w.get("pid"), wid, frame,
                                  question=f"{app} is on your screen. Shall I move it to my display while I work in it?")]

    if len(found) == 1:
        w = found[0]
        return [await to_ghost(app, consent=consent, pid=w.get("pid"), window=w, actuator=actuator)]

    tiles = tile_into(len(found), ghost)
    results: List[Placement] = []
    for w, tile in zip(found, tiles):
        results.append(await to_ghost(app, consent=consent, pid=w.get("pid"), window=w, target=tile,
                                      actuator=actuator))
    return results


async def hand_back(app: Optional[str] = None, *, window_id: Optional[int] = None,
                    actuator: Any = None, to: Optional[Dict[str, Any]] = None) -> List[Placement]:
    """Return leased window(s) (filtered by *app* / *window_id*, or all) from
    JARVIS's display back to the user's screen (*to*: that display of theirs;
    by default the one they work on, ``desktop_open.target_display``),
    proportionally resized to its visible area and focused -- with the windows that serve each one there
    (its child windows, dialogs and panels: ``DesktopTruth.dependents_of``),
    so no alert raised while JARVIS worked is left stranded on its display;
    a dialog arrives last and takes the focus, as a modal must. Keeps the
    lease when screens sleep or a move fails. NEVER raises."""
    from backend.core import desktop_open, desktop_truth as dt, desktop_watch as dw
    from backend.core.action_contract import names_match
    from backend.vision.ghost_persistence_manager import ELSEWHERE, GONE, UNKNOWN, get_persistence_manager

    actuator = actuator or _actuator()
    watch = dw.get_desktop_watch()
    state = watch.state
    if not (watch.live and state is not None and state.displays):
        return [Placement(REFUSED, app or "", "the desktop is not being watched, so a move could not be confirmed")]
    ghost = next((d for d in state.displays if state.is_jarviss(d)), None)
    user_display = to if to is not None and not state.is_jarviss(to) else desktop_open.target_display(state, state)
    if user_display is None:
        return [Placement(REFUSED, app or "", "there is no user display to return windows to")]

    manager = get_persistence_manager()
    records = await manager.get_all_window_states()
    selected = []
    for wid, rec in records.items():
        if window_id is not None and int(wid) != int(window_id):
            continue
        if app and not names_match(app, rec.app_name):
            continue
        selected.append((int(wid), rec.app_name,
                         [int(rec.original_x), int(rec.original_y), int(rec.original_width), int(rec.original_height)],
                         None, True, bool(getattr(rec, "was_fullscreen", False))))

    if not selected and app:
        found = await _window(actuator, app, None, window_id)
        if found and found.get("frame") and ghost is not None and state.display_of(tuple(found["frame"])) == ghost:
            selected.append((found.get("window_id"), app, [int(v) for v in found["frame"]],
                             found.get("pid"), False, False))

    if not selected:
        return []
    # Read before anything moves: which windows serve each one, where it is.
    truth = await dt.bounded_truth()
    leased_ids = [int(w) for w in records]

    seen_on_user = _seen_on(actuator, user_display)

    outcomes: List[Placement] = []
    for wid, app_name, orig_frame, pid, leased, was_fullscreen in selected:
        if wid is not None and leased:
            where, why = await manager.where(wid)
            if where == UNKNOWN:
                error = PlacementError(why)
                outcomes.append(Placement(REFUSED, app_name,
                                          f"I can't tell where {app_name}'s window is ({error.said}); "
                                          "I still have it on record", pid=pid, window_id=wid, error=error))
                continue
            if where == GONE:
                await manager.record_return(wid)
                outcomes.append(Placement(FAILED, app_name, f"{app_name}'s window was closed",
                                          pid=pid, window_id=wid))
                continue
            if where == ELSEWHERE:
                await manager.record_return(wid)
                outcomes.append(Placement(ALREADY, app_name, f"{app_name} is on your screen already",
                                          pid=pid, window_id=wid))
                continue
        now = await _window(actuator, app_name, pid, wid)
        if now and now.get("frame"):
            current_frame = [int(v) for v in now["frame"]]
            pid = now.get("pid") or pid
        elif ghost is not None:
            current_frame = desktop_open.fit_into(orig_frame, ghost) or orig_frame
        else:
            current_frame = orig_frame

        target = (proportion_between(current_frame, ghost, user_display) if ghost is not None
                  else desktop_open.fit_into(orig_frame, user_display))
        moving = replace(state, app=app_name, pid=pid, window_id=wid, frame=tuple(current_frame))
        placed = await desktop_open.move_to_display(moving, user_display, target, seen_on_user)
        if not placed:
            outcomes.append(Placement(FAILED, app_name, f"{app_name}'s window did not return to your screen",
                                      pid, wid, current_frame))
            continue
        dependents = await _dependents_back(truth, wid, leased_ids, app_name, ghost, user_display, state,
                                            seen_on_user)
        focus = next((d for d in reversed(dependents) if d.ended == PLACED), None)
        focus_wid = focus.window_id if focus is not None else wid
        if focus_wid is not None:
            await dt.yabai_ask("window", "--focus", str(int(focus_wid)))
        if pid is not None:
            await actuator.request({"cmd": "ax_front", "pid": int(pid), "bring": True})
        summary, error = f"{app_name} is back on your screen", None
        if was_fullscreen:
            from backend.core import window_fullscreen as wf
            again = await wf.restore(actuator, pid, wid, watch=watch)
            summary, error = ((summary + ", in full screen again", None) if again.ok else
                              (f"{summary}, but not in full screen again: {again.reason.said}", again.reason))
        if wid is not None and leased:
            await manager.record_return(wid)
        logger.info("[GhostPlacement] handed back %s's window %s -> %s", app_name, current_frame, placed)
        outcomes.append(Placement(PLACED, app_name, summary, pid, wid, placed, error=error))
        outcomes.extend(dependents)
    return outcomes


async def _dependents_back(truth: Any, wid: Optional[int], leased_ids: Sequence[int], app_name: str,
                           ghost: Optional[Dict[str, Any]], user_display: Dict[str, Any], state: Any,
                           seen_on_user: Any) -> List[Placement]:
    """Move the windows that serve *wid* on the display it left -- JARVIS's,
    or one of the user's (*ghost*: that display; read in *truth* before *wid*
    moved) -- to *user_display*, each in proportion as its window was. One
    that does not arrive is said (FAILED, :data:`DEPENDENT` in its summary),
    never left unspoken. NEVER raises."""
    from backend.core import desktop_open

    if truth is None or wid is None:
        return []
    try:
        dependents = truth.dependents_of(wid, exclude=leased_ids)
    except Exception:  # noqa: BLE001
        logger.debug("[GhostPlacement] dependents of %s unknown", wid, exc_info=True)
        return []
    out: List[Placement] = []
    left = _display_said(state, ghost)
    for w in dependents:
        if w.frame is None:
            out.append(Placement(FAILED, app_name, f"{app_name}'s {DEPENDENT} stayed on {left} (no frame)",
                                 w.pid, w.id, serves=wid))
            continue
        frame = list(w.frame)
        target = (proportion_between(frame, ghost, user_display) if ghost is not None
                  else desktop_open.fit_into(frame, user_display))
        moving = replace(state, app=app_name, pid=w.pid, window_id=w.id, frame=tuple(frame))
        try:
            placed = await desktop_open.move_to_display(moving, user_display, target, seen_on_user)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[GhostPlacement] %s's %s %s did not move: %r", app_name, DEPENDENT, w.id, exc)
            placed = None
        if placed:
            out.append(Placement(PLACED, app_name, f"{app_name}'s {DEPENDENT} is back too" if left == _MINE
                                 else f"{app_name}'s {DEPENDENT} moved with it", w.pid, w.id, placed, serves=wid))
        else:
            out.append(Placement(FAILED, app_name, f"{app_name}'s {DEPENDENT} stayed on {left}", w.pid, w.id,
                                 frame, serves=wid))
    if out:
        logger.info("[GhostPlacement] %s: %d dependent window(s) of %s handed back, %d stayed", app_name,
                    sum(p.ended == PLACED for p in out), wid, sum(p.ended != PLACED for p in out))
    return out


from_ghost = hand_back


#: How JARVIS's own display is named to the user.
_MINE = "my display"


def _display_said(state: Any, display: Optional[Dict[str, Any]]) -> str:
    """*display* as the user is told of it: JARVIS's is "my display"; one of
    theirs by its name."""
    if display is None or state.is_jarviss(display):
        return _MINE
    return f'"{display.get("name") or "that display"}"'


def displays_said(state: Any) -> str:
    """Every display there is, as a refusal lists them: the user's by name
    (the main one said), JARVIS's own as such."""
    said = [f'"{d.get("name")}"' + (" (main)" if d.get("main") else "") for d in state.user_displays()]
    if any(state.is_jarviss(d) for d in state.displays):
        said.append("my own display")
    return ", ".join(said) or "none"


def display_named(state: Any, name: Any) -> Tuple[Optional[Dict[str, Any]], str]:
    """The one display of the user's whose name *name* names
    (``action_contract.names_match``: every word of the shorter in the
    longer, or one run together), and "" -- or None and why not: no display
    is so named, or several are (never one picked of them)."""
    from backend.core.action_contract import names_match

    found = [d for d in state.user_displays() if names_match(name, d.get("name"))]
    if len(found) == 1:
        return found[0], ""
    if not found:
        return None, f'there is no display of yours called "{name}" (your displays: {displays_said(state)})'
    return None, (f'"{name}" could be any of {", ".join(_display_said(state, d) for d in found)}: '
                  "say which one")


async def _window_titled(actuator: Any, app: str, title: Optional[str]) -> Tuple[Optional[Dict[str, Any]], str]:
    """*app*'s window titled *title* (``names_match``), or -- without one --
    the window the app works in; and "", or None and why not (no such
    window, several so titled: never one picked of them)."""
    from backend.core.action_contract import names_match

    if not str(title or "").strip():
        found = await _window(actuator, app, None)
        return (found, "") if found else (None, f"{app} has no window I can find")
    listed = await actuator.request({"cmd": "ax_window", "app": app, "all": True})
    if not listed.get("ok"):
        return None, f"{app}'s windows could not be read: {listed.get('error') or 'no answer'}"
    windows = [w for w in listed.get("windows") or () if w.get("frame")]
    matching = [w for w in windows if names_match(title, w.get("window"))]
    if len(matching) == 1:
        return {**matching[0], "pid": listed.get("pid")}, ""
    titles = ", ".join(f'"{w.get("window")}"' for w in windows if w.get("window")) or "none with a title"
    if not matching:
        return None, f'{app} has no window called "{title}" (its windows: {titles})'
    return None, f'several of {app}\'s windows are called "{title}" ({titles}): say which one'


async def to_display(app: str, *, display: Optional[str] = None, jarvis: bool = False,
                     window: Optional[str] = None, actuator: Any = None) -> Placement:
    """Move *app*'s window (*window*: the one so titled; else the one it works
    in) to the user's display named *display*, or -- *jarvis* -- to JARVIS's
    own display, out of their sight. The user asked for it: that is the
    consent (``NAMED``). Each way is the one that already exists for it:

    * to JARVIS's display -- :func:`to_ghost` (leased first, so it comes
      back; the user's keyboard kept on their screen);
    * from JARVIS's display to one of theirs -- :func:`hand_back` to that
      display (the lease returned, its dialogs with it);
    * between the user's displays -- moved in proportion from one visible
      area to the other (:func:`proportion_between`) by the window manager
      that owns it (``desktop_open.move_to_display``: yabai when it tiles
      the window, Accessibility otherwise -- no yabai needed), its dialogs
      with it, confirmed by asking the app where it is (:func:`_seen_on`).

    A window on a Space not in view is refused (the user's screen is never
    switched to reach it). NEVER raises (a stop of the caller does)."""
    from backend.core import desktop_open, desktop_watch as dw
    from backend.core.desktop_truth import bounded_truth

    actuator = actuator or _actuator()
    watch = dw.get_desktop_watch()
    state = watch.state
    if not (watch.live and state is not None and state.displays):
        return Placement(REFUSED, app, "the desktop is not being watched, so a move could not be confirmed")
    if jarvis == bool(str(display or "").strip()):
        return Placement(REFUSED, app, "say one place to move it to: a display of yours by its name, or my own display")
    if jarvis:
        dest = next((d for d in state.displays if state.is_jarviss(d)), None)
        if dest is None:
            return Placement(REFUSED, app, "my own display is not there")
    else:
        dest, why = display_named(state, display)
        if dest is None:
            return Placement(REFUSED, app, why)
    found, why = await _window_titled(actuator, app, window)
    if found is None or not found.get("frame"):
        return Placement(FAILED, app, why or f"{app} has no window I can find")
    frame = [int(v) for v in found["frame"]]
    pid, wid = found.get("pid"), found.get("window_id")
    here = state.display_of(tuple(frame))
    named = _display_said(state, dest)
    if here == dest:
        return Placement(ALREADY, app, f"{app} is on {named} already", pid, wid, frame)
    if state.is_jarviss(dest):
        return await to_ghost(app, consent=NAMED, pid=pid, window=found, actuator=actuator)
    if here is not None and state.is_jarviss(here):
        back = await hand_back(app, window_id=wid, actuator=actuator, to=dest)
        main = next((p for p in back if p.serves is None), None)
        if main is None:
            return Placement(FAILED, app, f"{app}'s window did not move to {named}", pid, wid, frame)
        if main.ok:
            return replace(main, summary=f"{app} is on {named} now")
        return main
    if wid is None:
        return Placement(FAILED, app, f"I can't tell which of {app}'s windows that is, so it was not moved")
    hidden = _on_a_hidden_space(app, await _where_in_truth(wid), pid, wid, frame, offer_own=False)
    if hidden is not None:
        return hidden
    truth = await bounded_truth()                  # which windows serve it, read before it moves
    target = (proportion_between(frame, here, dest) if here is not None
              else desktop_open.fit_into(frame, dest))
    moving = replace(state, app=app, pid=pid, window=str(found.get("window") or ""), window_id=wid,
                     frame=tuple(frame))
    seen = _seen_on(actuator, dest)
    placed = await desktop_open.move_to_display(moving, dest, target, seen)
    if not placed:
        return Placement(FAILED, app, f"{app}'s window did not end on {named}", pid, wid, frame)
    stayed = [p.summary for p in await _dependents_back(truth, wid, (), app, here, dest, state, seen) if not p.ok]
    logger.info("[GhostPlacement] %s's window %s -> %s %s", app, frame, named, placed)
    return Placement(PLACED, app, f"{app} is on {named} now" + (f"; but {'; '.join(stayed)}" if stayed else ""),
                     pid, wid, placed)


#: How a window that serves another is named to the user.
DEPENDENT = "dialog"


def _actuator() -> Any:
    from backend.ghost_hands.silent_actuator import SilentActuator
    return SilentActuator.get_instance()


__all__ = ["ALREADY", "ASKED", "FAILED", "NAMED", "NEEDS_CONSENT", "OWN", "PLACED", "Placement", "REFUSED",
           "all_to_ghost", "display_named", "displays_said", "from_ghost", "hand_back", "launch_on_ghost",
           "proportion_between", "tile_into", "to_display", "to_ghost"]
