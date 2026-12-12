"""
yabai_service - where the desktop's window manager stands, said once, and what JARVIS may do about it.

2026-11-25 13:17: yabai's LaunchAgent was installed (RunAtLoad), but launchd had
not loaded it since the reboot two days before. Five parts of JARVIS each found
out for themselves and said so in their own words -- "Yabai not available and
could not be started", "No fallback available (yabai not installed)" (it was
installed), "Cannot start monitoring - Yabai not available" (an ERROR) -- one
waited 18 s for yabai to see a display it could not see, which held the ghost
display's start past its 30 s budget, and desktop truth's self-heal ran
``yabai --restart-service``: a kickstart, which cannot start a service launchd
has not loaded ("Could not find service ... in domain for user gui: 501").

Here, once:

* :class:`YabaiStatus` -- desktop truth's look at the socket
  (``desktop_truth.yabai_health``: microseconds, starts nothing) and, only
  while the socket does not answer, launchd's answer whether the service is
  loaded. Four states, each in one sentence a person can act on.
* :func:`watch` -- ONE follower for the process: the socket's file is watched
  through the kernel (``file_watch``, kqueue: yabai makes its socket when it
  starts and removes it when it stops), so nothing polls. Each change of state
  is said ONCE and told to every subscriber (:func:`subscribe`): a part that
  needs yabai starts when yabai does, instead of deciding once at boot.
* :func:`revive` -- the one place JARVIS starts or restarts yabai, and only when
  the policy says it may (``desktop.yabai_auto_start``, default false: whether a
  window manager runs on this Mac is the user's choice): ``--start-service`` for
  a service launchd has not loaded, ``--restart-service`` for a loaded one that
  stopped answering, at most once per ``JARVIS_YABAI_RECOVER_BACKOFF_S``.

Every public function NEVER raises.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: The four states.
RUNNING = "running"
NOT_INSTALLED = "not_installed"
NOT_LOADED = "installed_not_loaded"            # the LaunchAgent is not in launchd: nothing will start it
NOT_ANSWERING = "loaded_not_answering"         # loaded (or unknown), its socket takes no connection

_POLICY_SECTION = "desktop"


# -- policy ------------------------------------------------------------------------------------------

def policy() -> Dict[str, Any]:
    """``desktop`` from the policy file. A missing or unreadable section is
    the safe reading -- yabai is never started -- and the label/bound then
    come from what yabai itself uses, said as unknown. NEVER raises."""
    try:
        from backend.core import policy_file
        found = policy_file.section(_POLICY_SECTION)
    except Exception:  # noqa: BLE001 -- no policy: start nothing
        found = {}
    bound = found.get("yabai_service_command_s")
    return {
        "auto_start": found.get("yabai_auto_start") is True,
        "label": str(found.get("yabai_service_label") or ""),
        "command_s": float(bound) if isinstance(bound, (int, float)) and not isinstance(bound, bool)
        and bound > 0 else 0.0,
    }


def auto_start() -> bool:
    """May JARVIS start or restart yabai's service (``desktop.yabai_auto_start``)?"""
    return policy()["auto_start"]


# -- the state ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class YabaiStatus:
    """Where yabai stands: desktop truth's socket health, and -- only when the
    socket does not answer -- whether launchd has the service loaded
    (None: not asked, or launchd did not say)."""

    health: Any
    loaded: Optional[bool] = None

    @property
    def state(self) -> str:
        from backend.core.desktop_truth import NOT_INSTALLED as _ABSENT, RUNNING_HEALTHY

        if self.health.state == RUNNING_HEALTHY:
            return RUNNING
        if self.health.state == _ABSENT:
            return NOT_INSTALLED
        return NOT_LOADED if self.loaded is False else NOT_ANSWERING

    @property
    def available(self) -> bool:
        return self.state == RUNNING

    @property
    def installed(self) -> bool:
        return self.state != NOT_INSTALLED

    def said(self) -> str:
        """The state in one sentence a log or a person can act on."""
        state = self.state
        if state == RUNNING:
            return "yabai is running"
        without = ("windows are still opened and brought forward without it; only moving a window "
                   "between Spaces needs it")
        if state == NOT_INSTALLED:
            return "yabai is not installed; windows are opened and brought forward without it"
        where = self.health.executable or "yabai"
        if state == NOT_LOADED:
            return (f"yabai is installed ({where}) but launchd has not loaded its service, so nothing "
                    f"will start it; {without}. Start it once with: yabai --start-service")
        return (f"yabai is installed ({where}) but its service is not answering ({self.health.detail}); "
                f"{without}. Restart it with: yabai --restart-service")


async def service_loaded() -> Optional[bool]:
    """Does launchd have yabai's service loaded? ``launchctl print`` of its
    label in this user's GUI domain, bounded and off the loop. None when the
    policy names no label or launchd does not say. NEVER raises."""
    found = policy()
    if not found["label"] or found["command_s"] <= 0:
        return None
    try:
        from backend.core.bounded_subprocess import run_bounded_async
        done = await run_bounded_async(["launchctl", "print", f"gui/{os.getuid()}/{found['label']}"],
                                       timeout=found["command_s"], text=True, key="yabai:launchctl",
                                       breaker=False)
    except Exception:  # noqa: BLE001
        return None
    if done is None:
        return None
    if done.returncode == 0:
        return True
    said = f"{done.stdout or ''}{done.stderr or ''}"
    return False if "could not find service" in said.lower() else None


async def status(*, fresh: bool = False) -> YabaiStatus:
    """Where yabai stands NOW. launchd is asked only when the socket does not
    answer. NEVER raises."""
    from backend.core.desktop_truth import yabai_health

    health = await yabai_health(fresh=fresh)
    if health.state == _running_state():
        return YabaiStatus(health)
    if not health.executable:
        return YabaiStatus(health)
    return YabaiStatus(health, await service_loaded())


def _running_state() -> str:
    from backend.core.desktop_truth import RUNNING_HEALTHY
    return RUNNING_HEALTHY


# -- the one revive ----------------------------------------------------------------------------------

_LAST_REVIVE = [float("-inf")]


def _backoff_s() -> float:
    from backend.core.desktop_truth import _num
    return _num("JARVIS_YABAI_RECOVER_BACKOFF_S", 300.0, 1.0, 86400.0)


async def revive(reason: str, *, current: Optional[YabaiStatus] = None) -> bool:
    """Start or restart yabai's service -- only when the policy allows it, at
    most once per backoff, and by the command that fits its state:
    ``--start-service`` when launchd has not loaded it (a kickstart cannot
    start it), ``--restart-service`` otherwise. True when a command ran and
    succeeded (the caller confirms by yabai's answers, not by time). NEVER raises."""
    found = policy()
    if not found["auto_start"] or found["command_s"] <= 0:
        return False                                   # not allowed, or no bound to run a command under
    try:
        now = current or await status(fresh=True)
        if now.state in (RUNNING, NOT_INSTALLED) or not now.health.executable:
            return False
        moment = time.monotonic()
        if moment - _LAST_REVIVE[0] < _backoff_s():
            return False
        _LAST_REVIVE[0] = moment
        verb = "--start-service" if now.state == NOT_LOADED else "--restart-service"
        logger.warning("[YabaiService] %s (%s): running yabai %s, as desktop.yabai_auto_start allows",
                       now.said(), reason, verb)
        from backend.core.bounded_subprocess import run_bounded_async
        done = await run_bounded_async([now.health.executable, verb], timeout=found["command_s"],
                                       text=True, key="yabai:service", breaker=False)
        if done is None or done.returncode != 0:
            logger.warning("[YabaiService] yabai %s failed: %s", verb,
                           "no answer" if done is None else (done.stderr or done.stdout or "")[:200].strip())
            return False
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("[YabaiService] revive failed: %r", exc)
        return False


# -- the one watch -----------------------------------------------------------------------------------

Subscriber = Callable[[YabaiStatus], Any]


class _Watch:
    """One follower of yabai's socket for the process (see the module)."""

    def __init__(self) -> None:
        #: (subscriber, the loop it subscribed on): each is told on its own loop.
        self.subscribers: List[Tuple[Subscriber, Any]] = []
        self.current: Optional[YabaiStatus] = None
        self.task: Optional["asyncio.Task[None]"] = None

    async def look(self) -> YabaiStatus:
        """Read the state; on a change, say it once and tell the subscribers;
        revive when the policy allows. NEVER raises."""
        now = await status(fresh=True)
        before = self.current.state if self.current is not None else None
        self.current = now
        if now.state != before:
            _say(now, first=before is None)
            for subscriber, home in list(self.subscribers):
                await _tell(subscriber, now, home)
            # Whether this state is one to revive from -- and whether JARVIS
            # may -- is the revive's to decide (its policy and its states).
            await revive("its state changed", current=now)
        return now

    async def follow(self) -> None:
        from backend.core import file_watch

        loop = asyncio.get_running_loop()
        await self.look()
        if not file_watch.available():
            return                                     # no kqueue: no macOS, so no yabai to follow
        from backend.core.desktop_truth import socket_path

        watch = await loop.run_in_executor(None, file_watch.FileWatch, (Path(socket_path()),))
        woken = asyncio.Event()
        loop.add_reader(watch.fileno(), woken.set)
        try:
            # A change between the first look and the watch being armed is in no event.
            await self.look()
            while True:
                await woken.wait()
                woken.clear()                          # before the events are taken: a later one wakes again
                await loop.run_in_executor(None, watch.drain)
                await self.look()
        finally:
            loop.remove_reader(watch.fileno())
            watch.close()


def _say(now: YabaiStatus, *, first: bool) -> None:
    """One change of state, said once (the watch says only changes). Not
    installed is a choice, said as information; the two states a person can
    fix are warnings; running is said when it is news -- not at a boot that
    found it running."""
    if now.state in (NOT_LOADED, NOT_ANSWERING):
        logger.warning("[YabaiService] %s", now.said())
    elif not (first and now.state == RUNNING):
        logger.info("[YabaiService] %s", now.said())


async def _tell(subscriber: Subscriber, now: YabaiStatus, home: Any = None) -> None:
    """Tell one subscriber, on the loop it subscribed on: a part living on
    another loop (a thread's own) has its tasks there. NEVER raises."""
    try:
        here = asyncio.get_running_loop()
        if home is not None and home is not here:
            if home.is_closed() or not home.is_running():
                return                                  # its loop is gone: nothing to tell
            home.call_soon_threadsafe(lambda: home.create_task(_tell(subscriber, now)))
            return
        result = subscriber(now)
        if asyncio.iscoroutine(result):
            await result
    except Exception:  # noqa: BLE001 -- one subscriber's fault is not the watch's
        logger.debug("[YabaiService] a subscriber failed", exc_info=True)


_WATCH = _Watch()


def watch() -> None:
    """Start the one watch on the running loop (again, if it ended). NEVER raises."""
    try:
        task = _WATCH.task
        if task is not None and not task.done():
            return
        loop = asyncio.get_running_loop()
        _WATCH.task = loop.create_task(_WATCH.follow(), name="yabai-service-watch")
        _WATCH.task.add_done_callback(_ended)
    except RuntimeError:
        pass                                           # no loop here: an async part starts it
    except Exception:  # noqa: BLE001
        logger.debug("[YabaiService] watch not started", exc_info=True)


def _ended(task: "asyncio.Task[None]") -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.debug("[YabaiService] watch ended: %r", task.exception())


async def subscribe(subscriber: Subscriber) -> YabaiStatus:
    """Be told each change of yabai's state from now on, and the state now
    (also told to *subscriber* first, so a part that needs yabai acts on the
    present the same way it acts on a change). Starts the watch. A bound
    method is the same subscriber however often it is named (compared by
    equality: ``obj.method`` is a new object each time). NEVER raises."""
    try:
        if all(known != subscriber for known, _home in _WATCH.subscribers):
            _WATCH.subscribers.append((subscriber, asyncio.get_running_loop()))
        watch()
        now = _WATCH.current or await status()
    except Exception:  # noqa: BLE001
        logger.debug("[YabaiService] subscribe failed", exc_info=True)
        now = await status()
    await _tell(subscriber, now)
    return now


def unsubscribe(subscriber: Subscriber) -> None:
    _WATCH.subscribers[:] = [(known, home) for known, home in _WATCH.subscribers if known != subscriber]


def current() -> Optional[YabaiStatus]:
    """The watch's last reading (None before its first), for a caller that may not wait."""
    return _WATCH.current


def reset_for_tests() -> None:
    global _WATCH
    if _WATCH.task is not None and not _WATCH.task.done():
        try:
            _WATCH.task.cancel()
        except RuntimeError:
            pass                                       # its loop is already closed
    _WATCH = _Watch()
    _LAST_REVIVE[0] = float("-inf")


__all__ = ["NOT_ANSWERING", "NOT_INSTALLED", "NOT_LOADED", "RUNNING", "YabaiStatus", "auto_start", "current",
           "policy", "reset_for_tests", "revive", "service_loaded", "status", "subscribe", "unsubscribe",
           "watch"]
