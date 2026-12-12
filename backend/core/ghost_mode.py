"""
ghost_mode - whether the hands are working on JARVIS's own display, and its rules.

The Ghost Workspace (docs/architecture/GHOST_WORKSPACE.md): JARVIS works in
apps whose windows are on its own virtual display, out of the user's sight,
and never takes the user's focus, cursor or keyboard to do it. Which display
a goal is worked on is MEASURED for each goal -- the window the hands read
(the CGEvent worker's ``ax_window``: the same window ``ax_view`` reads)
against the ghost display's live geometry (``ghost_geometry``) -- never
assumed from what was asked.

:func:`workspace_for` answers once per goal:

* GHOST -- the window is on the ghost display. The hands then (backend.core.
  app_hands): never bring the app forward or open it in front; write fields
  without focusing them; refuse "focus"; send keystrokes to the app's own
  process, and only into the control that already has its cursor; watch the
  user's front app after every operation and give it back at once if
  JARVIS's app took it (with a brief spoken note); click, as the last
  resort, only with a click posted to the app's window -- the user's cursor
  never touched (backend.ghost_hands.pid_click).
* USER -- anywhere else (or the app is not running yet): the hands work as
  they always have, in front, on the user's screen.

Asked to work ON the ghost display (``require=True``, the task flow's "in the
background"), a window that is not there is refused with why -- putting it
there is placement's job (Part 3), never the hands'.

Every rule that reads the user's input state reads it from the worker
(``input_state``): secure keyboard entry, the lock, the front app.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class OwnWindows:
    """The windows a background task made its own on JARVIS's display, in
    the order they appeared (``ghost_placement.kept_on_ghost`` adds each one
    it moves there). The hands work in the newest still open: an app that
    replaces its window mid-task (TextEdit's Open panel, then the document
    "New Document" makes) is followed to the new one -- and never to one of
    the user's windows, which are never in this list."""

    def __init__(self, first: Optional[int] = None) -> None:
        self._ids: List[int] = [int(first)] if first is not None else []

    def add(self, window_id: Optional[int]) -> None:
        if window_id is not None and int(window_id) not in self._ids:
            self._ids.append(int(window_id))

    def gone(self, window_id: Optional[int]) -> bool:
        """*window_id* closed; True when another of the task's windows is left."""
        if window_id is not None and int(window_id) in self._ids:
            self._ids.remove(int(window_id))
        return bool(self._ids)

    def current(self) -> Optional[int]:
        return self._ids[-1] if self._ids else None

    def all(self) -> List[int]:
        return list(self._ids)


@dataclass(frozen=True)
class Workspace:
    ghost: bool
    pid: Optional[int] = None
    window: str = ""
    frame: Optional[tuple] = None
    geometry: Any = None                 # ghost_geometry.GhostGeometry when ghost
    why: str = ""                        # when it is not what was required
    #: The ONE window the hands are bound to (JARVIS's own, in a background
    #: task): every read, and every keystroke, is for it -- never another of
    #: the app's windows. None: the app's window a person works in.
    window_id: Optional[int] = None
    #: A background task's own windows (:class:`OwnWindows`): when set, the
    #: window bound is the newest of them still open.
    own: Optional[OwnWindows] = None

    def bound(self) -> Optional[int]:
        """The one window the hands work in, or None (the app's window)."""
        if self.own is not None and self.own.current() is not None:
            return self.own.current()
        return self.window_id

    def target(self) -> Dict[str, Any]:
        """The worker's arguments for this window: ``window_id`` when bound."""
        bound = self.bound()
        return {"window_id": int(bound)} if bound is not None else {}

    def within(self) -> Dict[str, Any]:
        """The ghost display as the worker's ``pid_click`` takes it."""
        g = self.geometry
        return {"display_id": g.display_id, "name": g.name, "frame": list(g.frame),
                "visible": list(g.visible), "scale": g.scale} if g is not None else {}

    def note(self, app: str) -> str:
        """What the hands' brain is told about working here (a per-turn note:
        the system prompt and tools stay the same in both modes, so the
        prompt cache keeps them)."""
        if not self.ghost:
            return ""
        return (f"{app}'s window is on JARVIS's own display, out of the user's sight: work through its "
                "controls without taking the user's focus. \"focus\" is not available here; type into a "
                "field by its id, or into the control that already has the cursor. \"click\" is the last "
                "resort, only for a control that cannot be pressed. The window is leased on JARVIS's "
                "display and will be handed back to the user's screen when they ask.")


USER = Workspace(ghost=False)


async def workspace_for(actuator: Any, app: str, *, require: bool = False,
                        window_id: Optional[int] = None, own: Optional[OwnWindows] = None) -> Workspace:
    """Where *app*'s window is: GHOST or USER (:class:`Workspace`). With
    *require*, a window not on the ghost display is refused (``why``). With
    *window_id*, THAT window (bound: a background task's own), refused when it
    is gone; with *own*, the newest of the task's own windows. NEVER raises."""
    if window_id is None and own is not None:
        window_id = own.current()
    from backend.core import ghost_geometry

    try:
        geometry = await ghost_geometry.current()
    except Exception as exc:  # noqa: BLE001
        logger.debug("[GhostMode] ghost geometry unreadable: %s", exc)
        geometry = None
    if geometry is None:
        return Workspace(False, why="JARVIS's own display is not there (or not known right now)") if require \
            else USER
    try:
        window = await actuator.request({"cmd": "ax_window", "app": app,
                                         **({"window_id": int(window_id)} if window_id is not None else {})})
    except Exception as exc:  # noqa: BLE001
        window = {"ok": False, "error": str(exc)}
    box = window.get("frame") if window.get("ok") else None
    if not box or len(box) != 4:
        why = f"{app} has no window I can find ({window.get('error') or 'none open'})"
        return Workspace(False, why=why) if require else USER
    x, y, w, h = (float(v) for v in box)
    on_ghost = geometry.contains(x + w / 2.0, y + h / 2.0)
    if not on_ghost:
        return Workspace(False, pid=window.get("pid"), window=str(window.get("window") or ""), frame=tuple(box),
                         why=f"{app}'s window is on your screen, not on JARVIS's display") if require else USER
    return Workspace(True, pid=window.get("pid"), window=str(window.get("window") or ""), frame=tuple(box),
                     geometry=geometry, window_id=int(window_id) if window_id is not None else None, own=own)


async def input_state(actuator: Any) -> Dict[str, Any]:
    """The worker's reading of the user's input state (``input_state``), or
    ``{"ok": False}``. Unknown is never "safe"."""
    try:
        state = await actuator.request({"cmd": "input_state"})
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    return state if isinstance(state, dict) else {"ok": False}


async def say(text: str) -> None:
    """A brief line to the user, the way JARVIS speaks (``safe_say``: to the
    command's own voice when there is one; mute and presence respected).
    Never raises: an unsaid line is logged and the work goes on."""
    try:
        from backend.core.supervisor.unified_voice_orchestrator import safe_say
        await safe_say(text, source="ghost_workspace")
    except Exception as exc:  # noqa: BLE001
        logger.info("[GhostMode] not said (%s): %s", type(exc).__name__, text)


async def give_back_front(actuator: Any, user_pid: Optional[int], *, why: str) -> bool:
    """Put the user's app *user_pid* back in front -- at once, confirmed by
    the worker (``ax_front`` reads until it is) -- with a brief spoken note
    (the operator's decision, 2026-11-15). *why* names what took it ("That
    app jumped in front"). True when the user's app is in front again."""
    if user_pid is None:
        return False
    try:
        back = await actuator.request({"cmd": "ax_front", "pid": int(user_pid), "bring": True})
    except Exception as exc:  # noqa: BLE001
        back = {"ok": False, "error": str(exc)}
    if back.get("front"):
        await say(f"{why}; you're back where you were.")
        return True
    await say(f"{why}, and I couldn't put yours back; sorry.")
    return False


async def keep_user_front(actuator: Any, workspace: "Workspace", user_front: Optional[int]
                          ) -> "tuple[Optional[int], bool]":
    """After an operation on JARVIS's display: the user's app still in front?
    If JARVIS's app (*workspace*'s) took the front, it is given back at once
    with a brief note (decision 4); if the USER changed it, it is followed,
    never fought. ``(the user's front app now, given back)``."""
    state = await input_state(actuator)
    front = state.get("front_pid") if state.get("ok") else None
    if front is None or front == user_front:
        return user_front, False
    if front != workspace.pid:
        return front, False                           # the user's own change: theirs to make
    if user_front is None:
        return user_front, False                      # nothing known to give back to
    return user_front, await give_back_front(actuator, user_front, why="That app jumped in front")


async def gated_click(actuator: Any, workspace: "Workspace", target: Dict[str, Any]) -> Dict[str, Any]:
    """A click on JARVIS's display, the user's cursor never touched: the
    worker's ``pid_click`` posts it to the app's process, addressed to its
    window (*target*: ``{"view", "id"}`` -- a control's centre, in its own
    window -- or ``{"point": [x, y]}``, global points). Gated: JARVIS's
    display only, the screen lease held, the screen known unlocked. The
    caller checks the user's front app after it (``keep_user_front``)."""
    if not workspace.ghost:
        return {"ok": False, "error": "a click is only for JARVIS's own display"}
    from backend.core.screen_lease import held_here
    if not held_here():
        # One actor on JARVIS's display at a time: only the one holding the
        # screen lease (the hands, the sight agent) -- never a loop beside them.
        return {"ok": False, "error": "no screen lease is held, so nothing was clicked"}
    state = await input_state(actuator)
    if not state.get("ok") or state.get("screen_locked") is not False:
        return {"ok": False, "error": "the screen is locked (or that cannot be told), so nothing was clicked"}
    return await actuator.request({"cmd": "pid_click", **target, "pid": workspace.pid, **workspace.target(),
                                   "within": workspace.within()})


def typing_refusal(state: Dict[str, Any]) -> str:
    """Why nothing may be typed now ('' when it may): secure keyboard entry
    on, the screen locked, or either unknown."""
    if not state.get("ok"):
        return "whether the keyboard is in secure entry cannot be told, so nothing was typed"
    if state.get("typing_is_safe") is True:
        return ""
    return f"{state.get('why_not') or 'the keyboard is not safe to type into'}, so nothing was typed"


__all__ = ["USER", "Workspace", "give_back_front", "gated_click", "input_state",
           "keep_user_front", "say", "typing_refusal", "workspace_for"]
