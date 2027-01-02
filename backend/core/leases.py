"""leases - a resource runs only while a reader holds it (Memory Sovereign RC1, Phase A1).

WHY
---
Sight's main-display stream started on the first look and was never stopped
(nothing in the kernel called ``VisionActivator.shutdown``); it copied and
hashed frames for the rest of the session. Only the ghost display's stream
(``ghost_sight.watching``) had a reader count and a linger, and even it held
ONE process-wide lock across a stream's whole start (up to its first-frame
budget), so every other display's reader waited behind it.

WHAT
----
:class:`Leases` is that reader count and linger, once, for any keyed
resource (a display's stream, a model, a helper):

* the first lease of a key starts its resource (``start(key, *args)``), the
  last release lets it go after ``linger_s(key)`` (read at release time, so a
  policy change takes effect), and a lease taken during the linger keeps it;
* each key has its OWN lock: a slow start of one key never holds another;
  concurrent first leases of a key share one start;
* a resource found ``failed`` is replaced by the next lease -- unless
  ``refuse(resource)`` names why it must not be started again (the user
  stopped it, it is not authorised), which the lease raises;
* three ways to hold: ``async with leases.hold(key)`` (released when the
  block ends, however it ends); :meth:`Leases.acquire` for a caller without
  a block, released by :meth:`Lease.release` OR when the task that took it
  ends -- done, cancelled or raised. Structured, never a timeout guess. A
  task holds a key at most once (acquiring it again returns its lease), so a
  loop that asks each turn does not pile up readers; and :meth:`Leases.take`
  for an owner that outlives the task that started it (a service between its
  ``start()`` and its ``stop()``), released only by :meth:`Lease.release`.
  Releasing twice is harmless;
* a registry given ``detach`` stops in two steps: ``detach(resource)`` takes
  the running thing out of its slot at once, under the key's lock, and
  ``stop`` is given what it returned and runs AFTER the lock is released.
  The key's next lease then starts a new resource immediately, beside the
  old one being stopped -- for a resource whose stop may take long and
  whose successor shares nothing with it (a worker pool being drained);
* :meth:`Leases.stop_all` stops every resource now; :func:`stop_every` does
  it for every registry in the process (the kernel's shutdown);
* a registry made with ``sight=True`` holds something that LOOKS (a capture
  stream). :func:`revoke_all_sight_leases` is the operator's "stop looking":
  it bumps the process's revocation epoch, latches the operator pause, halts
  every registered in-flight look (:func:`register_sight_work`) and stops
  every sight registry's resources at once, with no linger. While the pause
  is latched a sight lease raises :class:`SightPaused` (nothing that looks
  starts again by itself) until :func:`resume_sight`; a start that was under
  way when the epoch moved is stopped as soon as it returns, never kept.

The registry is ONE loop's (its home: the loop that first used it, or the
next one once that loop is closed). Every count change happens on the home
loop, without an await between reading and writing, so a release is
synchronous and can be a task's done-callback. A caller on another loop (the
HUD's dispatch loop runs on its own thread) is served on the home loop,
thread-safely: its start, its release and a stop all run there, so a
resource is never started, counted or stopped from two threads at once.
Python 3.9+.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import threading
import time
import weakref
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import (Any, AsyncIterator, Awaitable, Callable, Dict, Generic, Hashable, List, Optional, Set, Tuple,
                    TypeVar)

from backend.core.lease_watch import LeaseRevokedError, LeaseWatch, current_turn

logger = logging.getLogger(__name__)

R = TypeVar("R")


@dataclass(eq=False)
class _Entry(Generic[R]):
    key: Hashable
    resource: R
    readers: int = 0
    linger: Optional["asyncio.Task[None]"] = None


def _holder() -> str:
    """The task taking a lease, as a person reads it (its name and coroutine)."""
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    if task is None:
        return "no task"
    coro = task.get_coro()
    return f"{task.get_name()} ({getattr(coro, '__qualname__', type(coro).__name__)})"


class Lease(Generic[R]):
    """One reader's hold on a key's resource. :meth:`release` lets it go
    (again: nothing). Taken with :meth:`Leases.acquire`, it is also let go
    when the task that took it ends. :meth:`touch` says it is in use; a
    lease the registry took back (:mod:`backend.core.lease_watch`) raises
    :class:`LeaseRevokedError` there."""

    def __init__(self, registry: "Leases[R]", entry: _Entry[R]) -> None:
        self._registry = registry
        self._holding = True
        self._entry = entry
        self._task: Optional["asyncio.Task[Any]"] = None
        self.revoked: Optional[str] = None
        self.holder = _holder()
        self.acquired_mono_ns = self.last_activity_mono_ns = time.monotonic_ns()
        #: The watch's bounds already said for this lease (each once per crossing).
        self.said: Set[str] = set()
        #: Its holder said it reads nothing for now (:meth:`rest`).
        self.resting = False
        #: The user's command it was last used for (``lease_watch.serving``).
        self.turn = current_turn()

    @property
    def key(self) -> Hashable:
        return self._entry.key

    @property
    def resource(self) -> R:
        return self._entry.resource

    @property
    def released(self) -> bool:
        return not self._holding

    def touch(self) -> None:
        """In use now (a frame read). Raises :class:`LeaseRevokedError` when
        the lease was taken back: its resource is not to be read."""
        if self.revoked is not None:
            raise LeaseRevokedError(f"{self._registry.name} {self.key}: {self.revoked}")
        self.last_activity_mono_ns = time.monotonic_ns()
        self.said.discard("no_progress")
        self.resting, self.turn = False, current_turn()

    def rest(self) -> None:
        """Nothing to read until the next :meth:`touch`, and the holder knows
        it (a watch whose window is hidden): not a holder that stopped."""
        self.resting = True

    def release(self) -> None:
        self._untie()
        if not self._holding:
            return
        self._holding = False
        self._registry._from_anywhere(self._registry._let_go, self)

    def _revoke(self, why: str) -> None:
        """Taken back (on the home loop): its reader let go, the task's tie
        kept so the holder's next use raises."""
        if not self._holding:
            return
        self.revoked, self._holding = why, False
        self._registry._let_go(self)

    def _untie(self) -> None:
        task, self._task = self._task, None
        if task is not None:
            task.remove_done_callback(self._task_ended)
            self._registry._tied.pop((self._entry.key, task), None)

    def _tie(self, task: "asyncio.Task[Any]") -> None:
        self._task = task
        task.add_done_callback(self._task_ended)

    def _task_ended(self, _task: Any) -> None:
        self._task = None                            # its callback is spent
        self._registry._tied.pop((self._entry.key, _task), None)
        self.release()


def _no_failure(_resource: Any) -> bool:
    return False


async def _nothing_left() -> None:
    return None


def _no_refusal(_resource: Any) -> Optional[BaseException]:
    return None


class SightPaused(RuntimeError):
    """The operator stopped sight ("stop looking"): nothing that looks starts
    until :func:`resume_sight`."""


class _SightGate:
    """Every sight registry's one switch: the monotonic revocation epoch,
    the operator's pause latch, and the in-flight looks a revoke halts.
    Thread-safe: the hotkey's thread and any loop may read or move it."""

    def __init__(self) -> None:
        self.epoch = 0
        self.paused: Optional[str] = None
        self._work: "weakref.WeakSet[Any]" = weakref.WeakSet()
        self._guard = threading.Lock()

    def latch(self, reason: str) -> int:
        with self._guard:
            self.epoch += 1
            self.paused = reason
            epoch = self.epoch
        _sight_changed()
        return epoch

    def resume(self) -> bool:
        """The pause let go (False: it was not latched)."""
        with self._guard:
            was, self.paused = self.paused, None
        _sight_changed()
        return was is not None

    def check(self) -> int:
        """The epoch a start proceeds under; raises SightPaused while latched."""
        paused = self.paused
        if paused is not None:
            raise SightPaused(f"sight was stopped by the operator ({paused}); it starts again only once resumed")
        return self.epoch

    def register(self, work: Any) -> None:
        with self._guard:
            self._work.add(work)

    def reset_for_tests(self) -> None:
        with self._guard:
            self.epoch, self.paused = 0, None
            self._work = weakref.WeakSet()

    def halt_all(self) -> Tuple[int, Tuple[str, ...]]:
        """Every registered look halted now: (how many, what failed)."""
        with self._guard:
            work = list(self._work)
        failures = []
        for item in work:
            try:
                item.halt()
            except Exception as exc:  # noqa: BLE001 -- one failed halt never keeps the others looking
                failures.append(f"{type(item).__name__}: {exc}")
        return len(work) - len(failures), tuple(failures)


#: The process's one sight gate (module docstring).
SIGHT = _SightGate()


@dataclass(frozen=True)
class Revocation:
    """What one "stop looking" did: its epoch, why, the sight registries
    stopped, the resources they held, the looks halted, what failed, and how
    long it took."""

    epoch: int
    reason: str
    registries: Tuple[str, ...]
    stopped: int
    halted: int
    failures: Tuple[str, ...]
    elapsed_ms: float


#: Every registry in this process, for :func:`stop_every` (weakly: a registry
#: nothing else keeps is gone, and so are its resources' owners).
_REGISTRIES: "weakref.WeakSet[Leases[Any]]" = weakref.WeakSet()

#: Told (from whatever thread moved it) when whether JARVIS watches may have changed: a sight
#: registry started or let go of a stream, or the operator stopped or resumed sight.
_SIGHT_LISTENERS: List[Callable[[], None]] = []


def on_sight_change(listener: Callable[[], None]) -> Callable[[], None]:
    """Tell *listener* whenever :func:`watching` may have changed; returns its removal."""
    _SIGHT_LISTENERS.append(listener)
    return lambda: _SIGHT_LISTENERS.remove(listener) if listener in _SIGHT_LISTENERS else None


def _sight_changed() -> None:
    for listener in list(_SIGHT_LISTENERS):
        try:
            listener()
        except Exception:  # noqa: BLE001 -- a listener never stops a lease or a pause
            logger.debug("[Leases] a sight listener failed", exc_info=True)


def watching() -> bool:
    """Whether JARVIS is looking now: sight not stopped, and a sight registry holds a stream."""
    return SIGHT.paused is None and any(r.sight and r.held for r in list(_REGISTRIES))


@dataclass(eq=False)
class Leases(Generic[R]):
    """A keyed registry of leased resources (module docstring). *name* is
    what its log lines say; *changed* is told after a key's resource is
    registered or let go (so a reader woken by it reads the registry as it
    now is)."""

    name: str
    start: Callable[..., Awaitable[R]]
    stop: Callable[[R], Awaitable[None]]
    linger_s: Callable[[Hashable], float]
    failed: Callable[[R], bool] = _no_failure
    refuse: Callable[[R], Optional[BaseException]] = _no_refusal
    #: Given, a stop is ``stop(detach(resource))`` with the detach under the
    #: key's lock and the stop after it (module docstring).
    detach: Optional[Callable[[R], Any]] = None
    changed: Callable[[], None] = lambda: None
    #: True: its resources look (a capture stream) -- governed by :data:`SIGHT`.
    sight: bool = False
    #: key -> its running resource: what a reader that never starts one reads.
    held: Dict[Hashable, R] = field(default_factory=dict)
    _entries: Dict[Hashable, _Entry[R]] = field(default_factory=dict)
    _locks: Dict[Hashable, asyncio.Lock] = field(default_factory=dict)
    _tasks: Set["asyncio.Task[None]"] = field(default_factory=set)
    _tied: Dict[Tuple[Hashable, Any], Lease[R]] = field(default_factory=dict)
    _loop: Optional[asyncio.AbstractEventLoop] = None
    watch: LeaseWatch = field(init=False)

    def __post_init__(self) -> None:
        self.watch = LeaseWatch(self)
        _REGISTRIES.add(self)

    # -- its home loop ------------------------------------------------------------------------------------

    def _home(self) -> Optional[asyncio.AbstractEventLoop]:
        """The registry's home loop when it is NOT the caller's (None: the
        caller is home). A home that is closed or stopped is given up: the
        caller's loop becomes home."""
        here = asyncio.get_running_loop()
        home = self._loop
        if home is None or home is here or home.is_closed() or not home.is_running():
            self._loop = here
            return None
        return home

    async def _at_home(self, make: Callable[[], Awaitable[Any]],
                       undo: Optional[Callable[[Any], None]] = None) -> Any:
        """``await make()`` on the home loop. A caller cancelled while it ran
        there: *undo* is given what it produced (a reader is never leaked) --
        on whichever thread finishes last, so *undo* must be thread-safe."""
        home = self._home()
        if home is None:
            return await make()
        done = asyncio.run_coroutine_threadsafe(make(), home)
        try:
            return await asyncio.wrap_future(done)
        except asyncio.CancelledError:
            if undo is not None:
                done.add_done_callback(lambda f: _undo_if_produced(f, undo))
            raise

    def _from_anywhere(self, fn: Callable[..., Any], *args: Any) -> None:
        """``fn(*args)`` on the home loop, from whatever thread calls."""
        home = self._loop
        try:
            here: Optional[asyncio.AbstractEventLoop] = asyncio.get_running_loop()
        except RuntimeError:
            here = None
        if home is None or home is here or home.is_closed():
            fn(*args)
        else:
            home.call_soon_threadsafe(fn, *args)

    def _leave_from_anywhere(self, entry: _Entry[R]) -> None:
        """:meth:`_leave` on the home loop, from whatever thread releases."""
        self._from_anywhere(self._leave, entry)

    def _let_go(self, lease: Lease[R]) -> None:
        self.watch.gone(lease)
        self._leave(lease._entry)

    def _lease(self, entry: _Entry[R]) -> Lease[R]:
        lease = Lease(self, entry)
        if self.sight:                              # only what looks is read, so only it can stop reading
            self._from_anywhere(self.watch.track, lease)
        return lease

    # -- holding ------------------------------------------------------------------------------------------

    async def acquire(self, key: Hashable, *start_args: Any) -> Lease[R]:
        """A lease on *key*'s resource, started if none runs, let go by
        :meth:`Lease.release` or when the calling task ends. The task's
        lease on *key* already held is that lease (its resource is running:
        no second start, no second reader)."""
        task = asyncio.current_task()
        held = self._tied.get((key, task)) if task is not None else None
        if held is not None and not held.released and self._entries.get(key) is held._entry \
                and not self.failed(held.resource):
            held.touch()                            # asking again is using it
            return held
        if held is not None:
            held.release()                          # gone, failed or revoked: a new one
        lease = self._lease(await self._enter(key, start_args))
        if task is not None:
            lease._tie(task)
            self._tied[(key, task)] = lease
        return lease

    async def take(self, key: Hashable, *start_args: Any) -> Lease[R]:
        """A lease on *key*'s resource that belongs to an OWNER, not to the
        calling task: it lasts until :meth:`Lease.release`, however many
        tasks come and go meanwhile. For a service whose ``start()`` and
        ``stop()`` are separate calls (the task that booted it is long gone
        when it stops). Each call is one more reader, so a holder releases
        each lease it took, once; releasing again is harmless."""
        return self._lease(await self._enter(key, start_args))

    async def give_back(self, lease: Lease[R]) -> None:
        """Release *lease* and, when that left its key with no reader and no
        linger, stop the resource BEFORE returning. For a caller that must
        leave nothing running behind it (a service's ``stop()``): a plain
        :meth:`Lease.release` only schedules that stop. A key another reader
        still holds, or one that lingers, is left exactly as a release
        leaves it; a lease already released is given back harmlessly."""
        entry = lease._entry
        lease.release()
        await self._at_home(lambda: self._stop_if_idle(entry))

    async def _stop_if_idle(self, entry: _Entry[R]) -> None:
        async with self._lock(entry.key):           # after a start or a stop of the key under way
            if entry.readers or self._entries.get(entry.key) is not entry or self._linger_for(entry.key) > 0.0:
                return
            self._cancel_linger(entry)
            self._forget(entry)
            finish = await self._retire(entry)
        await finish()

    async def _retire(self, entry: _Entry[R]) -> Callable[[], Awaitable[None]]:
        """CALLED UNDER THE KEY'S LOCK, for an entry already forgotten. With
        no ``detach`` the resource is stopped here, under the lock (a stop
        and the next start never overlap), and what is returned does nothing.
        With one, the resource is detached here and what is returned stops
        what was detached: the caller awaits it once the lock is released."""
        if self.detach is None:
            await self._stop_quietly(entry)
            return _nothing_left
        try:
            detached = self.detach(entry.resource)
        except Exception:  # noqa: BLE001 -- nothing detached: nothing to stop, and nothing registered
            logger.warning("[%s] detaching %s failed", self.name, entry.key, exc_info=True)
            return _nothing_left
        return lambda: self._stop_quietly(_Entry(entry.key, detached))

    @asynccontextmanager
    async def holding(self, key: Hashable, *start_args: Any) -> AsyncIterator[Lease[R]]:
        """A lease on *key* for the duration of the ``async with`` (its
        holder touches it as it reads)."""
        lease = self._lease(await self._enter(key, start_args))
        try:
            yield lease
        finally:
            lease.release()

    @asynccontextmanager
    async def hold(self, key: Hashable, *start_args: Any) -> AsyncIterator[R]:
        """*key*'s resource for the duration of the ``async with``."""
        async with self.holding(key, *start_args) as lease:
            yield lease.resource

    def touch(self, key: Hashable) -> None:
        """The calling task's lease on *key* (from :meth:`acquire`) is in use;
        raises :class:`LeaseRevokedError` when it was taken back. A task that
        holds none: nothing."""
        task = asyncio.current_task()
        lease = self._tied.get((key, task)) if task is not None else None
        if lease is not None:
            lease.touch()

    def readers(self) -> Dict[Hashable, int]:
        """Each running key's reader count (0: lingering)."""
        return {key: entry.readers for key, entry in self._entries.items()}

    # -- the lifecycle -------------------------------------------------------------------------------------

    def _lock(self, key: Hashable) -> asyncio.Lock:
        lock = self._locks.get(key)
        if lock is None:
            lock = self._locks[key] = asyncio.Lock()
        return lock

    async def _enter(self, key: Hashable, start_args: tuple) -> _Entry[R]:
        """One more reader of *key*, counted on the home loop."""
        return await self._at_home(lambda: self._admit(key, start_args), undo=self._leave_from_anywhere)

    async def _admit(self, key: Hashable, start_args: tuple) -> _Entry[R]:
        async with self._lock(key):
            if self.sight:
                SIGHT.check()
                refused = self.watch.refusal()
                if refused is not None:
                    raise refused
            entry = self._entries.get(key)
            if entry is not None and self.failed(entry.resource):
                why = self.refuse(entry.resource)
                if why is not None:
                    raise why
                await self._drop(entry)
                entry = None
            if entry is None:
                entry = _Entry(key, await self._started(key, start_args))
                self._register(entry)
            self._cancel_linger(entry)
            entry.readers += 1
            return entry

    async def _started(self, key: Hashable, start_args: tuple) -> R:
        """*key*'s new resource. A sight resource whose start was under way
        when the operator stopped sight is stopped as it returns, never kept."""
        if not self.sight:
            return await self.start(key, *start_args)
        epoch = SIGHT.check()
        resource = await self.start(key, *start_args)
        if SIGHT.epoch != epoch:
            await (await self._retire(_Entry(key, resource)))()
            SIGHT.check()
            raise SightPaused("sight was stopped while it started; resume it to look again")
        return resource

    def _register(self, entry: _Entry[R]) -> None:
        self._entries[entry.key] = entry
        self.held[entry.key] = entry.resource
        self.changed()
        if self.sight:
            _sight_changed()

    def _forget(self, entry: _Entry[R]) -> bool:
        """*entry* out of the registry (False: it was not the key's entry)."""
        if self._entries.get(entry.key) is not entry:
            return False
        del self._entries[entry.key]
        self.held.pop(entry.key, None)
        self.changed()
        if self.sight:
            _sight_changed()
        return True

    async def _drop(self, entry: _Entry[R]) -> None:
        """A failed resource, let go so the next lease starts a new one."""
        self._cancel_linger(entry)
        if self._forget(entry):
            await (await self._retire(entry))()

    def _leave(self, entry: _Entry[R]) -> None:
        entry.readers = max(0, entry.readers - 1)
        if entry.readers == 0 and self._entries.get(entry.key) is entry and entry.linger is None:
            entry.linger = self._keep(self._linger(entry, self._linger_for(entry.key)))

    def _linger_for(self, key: Hashable) -> float:
        if self.watch.preempting():
            return 0.0                              # the screens sleep / memory is short: now
        try:
            return max(0.0, float(self.linger_s(key)))
        except Exception as exc:  # noqa: BLE001 -- no bound: it stops with its last reader
            logger.warning("[%s] %s: no linger, %s stops with its last reader", self.name, exc, key)
            return 0.0

    async def _linger(self, entry: _Entry[R], linger_s: float) -> None:
        await asyncio.sleep(linger_s)
        async with self._lock(entry.key):           # a stop and the next start of a key never overlap
            if entry.linger is not asyncio.current_task():
                return                              # a lease or a stop took the key over meanwhile
            entry.linger = None
            if entry.readers or not self._forget(entry):
                return
            finish = await self._retire(entry)
        await finish()

    def _let_lingering_go(self) -> None:
        """Every resource no lease holds, let go now (its linger cut to 0)."""
        for entry in list(self._entries.values()):
            if entry.readers == 0:
                self._cancel_linger(entry)
                entry.linger = self._keep(self._linger(entry, 0.0))

    def _cancel_linger(self, entry: _Entry[R]) -> None:
        if entry.linger is not None:
            entry.linger.cancel()
            entry.linger = None

    def _keep(self, work: Awaitable[None]) -> "asyncio.Task[None]":
        task = asyncio.ensure_future(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _stop_quietly(self, entry: _Entry[R]) -> None:
        try:
            await self.stop(entry.resource)
            logger.info("[%s] stopped %s", self.name, entry.key)
        except Exception:  # noqa: BLE001 -- a stop that fails leaves nothing registered to retry
            logger.warning("[%s] stopping %s failed", self.name, entry.key, exc_info=True)

    async def stop_all(self) -> None:
        """Every resource, stopped now, whoever holds it (shutdown), on the
        registry's home loop. A lease still held is let go harmlessly later."""
        await self._at_home(self._stop_all_here)

    async def _stop_all_here(self) -> None:
        self.watch.stop()
        for entry in list(self._entries.values()):
            async with self._lock(entry.key):
                self._cancel_linger(entry)
                finish = await self._retire(entry) if self._forget(entry) else _nothing_left
            await finish()

    def reset_for_tests(self) -> None:
        self.watch.stop()
        self.watch.reasons.clear()
        for task in list(self._tasks):
            task.cancel()
        self._tasks.clear()
        self._tied.clear()
        self._loop = None
        self._entries.clear()
        self.held.clear()
        self._locks.clear()


def _undo_if_produced(done: "concurrent.futures.Future[Any]", undo: Callable[[Any], None]) -> None:
    if not done.cancelled() and done.exception() is None:
        undo(done.result())


async def stop_every() -> None:
    """Every resource of every registry in this process, stopped now (the
    kernel's shutdown): a stop that fails is said and the rest go on."""
    for registry in list(_REGISTRIES):
        await registry.stop_all()


def register_sight_work(work: Any) -> None:
    """*work* (anything with ``halt()``: a look in flight and its queue) is
    halted by the next "stop looking". Held weakly: work that is gone is gone."""
    SIGHT.register(work)


def resume_sight() -> bool:
    """The operator's resume: sight may start again (False: it was not paused)."""
    resumed = SIGHT.resume()
    if resumed:
        logger.info("[Leases] sight resumed by the operator (epoch %d)", SIGHT.epoch)
    return resumed


async def _stop_registries(registries: Tuple["Leases[Any]", ...]) -> Tuple[int, Tuple[str, ...]]:
    """Every registry's resources stopped at once: (how many, what failed)."""
    counts = [len(registry.held) for registry in registries]
    done = await asyncio.gather(*(registry.stop_all() for registry in registries), return_exceptions=True)
    failures = tuple(f"{registry.name}: {result}" for registry, result in zip(registries, done)
                     if isinstance(result, BaseException))
    stopped = sum(count for count, result in zip(counts, done) if not isinstance(result, BaseException))
    return stopped, failures


async def revoke_all_sight_leases(reason: str = "stop_looking") -> Revocation:
    """The operator's "stop looking" (module docstring): the epoch moves and
    the pause latches FIRST (so nothing restarts while the rest happens), then
    every in-flight look is halted and every sight registry stopped, at once."""
    from backend.core import site_permission
    began = time.monotonic()
    epoch = SIGHT.latch(reason)
    site_permission.revoke_all(reason)
    halted, halt_failures = SIGHT.halt_all()
    registries = tuple(r for r in list(_REGISTRIES) if r.sight)
    stopped, stop_failures = await _stop_registries(registries)
    revocation = Revocation(epoch, reason, tuple(sorted(r.name for r in registries)), stopped, halted,
                            halt_failures + stop_failures, (time.monotonic() - began) * 1000.0)
    log = logger.warning if revocation.failures else logger.info
    log("[Leases] sight revoked epoch=%d reason=%s registries=%s stopped=%d halted=%d failures=%s %.1fms",
        epoch, reason, ",".join(revocation.registries), stopped, halted, list(revocation.failures),
        revocation.elapsed_ms)
    return revocation


__all__ = ["Lease", "LeaseRevokedError", "Leases", "Revocation", "SIGHT", "SightPaused", "on_sight_change", "register_sight_work",
           "resume_sight", "revoke_all_sight_leases", "stop_every", "watching"]
