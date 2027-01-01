"""sight_hidden -- reads which places on the screen are held back, and tells the sight daemon.

The daemon asks when what it knows is too old to speak for a new picture (``SightEvents``'s
*ask_hidden* is :meth:`HiddenReader.due`). Each reading is answered in two steps:

* at once, from the window server's list and what is known already: a protected app's windows, the
  windows with a password field, and every window not known to have none;
* the windows not known are then looked into by the hands' worker (``window_privacy``), and what is
  hidden is read and sent again. An app that is slow to answer delays nothing: it stays hidden.

A window that holds a password field is hidden whole: its field's place is not read. An answer is
kept for ``check_ttl_ms``, and for that window as it is; from ``recheck_ms`` on it is asked for again,
so that a new one is there before the old one ends. One that could not be told waits as long to be
asked again. What cannot be read is not sent, and the daemon holds everything back.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

from backend.core import policy_file, protected_apps
from backend.core.egress_verdict import State, Verdict, from_wire
from backend.ghost_hands.ax_mask import MaskSet, WindowShown
from backend.ghost_hands.ax_watch import Check, SecureChecks
from backend.vision import sight_events, system_layers
from backend.vision.sending_rule import App
from backend.vision.window_facts import Glance, Placed, looked_into

logger = logging.getLogger(__name__)

SECTION, PART = "vision_loop", "hidden"


@dataclass(frozen=True)
class Times:
    """The policy's ``vision_loop.hidden``, in seconds."""
    check_ttl_s: float
    recheck_s: float


def times() -> Times:
    """RuntimeError when the policy does not say, or an answer would end before it is asked for again."""
    declared = (policy_file.section(SECTION) or {}).get(PART)
    given = [declared.get(k) if isinstance(declared, Mapping) else None for k in ("check_ttl_ms", "recheck_ms")]
    usable = all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in given)
    if not usable or not 0 < given[1] < given[0]:
        raise RuntimeError(f"{SECTION}.{PART} needs 0 < recheck_ms < check_ttl_ms: what is hidden is not read")
    return Times(given[0] / 1000, given[1] / 1000)


def has_password(fields: Verdict) -> Optional[bool]:
    """None: it cannot be told."""
    return {State.CONFIRMED_CLEAN: False, State.CONFIRMED_SENSITIVE: True}.get(fields.state)


class Checked:
    """What is known of the password fields of the windows on the screen. Used on one thread."""

    def __init__(self, kept: Times, clock: Callable[[], float] = time.monotonic) -> None:
        self._recheck_s, self._clock = kept.recheck_s, clock
        self._checks = SecureChecks(kept.check_ttl_s, clock)
        self._shown: Dict[int, Placed] = {}
        self._front: Optional[int] = None
        self._answered: Dict[int, float] = {}          # when its last check ended, told or not

    def shown(self, windows: Sequence[Placed]) -> None:
        """The windows as they are now, front to back: what is known of one that changed is let go."""
        now = {w.window_id: w for w in windows}
        for number in self._shown.keys() - now.keys():
            self._checks.gone(number)
            self._answered.pop(number, None)
        for number in self._shown.keys() & now.keys():
            if self._shown[number] != now[number]:
                self._checks.window_changed(number)
                self._answered.pop(number, None)
        front = next((w.window_id for w in windows if w.layer == 0), None)
        if front != self._front:
            self._checks.focus_changed()
            self._answered.clear()
        self._shown, self._front = now, front

    def holds(self, number: int) -> Optional[bool]:
        return self._checks.holds_password(number)

    def begin(self, number: int) -> Optional[Check]:
        """A new check of a window; None: one is running, or the last one's answer is new enough."""
        answered = self._answered.get(number)
        if answered is not None and self._clock() - answered < self._recheck_s:
            return None
        return self._checks.begin(number)

    def finish(self, check: Check, found: Optional[bool]) -> None:
        """What *check* found. Of a window that changed meanwhile it says nothing: it is asked again."""
        if self._checks.finish(check, found) is not None or found is None:
            self._answered[check.window] = self._clock()


def of_window(window: Placed, app: App, layers: Sequence[system_layers.Layer], checked: Checked
              ) -> Tuple[WindowShown, bool]:
    """How *window* is held back, and whether that is for what it shows to say."""
    if not (app.bundle_id or "").strip():
        return WindowShown(window.window_id, window.frame, None, None), False
    if protected_apps.is_protected_app(app.bundle_id):
        return WindowShown(window.window_id, window.frame, True, None), False
    by_level = system_layers.judge(window.layer, app.apple_signed, layers)
    if by_level is not None:                           # not an app's own window: it has no fields to read
        known = by_level.state is not State.UNKNOWN
        return WindowShown(window.window_id, window.frame, False, () if known else None), False
    held = checked.holds(window.window_id)
    return WindowShown(window.window_id, window.frame, False, () if held is False else None), True


class HiddenReader:
    """On from :meth:`start` to :meth:`stop`. *hide* sends the daemon one reading; *origin* says where the
    stream's pictures begin on the desktop; *mac* and *worker* as in ``window_facts.verdicts``."""

    def __init__(self, hide: Callable[[Mapping[str, Any]], bool], origin: Callable[[], Tuple[float, float]],
                 *, mac: Any, worker: Any) -> None:
        self._hide, self._origin, self._mac, self._worker = hide, origin, mac, worker
        self._masks, self._checked = MaskSet(), Checked(times())
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._wanted: Optional[asyncio.Event] = None
        self._running: Set["asyncio.Task[None]"] = set()

    def start(self) -> None:
        """On the loop that reads. The first reading is made at once."""
        self._loop, self._wanted = asyncio.get_running_loop(), asyncio.Event()
        self._wanted.set()
        self._run(self._keep(self._wanted))

    def due(self) -> None:
        """What is hidden must be read again. From any thread; asked many times, it is read once."""
        loop, wanted = self._loop, self._wanted
        if loop is not None and wanted is not None:
            loop.call_soon_threadsafe(wanted.set)

    async def stop(self) -> None:
        self._loop = self._wanted = None
        running, self._running = self._running, set()
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)

    def _run(self, work: Any) -> None:
        task = asyncio.ensure_future(work)
        self._running.add(task)
        task.add_done_callback(self._running.discard)

    async def _keep(self, wanted: asyncio.Event) -> None:
        while True:
            await wanted.wait()
            wanted.clear()
            try:
                await self._read()
            except Exception as exc:  # noqa: BLE001 -- not read, not sent: the daemon holds everything back
                logger.warning("[SightHidden] what is hidden cannot be read: %s", type(exc).__name__)

    async def _read(self) -> None:
        read_ns = time.monotonic_ns()
        seen, apps, layers = await asyncio.to_thread(self._look)
        self._checked.shown(seen.windows)
        judged = [(w, *of_window(w, apps[w.pid], layers, self._checked)) for w in seen.windows]
        self._masks.now([shown for _window, shown, _open in judged], seen.secure_input.enabled)
        self._hide(sight_events.hidden(self._masks.wire(), read_ns, self._origin()))
        begun = [(w, self._checked.begin(w.window_id)) for w, _shown, by_content in judged if by_content]
        checks = {w: check for w, check in begun if check is not None}
        if checks:
            self._run(self._check(checks, apps))

    def _look(self) -> Tuple[Glance, Dict[int, App], Sequence[system_layers.Layer]]:
        """Blocking."""
        seen = self._mac.glance()
        return seen, self._mac.apps(frozenset(w.pid for w in seen.windows)), system_layers.declared()

    async def _check(self, checks: Mapping[Placed, Check], apps: Mapping[int, App]) -> None:
        said: Mapping[int, Mapping[str, Any]] = {}
        try:
            said = await looked_into(list(checks), apps, self._worker)
        except Exception as exc:  # noqa: BLE001 -- no answer: they stay hidden
            logger.warning("[SightHidden] windows cannot be looked into: %s", type(exc).__name__)
        found: List[Optional[bool]] = []
        for window, check in checks.items():
            fields = said.get(window.window_id, {}).get("fields")
            found.append(has_password(from_wire(fields, unread="fields_unread")))
            self._checked.finish(check, found[-1])
        if any(one is not None for one in found):
            self.due()


__all__ = ["Checked", "HiddenReader", "Times", "has_password", "of_window", "times"]
