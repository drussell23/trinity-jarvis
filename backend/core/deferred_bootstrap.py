"""
deferred_bootstrap - start a subsystem when the host can afford it, not when
the boot sequence happens to reach it.

WHY
---
The kernel builds everything it knows about during boot, in order. On a host
that is already short of memory that is the worst moment to add more: the
2026-11-09 sessions spent their first minutes in memory "emergency" with the
event loop stalled for up to 16 s, while the operator was trying to talk to
it. Some subsystems are worth having and are not worth THAT -- the three
awareness engines (contextual / situational / unified) had in fact never
started at all (a misnamed variable; the error was swallowed), and simply
fixing the name would have added three more engines to that boot.

WHAT
----
:class:`DeferredBootstrap` holds one subsystem's ``build`` coroutine and a
set of CONDITIONS. It polls them off the event loop and runs ``build`` only
once every condition has held for a settle period -- one clear reading while
the host oscillates is not "idle". Until then the start is deferred, and it
says why (once per reason, with counts in :meth:`status`): nothing is skipped
silently and nothing is started blind.

A condition is a callable returning ``None`` (it holds) or a short reason it
does not. The two the kernel uses read authorities that already exist:

* :func:`memory_abundant` -- the memory pressure gate's level
  (``memory_pressure_gate``: its own thresholds) must be OK, and the thrash
  detector (``memory_quantizer``, the one that parks the local model) must
  be healthy. A probe that cannot look is "unknown", which is not abundant.
* :func:`voice_idle` -- no real-time voice session: the Mac voice loop is
  not hearing an utterance, running a spoken command, speaking, or inside
  its follow-up window (``mac_audio_daemon.voice_session_active``).

Polling backs off (jittered, bounded) while the same reason keeps holding and
returns to the base interval when anything changes. A wait is also ended
early by a NUDGE: a wake source subscribes the bootstrapper to an event that
means "look again now" -- :func:`memory_release` is the thrash detector
reporting that pressure has lifted -- so it does not sit out a long interval
after the thing it was waiting for has happened.

Nothing here is ever permanent. A ``build`` that fails is retried with the
same backoff; after ``JARVIS_DEFERRED_BOOT_MAX_ATTEMPTS`` failures in a row
the bootstrapper goes into DEEP SLEEP instead of giving up: on a host whose
memory can be spoken for for hours, "it did not start five times this
afternoon" is not "it can never start". Asleep it holds nothing and reads
nothing; it wakes on a nudge, or after ``JARVIS_DEFERRED_BOOT_DEEP_SLEEP_S``
(an hour by default), and begins again with a fresh set of attempts.

Settings (seconds): ``JARVIS_DEFERRED_BOOT_POLL_S`` (base poll),
``JARVIS_DEFERRED_BOOT_POLL_MAX_S``, ``JARVIS_DEFERRED_BOOT_SETTLE_S`` (how
long every condition must hold), ``JARVIS_DEFERRED_BOOT_MAX_ATTEMPTS``,
``JARVIS_DEFERRED_BOOT_DEEP_SLEEP_S``.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import time
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence

logger = logging.getLogger(__name__)

#: ``None``: the condition holds. A string: why it does not.
Condition = Callable[[], Optional[str]]

STATE_IDLE = "idle"
STATE_WAITING = "waiting"
STATE_SETTLING = "settling"
STATE_STARTING = "starting"
STATE_STARTED = "started"
STATE_DEEP_SLEEP = "deep_sleep"
STATE_FAILED = "failed"
STATE_STOPPED = "stopped"

#: Subscribes a nudge (a no-argument callable, safe from any thread) to an
#: event that means "look again now". Returns a callable that unsubscribes,
#: or None while there is nothing to subscribe to yet (it is asked again).
WakeSource = Callable[[Callable[[], None]], Optional[Callable[[], None]]]


def _seconds(name: str, default: float, least: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        logger.warning("[DeferredBoot] invalid %s=%r; using %s", name, raw, default)
        return default
    return value if value >= least else default


def poll_base_s() -> float:
    return _seconds("JARVIS_DEFERRED_BOOT_POLL_S", 5.0, 0.01)


def poll_max_s() -> float:
    return max(poll_base_s(), _seconds("JARVIS_DEFERRED_BOOT_POLL_MAX_S", 60.0, 0.01))


def settle_s() -> float:
    return _seconds("JARVIS_DEFERRED_BOOT_SETTLE_S", 30.0, 0.0)


def max_attempts() -> int:
    return int(_seconds("JARVIS_DEFERRED_BOOT_MAX_ATTEMPTS", 5, 1))


def deep_sleep_s() -> float:
    """How long a bootstrapper whose build kept failing stays asleep before
    it looks again by itself (a nudge wakes it sooner)."""
    return max(poll_max_s(), _seconds("JARVIS_DEFERRED_BOOT_DEEP_SLEEP_S", 3600.0, 0.01))


# ---------------------------------------------------------------------------
# Conditions (each reads an existing authority; none decides a threshold)
# ---------------------------------------------------------------------------

def memory_abundant() -> Optional[str]:
    """Memory is abundant: the pressure gate reads OK and the thrash detector
    is healthy. Blocking probes -- called off the event loop. NEVER raises."""
    try:
        from backend.core.ouroboros.governance.memory_pressure_gate import PressureLevel, get_default_gate

        level = get_default_gate().pressure()
        if level is not PressureLevel.OK:
            return f"memory pressure {level.value}"
    except Exception as exc:  # noqa: BLE001 -- could not look is not "abundant"
        return f"memory pressure unknown ({type(exc).__name__})"
    try:
        from backend.core.local_model_residency import PRESSURE_STATES
        from backend.core.memory_quantizer import get_memory_quantizer_instance

        quantizer = get_memory_quantizer_instance()
        if quantizer is not None and quantizer.thrash_state in PRESSURE_STATES:
            return f"memory {quantizer.thrash_state} (page-ins {quantizer.pagein_rate_ema:.0f}/s)"
    except Exception as exc:  # noqa: BLE001
        return f"thrash state unknown ({type(exc).__name__})"
    return None


def voice_idle() -> Optional[str]:
    """No real-time voice session is under way. NEVER raises."""
    try:
        from backend.audio.mac_audio_daemon import voice_session_active

        why = voice_session_active()
        return f"voice session active ({why})" if why else None
    except Exception as exc:  # noqa: BLE001 -- unknown is not idle
        return f"voice session unknown ({type(exc).__name__})"


# ---------------------------------------------------------------------------
# Wake sources (each subscribes to an existing authority's own notification)
# ---------------------------------------------------------------------------

def memory_release(nudge: Callable[[], None]) -> Optional[Callable[[], None]]:
    """Nudge when the thrash detector reports memory healthy again -- the
    same notification that lets the local model load again
    (``local_model_residency``). None while no detector exists yet. NEVER raises."""
    try:
        from backend.core.local_model_residency import PRESSURE_STATES
        from backend.core.memory_quantizer import get_memory_quantizer_instance

        quantizer = get_memory_quantizer_instance()
        if quantizer is None:
            return None

        def on_thrash(state: str) -> None:
            if state not in PRESSURE_STATES:
                nudge()

        quantizer.register_thrash_callback(on_thrash)
        return lambda: quantizer.unregister_thrash_callback(on_thrash)
    except Exception:  # noqa: BLE001 -- no notification: the intervals still come round
        logger.debug("[DeferredBoot] memory release wake unavailable", exc_info=True)
        return None


# ---------------------------------------------------------------------------
# The bootstrapper
# ---------------------------------------------------------------------------

class DeferredBootstrap:
    """Runs ``build`` once every condition has held for the settle period."""

    def __init__(self, name: str, build: Callable[[], Awaitable[Any]], *,
                 conditions: Sequence[Condition], wake_sources: Sequence[WakeSource] = (),
                 clock: Callable[[], float] = time.monotonic, offload: bool = True) -> None:
        self.name = name
        self._build = build
        self._conditions = list(conditions)
        self._wake_sources = list(wake_sources)
        self._unsubscribe: Dict[int, Callable[[], None]] = {}
        self._wake: Optional[asyncio.Event] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._clock = clock
        self._offload = offload
        self.nudges = 0
        self.deep_sleeps = 0
        self._task: Optional["asyncio.Task[Any]"] = None
        self.state = STATE_IDLE
        self.reason = ""
        self.deferrals: Dict[str, int] = {}
        self.attempts = 0
        self.polls = 0
        self.started_after_s: Optional[float] = None
        self.error = ""
        self.result: Any = None
        self._began: Optional[float] = None

    # -- lifecycle --------------------------------------------------------

    def start(self) -> "asyncio.Task[Any]":
        """Begin watching (idempotent while it runs; a finished one is not restarted)."""
        if self._task is None:
            self._began = self._clock()
            self.state = STATE_WAITING
            self._loop = asyncio.get_running_loop()
            self._wake = asyncio.Event()
            self._task = asyncio.ensure_future(self._run())
        return self._task

    def nudge(self) -> None:
        """Look again now: ends the current wait (a poll interval, or deep
        sleep). Safe from any thread, and before or after it runs. NEVER raises."""
        loop, wake = self._loop, self._wake
        if loop is None or wake is None:
            return
        try:
            self.nudges += 1
            loop.call_soon_threadsafe(wake.set)
        except RuntimeError:                    # the loop is closed: nothing left to wake
            pass

    def _subscribe(self) -> None:
        """Subscribe to every wake source that has something to subscribe to
        by now (one that had nothing yet is asked again on the next round)."""
        for i, source in enumerate(self._wake_sources):
            if i in self._unsubscribe:
                continue
            try:
                undo = source(self.nudge)
            except Exception:  # noqa: BLE001 -- a wake source is a convenience, never a dependency
                undo = None
            if undo is not None:
                self._unsubscribe[i] = undo

    def _unsubscribe_all(self) -> None:
        for undo in self._unsubscribe.values():
            try:
                undo()
            except Exception:  # noqa: BLE001
                pass
        self._unsubscribe.clear()

    async def _nap(self, seconds: float) -> bool:
        """Wait up to *seconds* (jittered, so several bootstrappers do not
        probe in step), or until nudged. True when it was a nudge."""
        assert self._wake is not None
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=seconds * random.uniform(0.75, 1.25))
        except asyncio.TimeoutError:
            return False
        finally:
            self._wake.clear()
        return True

    async def stop(self) -> None:
        """Stop watching. A subsystem already started is the caller's to stop."""
        task = self._task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._unsubscribe_all()
        if self.state not in (STATE_STARTED, STATE_FAILED):
            self.state = STATE_STOPPED

    # -- the wait -----------------------------------------------------------

    def _blocked_by(self) -> Optional[str]:
        """The first condition that does not hold, as its reason."""
        for condition in self._conditions:
            try:
                why = condition()
            except Exception as exc:  # noqa: BLE001 -- a condition that cannot answer does not hold
                why = f"{getattr(condition, '__name__', 'condition')} failed ({type(exc).__name__})"
            if why:
                return str(why)
        return None

    async def _check(self) -> Optional[str]:
        if not self._offload:
            return self._blocked_by()
        return await asyncio.get_running_loop().run_in_executor(None, self._blocked_by)

    @staticmethod
    def _family(reason: str) -> str:
        """A reason without its numbers: "memory thrashing (page-ins 3100/s)"
        and "... 2900/s" are one reason to count and to log."""
        return reason.split("(", 1)[0].strip()

    async def _run(self) -> None:
        wait = poll_base_s()
        clear_since: Optional[float] = None
        last_family = None
        try:
            while True:
                self._subscribe()
                self.polls += 1
                why = await self._check()
                now = self._clock()
                if why:
                    family = self._family(why)
                    self.deferrals[family] = self.deferrals.get(family, 0) + 1
                    self.state, self.reason, clear_since = STATE_WAITING, why, None
                    if family != last_family:
                        logger.info("[DeferredBoot] %s deferred: %s", self.name, why)
                        last_family, wait = family, poll_base_s()
                    else:
                        wait = min(poll_max_s(), wait * 2)
                else:
                    if clear_since is None:
                        clear_since, wait, last_family = now, poll_base_s(), None
                    self.state, self.reason = STATE_SETTLING, ""
                    if now - clear_since >= settle_s():
                        if await self._attempt():
                            return
                        clear_since = None
                        if self.attempts >= max_attempts():
                            await self._deep_sleep()
                            wait, last_family = poll_base_s(), None
                            continue
                        wait = min(poll_max_s(), poll_base_s() * (2 ** self.attempts))
                if await self._nap(wait):
                    wait, last_family = poll_base_s(), None       # nudged: something changed
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 -- the watcher itself must not die quietly
            self.state, self.error = STATE_FAILED, f"{type(exc).__name__}: {exc}"
            logger.exception("[DeferredBoot] %s watcher failed", self.name)
        finally:
            self._unsubscribe_all()

    async def _deep_sleep(self) -> None:
        """The build failed as often as it may in a row. Not a verdict: on a
        host whose memory can be spoken for for hours it is only "not now".
        Sleep until nudged (pressure released) or the long interval passes,
        then begin again with a fresh set of attempts."""
        self.deep_sleeps += 1
        self.state = STATE_DEEP_SLEEP
        self.reason = f"{self.attempts} start(s) failed in a row: {self.error}"
        logger.warning("[DeferredBoot] %s did not start in %d attempt(s) (%s): sleeping until memory is "
                       "released, or %.0f s, then trying again", self.name, self.attempts, self.error,
                       deep_sleep_s())
        nudged = await self._nap(deep_sleep_s())
        self.attempts = 0
        self.state, self.reason = STATE_WAITING, ""
        logger.info("[DeferredBoot] %s awake (%s): looking again", self.name,
                    "nudged" if nudged else "the long interval passed")

    async def _attempt(self) -> bool:
        self.attempts += 1
        self.state = STATE_STARTING
        try:
            self.result = await self._build()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self.error = f"{type(exc).__name__}: {exc}"
            self.state = STATE_WAITING
            logger.warning("[DeferredBoot] %s did not start (attempt %d of %d): %s", self.name, self.attempts,
                           max_attempts(), self.error, exc_info=True)
            return False
        self.state, self.error = STATE_STARTED, ""
        self.started_after_s = self._clock() - (self._began or self._clock())
        logger.info("[DeferredBoot] %s started %.0f s after it was first possible to ask (%d poll(s); deferred for: %s)",
                    self.name, self.started_after_s, self.polls,
                    ", ".join(f"{k} x{v}" for k, v in self.deferrals.items()) or "nothing")
        return True

    def status(self) -> Dict[str, Any]:
        return {"name": self.name, "state": self.state, "reason": self.reason, "deferrals": dict(self.deferrals),
                "polls": self.polls, "attempts": self.attempts, "error": self.error,
                "deep_sleeps": self.deep_sleeps, "nudges": self.nudges,
                "wake_sources": f"{len(self._unsubscribe)}/{len(self._wake_sources)} subscribed",
                "started_after_s": self.started_after_s,
                "waiting_s": None if self._began is None else round(self._clock() - self._began, 1)}


__all__ = ["Condition", "DeferredBootstrap", "STATE_DEEP_SLEEP", "STATE_FAILED", "STATE_IDLE", "STATE_SETTLING",
           "STATE_STARTED", "STATE_STARTING", "STATE_STOPPED", "STATE_WAITING", "WakeSource", "deep_sleep_s",
           "max_attempts", "memory_abundant", "memory_release", "poll_base_s", "poll_max_s", "settle_s",
           "voice_idle"]
