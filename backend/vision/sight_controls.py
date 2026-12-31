"""sight_controls -- which button or field changed, and which one a place belongs to: the kernel's side.

The desktop watcher's process reads it (``ghost_hands.ax_desk``); this turns that on with the policy's
numbers (``vision_loop.controls``) and the apps the capture policy names, less the protected ones.
The whole-desktop mode is not served: what it may listen to is not decided yet. A change of the policy
or of the user's forbidden apps is followed as it happens; while either cannot be read it is off.

Every word read is sealed as it arrives (``screen_text``): untrusted, and ``local_only``. A control's
words are never logged. A question always ends: with an answer, or None when nobody could say in time,
the watcher ended, or it was turned off. None is "not known", never "nothing there".
"""
from __future__ import annotations

import asyncio
import itertools
import logging
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from backend.core.screen_text import ScreenText

logger = logging.getLogger(__name__)

SECTION, PART = "vision_loop", "controls"
Place = Tuple[float, float, float, float]


@dataclass(frozen=True)
class Control:
    """*answer*: ``element``, or why there is none (``window``, ``withheld``, ``slow``, ``unobserved``, ``too_many``)."""
    pid: int
    answer: str
    role: str = ""
    box: Optional[Place] = None
    label: Optional[ScreenText] = None
    value: Optional[ScreenText] = None


def settings() -> Dict[str, Any]:
    """The policy's numbers; the reader names one that is missing. RuntimeError when there are none."""
    from backend.core import policy_file

    declared = (policy_file.section(SECTION) or {}).get(PART)
    if not isinstance(declared, dict):
        raise RuntimeError(f"{SECTION}.{PART} is not declared in the policy: controls are not read")
    return dict(declared)


def scope() -> List[str]:
    """The bundle ids that may be listened to. Raises ``ScopeUnsettled`` as capture does."""
    from backend.vision import capture_scope

    names = capture_scope.may_be_seen()
    if names is capture_scope.ANY_NAME:
        raise capture_scope.ScopeUnsettled("which apps may be listened to is not decided for the whole desktop")
    return sorted(name for name in names if capture_scope.permitted(name, names))


def parse(said: Mapping[str, Any]) -> Control:
    """One of the watcher's answers; ValueError when it is not one (its words are not repeated)."""
    try:
        if said["answer"] != "element":
            return Control(int(said["pid"]), str(said["answer"]))
        x, y, width, height = (float(v) for v in said["box"])
        return Control(int(said["pid"]), "element", str(said["role"]), (x, y, width, height),
                       ScreenText(said["label"]), ScreenText(said["value"]))
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"the watcher's word on a control cannot be read: {type(exc).__name__}") from None


class SightControls:
    """On from :meth:`start` to :meth:`stop`. *changed*: called with each control that said it changed."""

    def __init__(self, watch: Any, changed: Callable[[Control], None]) -> None:
        self._watch, self._changed = watch, changed
        self._numbers = itertools.count(1)
        self._asked: Dict[int, "asyncio.Future[Optional[Control]]"] = {}
        self._wait_s = 0.0
        self._on: Optional[Dict[str, Any]] = None
        self._unfollow: Callable[[], None] = lambda: None
        self._keeping: List["asyncio.Task[None]"] = []

    async def start(self) -> bool:
        """False: the watcher is not running (it is turned on when it does). Raises when the policy does not say how."""
        from backend.vision import capture_scope

        self._on = self._as_declared()
        await self._let_go()
        self._unfollow = self._watch.follow_reader(self._heard, self._restarted)
        due = asyncio.Event()
        self._keeping = [asyncio.ensure_future(capture_scope.follow_authorities(due.set)),
                         asyncio.ensure_future(self._keep(due))]
        return await self._watch.ask_reader(self._on)

    def _as_declared(self) -> Dict[str, Any]:
        """The request that turns it on, as the policy has it now."""
        numbers = settings()
        wait = numbers.pop("answer_timeout_ms", None)
        if isinstance(wait, bool) or not isinstance(wait, (int, float)) or not wait > 0:
            raise RuntimeError(f"{SECTION}.{PART}.answer_timeout_ms is missing or unusable")
        request = {"cmd": "ax", "settings": numbers, "scope": scope()}
        self._wait_s = wait / 1000
        return request

    async def _keep(self, due: asyncio.Event) -> None:
        """What the policy says stays what the reader does: an app no longer allowed is let go at once."""
        while True:
            await due.wait()
            due.clear()
            await self._follow_policy()

    async def _follow_policy(self) -> None:
        from backend.core import policy_file

        try:
            policy_file.refresh()
            wanted: Optional[Dict[str, Any]] = self._as_declared()
        except Exception as exc:  # noqa: BLE001 -- who may be listened to cannot be read: nobody is
            logger.warning("[SightControls] off until the policy can be read: %s", type(exc).__name__)
            wanted = None
        if wanted != self._on:
            self._on = wanted
            self._none_for_all()
            await self._watch.ask_reader(wanted or {"cmd": "ax_off"})

    async def _let_go(self) -> None:
        """Nothing follows the reader or the policy any more."""
        self._unfollow()
        keeping, self._keeping = self._keeping, []
        for task in keeping:
            task.cancel()
        await asyncio.gather(*keeping, return_exceptions=True)

    async def stop(self) -> None:
        await self._let_go()
        self._on, self._unfollow = None, lambda: None
        self._none_for_all()
        await self._watch.ask_reader({"cmd": "ax_off"})

    async def at(self, pid: int, place: Place) -> Optional[Control]:
        """The control *place* belongs to; None: not known."""
        if self._on is None:
            return None
        number, waiting = next(self._numbers), asyncio.get_running_loop().create_future()
        self._asked[number] = waiting
        try:
            if not await self._watch.ask_reader({"cmd": "ax_find", "pid": int(pid), "place": list(place), "number": number}):
                return None
            return await asyncio.wait_for(waiting, self._wait_s)
        except asyncio.TimeoutError:
            return None
        finally:
            self._asked.pop(number, None)

    async def _restarted(self) -> None:
        """A new watcher knows of nothing that was asked, and is off."""
        self._none_for_all()
        self._on = None
        await self._follow_policy()

    def _none_for_all(self) -> None:
        for waiting in self._asked.values():
            if not waiting.done():
                waiting.set_result(None)

    def _heard(self, said: Mapping[str, Any]) -> None:
        event = said.get("event")
        if event == "ax_refused":
            logger.error("[SightControls] not reading controls: %s", said.get("error"))
        if event not in ("ax_changed", "ax_found"):
            return
        try:
            control = parse(said)
        except ValueError as exc:
            logger.warning("[SightControls] %s", exc)
            control = None
        if event == "ax_changed":
            if control is not None:
                self._changed(control)
            return
        waiting = self._asked.get(said.get("number"))
        if waiting is not None and not waiting.done():
            waiting.set_result(control)


__all__ = ["Control", "SightControls", "parse", "scope", "settings"]
