"""global_hotkey - the operator's global hotkeys: "stop looking" and "look again" (2026-12-14).

A combo from the policy (``sight.stop_looking.hotkey`` / ``resume_hotkey``: modifiers and one key
joined by '+') is parsed here (:func:`parse`) and registered by this OS's helper process -- on
macOS ``macos_helper/sight_hotkeyd.py``, because a Carbon hot key reaches only a main thread
running a Cocoa event loop (measured; that file says so). :class:`HotkeyService` starts the helper,
sends it the bindings, and on each press runs the action at once (``stop_looking.stop_looking`` /
``look_again``). A combo another app holds, a combo that does not parse, a helper that cannot run
or that ends: each is said loudly -- K6 (``recurring_failure``), the HUD (``sight_hotkey_unavailable``)
and the log -- and a helper that ends is started again after K6's backoff. An OS with no helper
yet (Windows, Linux) is said once at boot: the stop still runs when asked another way.
Python 3.9+.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, FrozenSet, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

SITE = "sight.stop_looking_hotkey"

#: Every spelling of a modifier -> its one name.
MODIFIERS: Dict[str, str] = {"ctrl": "control", "control": "control", "option": "option", "opt": "option",
                             "alt": "option", "cmd": "command", "command": "command", "shift": "shift"}
#: A global hotkey needs one of these: a bare key or shift+key would take the operator's typing.
_HOLDING = frozenset({"control", "option", "command"})

#: macOS: Carbon's modifier masks, and the virtual key codes (kVK_*) of the keys a combo may name.
_MAC_MASK = {"command": 1 << 8, "shift": 1 << 9, "option": 1 << 11, "control": 1 << 12}
_MAC_KEYS: Dict[str, int] = {
    **dict(zip("asdfhgzxcv", (0, 1, 2, 3, 4, 5, 6, 7, 8, 9))), "b": 11, "q": 12, "w": 13, "e": 14, "r": 15,
    "y": 16, "t": 17, "o": 31, "u": 32, "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29,
    "return": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53,
    "minus": 27, "equal": 24, "leftbracket": 33, "rightbracket": 30, "backslash": 42, "semicolon": 41,
    "quote": 39, "comma": 43, "period": 47, "slash": 44, "grave": 50,
    "left": 123, "right": 124, "down": 125, "up": 126,
    **{f"f{n}": code for n, code in zip(range(1, 21), (122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103,
                                                       111, 105, 107, 113, 106, 64, 79, 80, 90))},
}


class HotkeyUnavailable(RuntimeError):
    """A hotkey cannot be had here (why is said)."""


class HotkeyTaken(HotkeyUnavailable):
    """Another app holds the combo."""


@dataclass(frozen=True)
class Combo:
    key: str
    modifiers: FrozenSet[str]

    def __str__(self) -> str:
        return "+".join(sorted(self.modifiers) + [self.key])


def parse(text: str) -> Combo:
    """*text* (``ctrl+option+cmd+escape``) as a :class:`Combo`. Raises ValueError saying why."""
    parts = [p.strip().lower() for p in str(text).split("+")]
    if len(parts) < 2 or not all(parts):
        raise ValueError(f"{text!r} is not modifiers and one key joined by '+'")
    *mods, key = parts
    unknown = [m for m in mods if m not in MODIFIERS]
    if unknown:
        raise ValueError(f"{text!r}: {unknown[0]!r} is not a modifier ({', '.join(sorted(MODIFIERS))})")
    named = [MODIFIERS[m] for m in mods]
    if len(set(named)) != len(named):
        raise ValueError(f"{text!r} names a modifier twice")
    if not _HOLDING & set(named):
        raise ValueError(f"{text!r} needs ctrl, option or cmd: without one it would take the operator's typing")
    if key not in _MAC_KEYS:
        raise ValueError(f"{text!r}: {key!r} is not a key a hotkey may name")
    return Combo(key, frozenset(named))


def mac_binding(combo: Combo) -> List[int]:
    """[virtual key code, Carbon modifier mask] -- what ``sight_hotkeyd`` registers."""
    return [_MAC_KEYS[combo.key], sum(_MAC_MASK[m] for m in combo.modifiers)]


#: This OS's helper (a script beside ``backend/``) and how a combo is put to it.
_HELPERS: Dict[str, Tuple[str, Callable[[Combo], Any]]] = {
    "darwin": (os.path.join("macos_helper", "sight_hotkeyd.py"), mac_binding),
}


def helper_for(platform: str = sys.platform) -> Optional[Tuple[str, Callable[[Combo], Any]]]:
    """(the helper script's path, the binding encoder) of *platform*, or None: none yet."""
    found = _HELPERS.get(platform)
    if found is None:
        return None
    backend = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(backend, found[0]), found[1]


def _said(exc: BaseException) -> float:
    """*exc* said loudly (K6, the HUD, the log); K6's wait before trying again (0 without K6)."""
    logger.error("[GlobalHotkey] %s", exc)
    try:
        from backend.hud import ipc_server
        ipc_server.publish("sight_hotkey_unavailable", {"error": str(exc), "site": SITE})
    except Exception:  # noqa: BLE001 -- the log has said it
        pass
    try:
        from backend.core import recurring_failure
        return max(0.0, float(recurring_failure.note(exc, site=SITE)))
    except Exception:  # noqa: BLE001 -- no K6 here: the log has said it
        return 0.0


Action = Callable[[], Awaitable[Any]]


def bindings(combos: Mapping[str, Optional[str]], encode: Callable[[Combo], Any]) -> Dict[str, Any]:
    """Each named combo that parses, encoded for the helper; one that does not is said and skipped."""
    out: Dict[str, Any] = {}
    for name, text in combos.items():
        if text is None:
            continue
        try:
            out[name] = encode(parse(text))
        except ValueError as exc:
            _said(HotkeyUnavailable(f"the {name} hotkey is not registered: {exc}"))
    return out


class HotkeyService:
    """This OS's hotkey helper, kept running; each press runs its action (module docstring).
    *start* (``script -> worker``), *end*, *sleep* and *said* are the seams a test replaces."""

    def __init__(self, actions: Mapping[str, Action], combos: Mapping[str, Optional[str]], *,
                 start: Optional[Callable[[str], Awaitable[Any]]] = None, end: Optional[Callable[[Any], Awaitable[None]]] = None,
                 sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep, said: Callable[[BaseException], float] = _said,
                 platform: str = sys.platform) -> None:
        self._actions, self._combos, self._platform = dict(actions), dict(combos), platform
        self._start, self._end, self._sleep, self._said = start or _start_worker, end or _end_worker, sleep, said
        self._task: Optional["asyncio.Task[None]"] = None
        self._running: set = set()
        self.bound: Dict[str, bool] = {}
        self.ready = asyncio.Event()
        self.presses = 0
        self.restarts = 0

    def start(self) -> bool:
        """Start keeping the helper (False, said once, when this OS has none or nothing parses)."""
        helper = helper_for(self._platform)
        if helper is None:
            self._said(HotkeyUnavailable(f"no global hotkey on {self._platform} yet: 'stop looking' runs only "
                                         "when asked another way"))
            return False
        found = bindings(self._combos, helper[1])
        if not found:
            return False
        self._task = asyncio.ensure_future(self._keep(helper[0], found))
        return True

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _keep(self, script: str, found: Dict[str, Any]) -> None:
        while True:
            try:
                await self._session(script, found)
                problem: BaseException = HotkeyUnavailable("the hotkey helper ended")
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- said, and the helper is started again
                problem = exc if isinstance(exc, HotkeyUnavailable) else HotkeyUnavailable(f"the hotkey helper failed: {exc}")
            self.ready.clear()
            self.bound.clear()
            self.restarts += 1
            await self._sleep(self._said(problem))

    async def _session(self, script: str, found: Dict[str, Any]) -> None:
        worker = await self._start(script)
        try:
            worker.writer.write((json.dumps({"bind": found}) + "\n").encode("utf-8"))
            await worker.writer.drain()
            while True:
                raw = await worker.reader.readline()
                if not raw:
                    return                               # the helper exited
                self._on(raw)
        finally:
            await self._end(worker)

    def _on(self, raw: bytes) -> None:
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
            return
        kind, name = data.get("event"), str(data.get("name") or "")
        if kind == "pressed":
            self._press(name)
        elif kind == "bound":
            self.bound[name] = True
            logger.info("[GlobalHotkey] %s is %s", name, self._combos.get(name))
        elif kind == "taken":
            self.bound[name] = False
            self._said(HotkeyTaken(f"the {name} hotkey {self._combos.get(name)} is held by another app "
                                   f"(status {data.get('status')}): choose another in the policy"))
        elif kind == "ready":
            self.ready.set()
        elif kind == "unavailable":
            raise HotkeyUnavailable(f"the hotkey helper cannot run: {data.get('error')}")

    def _press(self, name: str) -> None:
        action = self._actions.get(name)
        if action is None:
            return
        self.presses += 1
        task = asyncio.ensure_future(action())
        self._running.add(task)
        task.add_done_callback(self._ran)

    def _ran(self, task: "asyncio.Future[Any]") -> None:
        self._running.discard(task)
        if not task.cancelled() and task.exception() is not None:
            logger.error("[GlobalHotkey] the action failed: %s", task.exception())

    def status(self) -> Dict[str, Any]:
        return {"bound": dict(self.bound), "ready": self.ready.is_set(), "presses": self.presses,
                "restarts": self.restarts, "running": self._task is not None and not self._task.done()}


async def _start_worker(script: str) -> Any:
    from backend.ghost_hands.worker_process import start_worker
    return await start_worker(script, "sight-hotkeyd.log")


async def _end_worker(worker: Any) -> None:
    from backend.ghost_hands.worker_process import end_worker
    await end_worker(worker.proc, worker.writer)


_SERVICE: Optional[HotkeyService] = None


def _actions() -> Dict[str, Action]:
    from backend.core import stop_looking
    return {"stop_looking": lambda: stop_looking.stop_looking(source="hotkey"),
            "look_again": lambda: stop_looking.look_again(source="hotkey")}


async def supervisor_boot() -> Optional[HotkeyService]:
    """The kernel's boot: the policy's hotkeys, kept. None (said) when there are none to keep."""
    global _SERVICE
    from backend.core import stop_looking
    try:
        found = stop_looking.settings()
    except ValueError as exc:
        _said(HotkeyUnavailable(f"no stop-looking hotkey: {exc}"))
        return None
    service = HotkeyService(_actions(), {"stop_looking": found.hotkey, "look_again": found.resume_hotkey})
    _SERVICE = service if service.start() else None
    return _SERVICE


async def supervisor_shutdown() -> None:
    global _SERVICE
    service, _SERVICE = _SERVICE, None
    if service is not None:
        await service.stop()


__all__ = ["Combo", "HotkeyService", "HotkeyTaken", "HotkeyUnavailable", "MODIFIERS", "SITE", "bindings",
           "helper_for", "mac_binding", "parse", "supervisor_boot", "supervisor_shutdown"]
