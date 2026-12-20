"""
sight_on_ghost - working an app by sight on JARVIS's own display, without the user's focus or cursor.

Work by sight (``core.look_and_act``: a vision
model looks at the screen and chooses click / type / key / scroll) is the
fallback for an app the hands cannot read (backend.core.app_hands,
NO_CONTROLS). On the user's screen it works as it always has. When the app's
window is on JARVIS's display (``ghost_mode.workspace_for``) it works through
:class:`GhostScreen` instead -- the same loop, the Ghost Workspace's rules:

* nothing is activated: the app stays behind the user's;
* it looks at JARVIS's display, never the user's: pictures from the one
  shared stream (``ghost_sight``), each taken on evidence -- after an action,
  the first frame captured after it (an unchanged display within the step's
  budget is the answer "nothing changed"), never a fixed pause;
* a position the model gives maps to a global point through the capture's
  own size (``GhostGeometry.from_capture``); a point off the ghost display is
  refused, never clamped;
* a click is posted to the app's window, the user's cursor never touched
  (``ghost_mode.gated_click``); a point where another app's window is in
  front is refused -- the picture showed that app there;
* keys and typing go to the app's own process (``CGEventPostToPid``), never
  while secure keyboard entry is on or the screen is locked, and never into a
  control Accessibility shows is a password field;
* scrolling is refused: it moves the user's cursor;
* after every action the user's front app is checked and given back if the
  app took it (``ghost_mode.keep_user_front``).

Every refusal is said back to the loop (``Acted.why``), so the model sees on
its next look what was not done and why.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Acted:
    ok: bool
    why: str = ""


class KeysToTheApp:
    """Typing and keys to the app's own process (``app``, ``pid``,
    ``actuator``), on whichever screen it is: never while secure keyboard
    entry is on or the screen is locked, never into a password field, never
    when which process the app is cannot be told."""

    app: str
    pid: Optional[int]
    actuator: Any

    async def type(self, text: str) -> Acted:
        refused = await self._keystrokes_refused("typed")
        if refused:
            return Acted(False, refused)
        return await self._after(await self.actuator.request(
            {"cmd": "type_unicode", "text": text, "pid": self.pid}))

    async def key(self, combo: str) -> Acted:
        from backend.core.app_hands import key_combo

        name, modifiers = key_combo(combo)
        if not name:
            return Acted(False, "no key was given")
        refused = await self._keystrokes_refused("pressed")
        if refused:
            return Acted(False, refused)
        return await self._after(await self.actuator.request(
            {"cmd": "key", "name": name, "modifiers": modifiers, "pid": self.pid}))

    async def _keystrokes_refused(self, what: str) -> str:
        from backend.core import ghost_mode

        refused = ghost_mode.typing_refusal(await ghost_mode.input_state(self.actuator))
        if refused:
            return refused.replace("nothing was typed", f"nothing was {what}")
        if not self.pid:
            return f"which process {self.app} is cannot be told, so nothing was {what}"
        view = await self.actuator.request({"cmd": "ax_view", "app": self.app})
        focused = [e for e in (view.get("elements") or []) if e.get("focused")] if view.get("ok") else []
        if any(e.get("secure") for e in focused):
            return f"the control with the cursor is a password field, so nothing was {what}"
        return ""

    async def _after(self, done: Dict[str, Any]) -> Acted:
        raise NotImplementedError


class GhostScreen(KeysToTheApp):
    """The screen worked by sight when the app is on JARVIS's display."""

    def __init__(self, app: str, workspace: Any, eyes: Any, actuator: Any) -> None:
        self.app, self.workspace, self.eyes, self.actuator = app, workspace, eyes, actuator
        self.user_front: Optional[int] = None
        self._sight: Any = None
        self._acted_at: Optional[float] = None

    @property
    def ghost(self) -> bool:
        return True

    @property
    def pid(self) -> Optional[int]:         # type: ignore[override]
        return self.workspace.pid

    async def prepare(self, step_delay: float = 0.0) -> None:
        """Nothing is activated (and nothing waited out); the user's front app
        is noted, to give back."""
        from backend.core import ghost_mode

        state = await ghost_mode.input_state(self.actuator)
        self.user_front = state.get("front_pid") if state.get("ok") else None

    async def look(self, budget_s: float) -> Optional[str]:
        """A picture of JARVIS's display (base64 JPEG), after the last action
        when there was one; None when it cannot be seen."""
        from backend.core.ghost_sight import SightUnavailable

        try:
            self._sight = await self.eyes.look(after=self._acted_at, budget_s=budget_s if self._acted_at else None)
        except SightUnavailable as exc:
            logger.warning("[SightOnGhost] %s", exc)
            return None
        return self._sight.jpeg_b64

    def to_point(self, detail: Dict[str, Any], grid: Any) -> Dict[str, Any]:
        """The model's position as a global point on JARVIS's display -- or
        the detail marked ``outside`` (why) when it is not on it."""
        from backend.core.ghost_geometry import OutsideGhost
        from backend.vision.local_vision_client import to_pixels

        sight = self._sight
        if sight is None:
            return {**detail, "outside": "there is no picture to read a position in"}
        try:
            px, py = to_pixels(float(detail["x"]), float(detail["y"]), grid=int(grid) if grid else None,
                               sent=sight.sent, target=sight.captured)
            gx, gy = self.eyes.geometry.from_capture(px, py, *sight.captured)
        except (OutsideGhost, KeyError, TypeError, ValueError) as exc:
            return {**detail, "outside": str(exc)}
        return {**detail, "x": round(gx), "y": round(gy)}

    async def click(self, detail: Dict[str, Any]) -> Acted:
        from backend.core import ghost_mode

        if detail.get("outside"):
            return Acted(False, f"not clicked: {detail['outside']}")
        if "x" not in detail or "y" not in detail:
            return Acted(False, "on JARVIS's display a click needs a position on the picture")
        done = await ghost_mode.gated_click(self.actuator, self.workspace,
                                            {"point": [int(detail["x"]), int(detail["y"])]})
        return await self._after(done)

    async def scroll(self, direction: str, amount: int) -> Acted:
        return Acted(False, "scrolling on JARVIS's display would move your cursor, so it was not done")

    async def settle(self, budget_s: float) -> None:
        """Nothing to wait out: the next look waits for the first frame after
        the action (bounded by the step's budget)."""

    async def _after(self, done: Dict[str, Any]) -> Acted:
        """The action's outcome; the user's front app kept; the moment noted
        (the next look waits for a frame after it)."""
        from backend.core import ghost_mode

        self._acted_at = time.time()
        self.user_front, gave_back = await ghost_mode.keep_user_front(self.actuator, self.workspace, self.user_front)
        if not done.get("ok"):
            return Acted(False, str(done.get("error") or "it was not done"))
        return Acted(True, "the app took the front; your app was given back" if gave_back else "")


__all__ = ["Acted", "GhostScreen", "KeysToTheApp"]
