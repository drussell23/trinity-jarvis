"""
settled_reader - one background reader of settled conversations, for every job that reads them.

WHY
---
``memory_extraction`` reads what was said, once a conversation has settled
and nobody is talking, and asks a brain what is worth keeping. Its scheduling
-- told when a turn is kept and when the voice surface changes; a timer it
computed, never a fixed sleep; out of the way of a voice session (a brain
call it made ends when one begins); calls bounded by the hour; a fault that
stands backed off and spread; the reading of a pass's text done off the
loop -- is not about facts. A second reader of the
same conversations (``promise_audit``: what JARVIS said it would do, against
what the turn did) needs every part of it. Copied, the two would drift: one
would learn to step aside for a voice session and the other would not.

WHAT
----
:class:`SettledReader` is that scheduling, and nothing else. A reader is a
subclass that says what one pass does (:meth:`SettledReader.step`: what it
came to, and when to look again) and its own bounds
(:meth:`calls_per_hour`, :meth:`retry_first_s`, :meth:`retry_most_s`,
:meth:`max_tokens_out`), its brain-call ``CALLER`` and its log ``LABEL``.
A pass asks its brain through :meth:`ask_unless_voice`, which counts the
call against the hour and raises :class:`VoiceBegan` when a voice session
begins first.

:func:`env_number` is the one reading of a bounded numeric setting: env,
read fresh, a bad or missing value is the default, clamped to its range.

:func:`off_loop` is where a pass does its own work on text -- taking the
secrets out of a payload, checking a brain's candidates. That work is pure
Python over everything a batch holds, and done where the pass runs it holds
the process's event loop for as long as it takes (2026-12-03: the kernel's
loop stood still 9.45 s inside ``spoken_secrets._cues``, called from
``memory_extraction.step``). It goes to the process's off-loop workers
(``async_offload.call_off_loop``), and no more of it runs at once than the
policy says (``settled_readers.off_loop_max_concurrent``): a second reader
waits its turn rather than taking a second core from the voice.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import random
import time
import weakref
from collections import Counter, deque
from typing import Any, Awaitable, Callable, Deque, Dict, List, Optional, Tuple, TypeVar

logger = logging.getLogger(__name__)

#: A brain: ``(messages, caller_id=..., max_tokens=...) -> (text, served_by)``.
Brain = Callable[..., Awaitable[Tuple[str, str]]]


def env_number(name: str, default: float, least: float, most: float) -> float:
    """The setting *name* (env, read fresh): *default* when unset or not a
    number, clamped to [*least*, *most*]."""
    try:
        return min(most, max(least, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


def env_switch(name: str, default: bool = True) -> bool:
    """The on/off setting *name*: off only when it says so."""
    raw = (os.environ.get(name) or "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "no", "off")


class VoiceBegan(Exception):
    """A voice session began while a brain was answering."""


# ---------------------------------------------------------------------------
# A pass's own work on text: off the loop, a bounded number at once
# ---------------------------------------------------------------------------

_T = TypeVar("_T")
#: Each loop's turnstile: ``(how many at once, the semaphore that holds them to it)``.
_LANES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Tuple[int, asyncio.Semaphore]]" = \
    weakref.WeakKeyDictionary()


def off_loop_most() -> int:
    """How many pieces of the readers' off-loop work may run at once (policy
    ``settled_readers.off_loop_max_concurrent``). A policy that cannot be
    read, or says nothing usable, is the tightest bound there is: one."""
    try:
        from backend.core import policy_file
        said = policy_file.section("settled_readers").get("off_loop_max_concurrent")
    except Exception:  # noqa: BLE001 -- an unreadable policy bounds the work; it never unbounds it
        logger.debug("[SettledReader] the off-loop bound could not be read; one at a time", exc_info=True)
        return 1
    if isinstance(said, bool) or not isinstance(said, int) or said < 1:
        return 1
    return said


def _lane(most: int) -> asyncio.Semaphore:
    """The running loop's turnstile for *most* at once (a new one when the
    policy's number changed: what the old one admitted finishes under it)."""
    loop = asyncio.get_running_loop()
    held = _LANES.get(loop)
    if held is None or held[0] != most:
        held = (most, asyncio.Semaphore(most))
        _LANES[loop] = held
    return held[1]


def _settle(lane: asyncio.Semaphore, work: "asyncio.Future[Any]") -> None:
    lane.release()
    if not work.cancelled():
        work.exception()                                 # read, so a pass that left early leaves no warning


async def off_loop(fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
    """``fn(*args, **kwargs)`` on the process's off-loop workers, with the
    caller's context -- at most :func:`off_loop_most` such calls at once.

    Its place is given back when the WORK ends, not when the caller stops
    waiting: a pass cancelled mid-read (shutdown, a voice session) leaves a
    thread still reading, and the next pass does not start a second beside it."""
    from backend.core.async_offload import call_off_loop

    # The policy is read off the loop too: a first read of it parses the file.
    lane = _lane(await call_off_loop(off_loop_most))
    await lane.acquire()
    work = asyncio.ensure_future(call_off_loop(fn, *args, **kwargs))
    work.add_done_callback(lambda done: _settle(lane, done))
    return await asyncio.shield(work)


class SettledReader:
    """Reads settled conversations, one pass at a time (subclass: :meth:`step`)."""

    #: The brain call's caller id (``voice_brain_lane``'s accounting).
    CALLER = ""
    #: How its log lines begin.
    LABEL = "[SettledReader]"

    def __init__(self, *, memory: Any = None, brain: Optional[Brain] = None,
                 idle: Optional[Callable[[], Optional[str]]] = None,
                 clock: Callable[[], float] = time.time, jitter: Callable[[], float] = random.random) -> None:
        self._memory = memory
        self._brain = brain
        self._idle = idle
        self._clock = clock
        self._jitter = jitter
        self._wake: Optional[asyncio.Event] = None
        self._voice_began: Optional[asyncio.Event] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._task: Optional["asyncio.Task[None]"] = None
        self._unsubscribe: List[Callable[[], None]] = []
        self._calls: Deque[float] = deque()              # when each brain call was made (the hourly bound)
        self._standing = 0                               # consecutive passes a standing fault held the lane
        self._busy = 0                                   # consecutive passes a voice session was in the way
        self.passes: Counter = Counter()                 # what each pass came to, for status and tests
        self.last: Dict[str, Any] = {}

    # -- what a reader declares ---------------------------------------------------
    def calls_per_hour(self) -> int:
        raise NotImplementedError

    def retry_first_s(self) -> float:
        raise NotImplementedError

    def retry_most_s(self) -> float:
        raise NotImplementedError

    def max_tokens_out(self) -> int:
        raise NotImplementedError

    async def step(self) -> Tuple[str, Optional[float]]:
        """One pass: what it came to, and when to look again (an absolute
        time; None: when told). Never raises but for cancellation."""
        raise NotImplementedError

    # -- collaborators (the process's own unless one was given) ------------------------
    def memory(self) -> Any:
        if self._memory is not None:
            return self._memory
        from backend.core.voice_memory import get_voice_memory
        return get_voice_memory()

    async def _ask(self, messages: List[Dict[str, Any]]) -> Tuple[str, str]:
        if self._brain is not None:
            return await self._brain(messages, caller_id=self.CALLER, max_tokens=self.max_tokens_out())
        from backend.core import voice_brain_lane as lane
        return await lane.background_text(messages, caller_id=self.CALLER, max_tokens=self.max_tokens_out())

    def busy(self) -> Optional[str]:
        """Why this is not the moment (a voice session), or None."""
        if self._idle is not None:
            return self._idle()
        from backend.core.deferred_bootstrap import voice_idle
        return voice_idle()

    async def off_loop(self, fn: Callable[..., _T], *args: Any, **kwargs: Any) -> _T:
        """A pass's own work on text, off the loop (:func:`off_loop`)."""
        return await off_loop(fn, *args, **kwargs)

    # -- being told ---------------------------------------------------------------
    def nudge(self) -> None:
        """Something may be ready to read: look now. Safe from any thread."""
        loop, wake = self._loop, self._wake
        if loop is None or wake is None or loop.is_closed():
            return
        try:
            loop.call_soon_threadsafe(wake.set)
        except RuntimeError:
            pass                                         # the loop has ended

    def _on_voice(self, state: str) -> None:
        from backend.core import voice_activity
        loop, began = self._loop, self._voice_began
        if loop is None or began is None or loop.is_closed():
            return
        try:
            if state == voice_activity.IDLE:
                loop.call_soon_threadsafe(began.clear)
                self.nudge()
            else:
                loop.call_soon_threadsafe(began.set)
        except RuntimeError:
            pass

    def _on_kept(self, kind: str) -> None:
        from backend.core.voice_memory import TURN
        if kind == TURN:
            self.nudge()

    # -- a pass's own tools ----------------------------------------------------------
    def _over_budget(self, now: float) -> Optional[float]:
        """When the next call may be made, if the hour's calls are spent."""
        while self._calls and now - self._calls[0] >= 3600.0:
            self._calls.popleft()
        cap = self.calls_per_hour()
        if len(self._calls) < cap:
            return None
        return (self._calls[0] + 3600.0) if self._calls else now + 3600.0

    def held_back(self, now: float) -> Optional[Tuple[str, float]]:
        """``("busy", when)`` while a voice session is in the way, counting
        the passes it held so each waits longer; None when this is the moment."""
        why = self.busy()
        if why:
            self._busy += 1
            self.last = {"busy": why}
            return "busy", now + self._backoff(self._busy, first=1.0, most=max(1.0, self.quiet_s()))
        self._busy = 0
        return None

    def quiet_s(self) -> float:
        """How long a conversation must have been settled before it is read
        (the longest a held pass waits before looking again)."""
        raise NotImplementedError

    def standing_fault(self, fault: Any, *, at: Optional[float] = None) -> Tuple[str, float]:
        """The lane cannot serve at all just now: the call is not counted
        (not an attempt at these turns), and the next pass -- from *at*, the
        pass's own time (default now) -- waits longer each time."""
        self._calls.pop()
        self._standing += 1
        self.last = {"standing": getattr(fault, "kind", str(fault))}
        return "lane_unavailable", (self._clock() if at is None else at) + self._backoff(
            self._standing, first=self.retry_first_s(), most=self.retry_most_s())

    def answered(self) -> None:
        """A call was answered: no standing fault holds the lane."""
        self._standing = 0

    async def ask_unless_voice(self, messages: List[Dict[str, Any]], *,
                               at: Optional[float] = None) -> Tuple[str, str]:
        """The brain's answer, the call counted against the hour at *at* (the
        pass's own time; default now) -- unless a voice session begins first,
        in which case the call is ended and not counted (:class:`VoiceBegan`):
        a local brain answering this is one a spoken turn would have to wait
        behind."""
        self._calls.append(self._clock() if at is None else at)
        try:
            return await self._ask_unless_voice(messages)
        except VoiceBegan:
            self._calls.pop()
            raise

    async def _ask_unless_voice(self, messages: List[Dict[str, Any]]) -> Tuple[str, str]:
        began = self._voice_began
        call = asyncio.ensure_future(self._ask(messages))
        if began is None:
            return await call
        watch = asyncio.ensure_future(began.wait())
        try:
            await asyncio.wait({call, watch}, return_when=asyncio.FIRST_COMPLETED)
        except asyncio.CancelledError:
            call.cancel()
            watch.cancel()
            raise
        if call.done():
            watch.cancel()
            return call.result()
        call.cancel()
        try:
            await call
        except (asyncio.CancelledError, Exception):  # noqa: BLE001 -- ended on purpose
            pass
        raise VoiceBegan()

    def _backoff(self, tries: int, *, first: float, most: float) -> float:
        """A wait that doubles with *tries*, bounded, spread by up to a quarter."""
        base = min(most, first * (2 ** max(0, tries - 1)))
        return base * (1.0 + 0.25 * self._jitter())

    # -- the loop -----------------------------------------------------------------
    async def run(self) -> None:
        """Until cancelled: wait to be told (or for the time the last pass
        named), then read one batch."""
        from backend.core import voice_activity

        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        self._voice_began = asyncio.Event()
        self._unsubscribe.append(voice_activity.on_change(self._on_voice))
        try:
            self.memory().subscribe(self._on_kept)
        except Exception:  # noqa: BLE001 -- untold of new turns, it is still told by the voice surface
            logger.debug("%s not subscribed to memory", self.LABEL, exc_info=True)
        look_at: Optional[float] = self._clock()          # once at the start: turns may be waiting from before
        failures = 0
        try:
            while True:
                wait = None if look_at is None else max(0.0, look_at - self._clock())
                if wait is None:
                    await self._wake.wait()
                elif wait > 0:
                    # A timer that sets the same event, not ``wait_for``: a
                    # cancellation that lands as a ``wait_for`` times out can
                    # be swallowed by it (Python 3.9-3.11), and this task then
                    # waited on -- cancelled, and never ending -- while its
                    # loop tried to close. One await, which always honours it.
                    timer = self._loop.call_later(wait, self._wake.set)
                    try:
                        await self._wake.wait()
                    finally:
                        timer.cancel()
                self._wake.clear()
                try:
                    what, look_at = await self.step()
                    failures = 0
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001 -- a pass that broke is tried again, later each time
                    failures += 1
                    what = "error"
                    look_at = self._clock() + self._backoff(failures, first=self.retry_first_s(),
                                                            most=self.retry_most_s())
                    logger.warning("%s a pass failed; looking again in %.0fs", self.LABEL,
                                   look_at - self._clock(), exc_info=True)
                self.passes[what] += 1
        finally:
            for stop in self._unsubscribe:
                try:
                    stop()
                except Exception:  # noqa: BLE001
                    pass
            self._unsubscribe.clear()

    def start(self) -> None:
        """Start the task on the running loop (once)."""
        if self._task is None or self._task.done():
            self._task = asyncio.ensure_future(self.run())

    async def close(self) -> None:
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass

    def status(self) -> Dict[str, Any]:
        return {"running": self._task is not None and not self._task.done(), "passes": dict(self.passes),
                "last": dict(self.last), "calls_this_hour": len(self._calls)}


class ProcessReader:
    """The process's one reader of a kind: started on the running loop when
    a turn is kept, told, and ended before the memory closes."""

    def __init__(self, make: Callable[[], SettledReader], enabled: Callable[[], bool]) -> None:
        self._make = make
        self._enabled = enabled
        self.reader: Optional[SettledReader] = None

    def wake(self) -> None:
        """A turn was kept: make sure the reader runs on this loop, and tell
        it. Costs nothing when it is switched off. Never raises."""
        if not self._enabled():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        try:
            if self.reader is None or self.reader._loop not in (None, loop):
                self.reader = self._make()
            self.reader.start()
            self.reader.nudge()
        except Exception:  # noqa: BLE001 -- a turn never fails on what reads it later
            logger.debug("[SettledReader] not started", exc_info=True)

    async def close(self) -> None:
        reader, self.reader = self.reader, None
        if reader is not None:
            await reader.close()


__all__ = ["Brain", "ProcessReader", "SettledReader", "VoiceBegan", "env_number", "env_switch"]
