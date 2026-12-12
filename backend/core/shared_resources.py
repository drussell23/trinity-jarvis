"""shared_resources -- what the process shares is stopped by its last holder.

WHY
---
The event bus and the offload pools belong to no single service: whichever
one needed them first started them, and nothing ever stopped them. A service
that stopped left their tasks, their socket, their threads and their worker
processes running -- and a service that stopped them itself would have
stopped them under every other user.

WHAT
----
A :class:`Shared` is one such resource behind a lease (``core.leases``):

* a service HOLDS it between its start and its stop (:class:`Holding`):
  the first hold starts it, the last one given back stops it -- and that
  stop has FINISHED when :meth:`Holding.release` returns;
* each hold is its own single-use lease, so a service that stops twice gives
  its hold back once and never takes a reader from another service;
* a hold taken while the last one is being torn down waits for that
  teardown and starts a new resource: a stop and the next start never
  overlap (the lease registry's per-key lock). A POOL is the exception by
  design: it is detached from its slot first, so whoever comes during its
  drain gets a new pool at once and never one about to be terminated;
* how long it lingers after its last holder, and how long a pool's stop may
  take, come from ``brain_selection_policy.yaml`` (``shared_resources``).

:func:`drain_pool` is the one bounded stop of a process pool: no new work,
wait for the workers, terminate what remains, kill what still remains.

:func:`off_loop` is how a blocking stop is waited for from the event loop: on
a thread of its own, never on the loop's default pool -- that pool is where
every sensor's blocking work queues, and a stop must not wait behind it.

Python 3.9+.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Generic, List, Optional, Set, Tuple, TypeVar

from multiprocessing.connection import wait as _ready

from backend.core.leases import Lease, Leases

logger = logging.getLogger(__name__)

SECTION = "shared_resources"
R = TypeVar("R")
T = TypeVar("T")
_KEY = "shared"

_said: Set[str] = set()
_said_lock = threading.Lock()


@dataclass(frozen=True)
class Bounds:
    """The policy's bounds (``shared_resources``), validated."""
    linger_s: float
    stop_timeout_s: float


def _seconds(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value or value < 0:
        raise ValueError(f"{value!r} is not a number of seconds >= 0")
    return float(value)


def parse(section: Dict[str, Any]) -> Bounds:
    """*section* as bounds. Raises ``ValueError`` naming what does not hold."""
    if not isinstance(section, dict):
        raise ValueError("the section is not a mapping")
    return Bounds(_seconds(section.get("linger_s")), _seconds(section.get("stop_timeout_s")))


def bounds() -> Optional[Bounds]:
    """The policy's bounds; None (said once) when the policy does not give them."""
    try:
        from backend.core import policy_file
        return parse(policy_file.section(SECTION))
    except Exception as exc:  # noqa: BLE001 -- an unreadable policy never fails a start or a stop
        with _said_lock:
            first = "bounds" not in _said
            _said.add("bounds")
        if first:
            logger.warning("[SharedResources] policy section %r does not hold (%s): a resource stops with its "
                           "last holder, and a pool's workers are not waited for", SECTION, exc)
        return None


def _linger_s(_key: Any) -> float:
    b = bounds()
    return b.linger_s if b is not None else 0.0


def stop_timeout_s() -> float:
    """How long a pool's stop may wait before it terminates (0: it does not wait)."""
    b = bounds()
    return b.stop_timeout_s if b is not None else 0.0


def _never_failed(_resource: Any) -> bool:
    return False


class Shared(Generic[R]):
    """One process-wide resource behind a lease (module docstring). *start*
    starts it (or adopts the running one), *stop* stops what *start* gave;
    *failed* says a running one is of no more use, so the next hold replaces
    it. *detach* (a pool): the retiring instance is taken out of its slot the
    moment its last holder lets go, and *stop* drains what was detached while
    the next user already has a new one (``Leases.detach``)."""

    def __init__(self, name: str, start: Callable[[], Awaitable[R]], stop: Callable[[Any], Awaitable[None]],
                 failed: Callable[[R], bool] = _never_failed, detach: Optional[Callable[[R], Any]] = None) -> None:
        self.name = name
        self._start = start
        self._leases: "Leases[R]" = Leases(name, start=self._begin, stop=stop, linger_s=_linger_s, failed=failed,
                                           detach=detach)

    async def _begin(self, _key: Any) -> R:
        return await self._start()

    async def take(self) -> "Lease[R]":
        """One more holder; the resource runs when this returns."""
        return await self._leases.take(_KEY)

    async def give_back(self, lease: "Lease[R]") -> None:
        """One holder fewer; when it was the last, the resource HAS stopped when this returns."""
        await self._leases.give_back(lease)

    def running(self) -> Optional[R]:
        """The running resource, without starting one."""
        return self._leases.held.get(_KEY)

    def holders(self) -> int:
        return self._leases.readers().get(_KEY, 0)

    async def stop_now(self) -> None:
        """Stopped now, whoever holds it (process shutdown). Leases still held are harmless later."""
        await self._leases.stop_all()

    def reset_for_tests(self) -> None:
        self._leases.reset_for_tests()


class Holding:
    """What ONE service holds. :meth:`take` each resource it uses at its
    start; :meth:`release` at its stop gives them back in the order they were
    taken, each exactly once however often it is called."""

    def __init__(self) -> None:
        self._held: List[Tuple[Shared[Any], Lease[Any]]] = []

    async def take(self, shared: "Shared[R]") -> R:
        lease = await shared.take()
        self._held.append((shared, lease))
        return lease.resource

    def names(self) -> Tuple[str, ...]:
        return tuple(shared.name for shared, _ in self._held)

    async def release(self) -> None:
        held, self._held = self._held, []
        for shared, lease in held:
            try:
                await shared.give_back(lease)
            except Exception:  # noqa: BLE001 -- one that fails to stop never keeps the rest held
                logger.warning("[SharedResources] giving back %s failed", shared.name, exc_info=True)


# -- a blocking stop, waited for from the event loop -------------------------------------------------------

def _settle(done: "asyncio.Future[Any]", result: Any, error: Optional[BaseException]) -> None:
    """On the loop: hand the work's outcome to whoever waits -- unless they
    stopped waiting, and then there is nobody to hand it to."""
    if done.done():
        return
    if error is not None:
        done.set_exception(error)
    else:
        done.set_result(result)


def _run_and_tell(loop: asyncio.AbstractEventLoop, done: "asyncio.Future[Any]",
                  work: Callable[..., Any], args: Tuple[Any, ...]) -> None:
    """On the thread: run the work, then tell the loop how it went."""
    result: Any = None
    error: Optional[BaseException] = None
    try:
        result = work(*args)
    except Exception as exc:  # noqa: BLE001 -- raised to the one who waits, not lost on a thread
        error = exc
    except BaseException as exc:  # noqa: BLE001 -- an exit asked for on a thread must not end the LOOP
        error = RuntimeError(f"the work ended with {exc!r}")
        error.__cause__ = exc
    try:
        loop.call_soon_threadsafe(_settle, done, result, error)
    except RuntimeError:
        pass                        # the loop closed while the work ran: nobody waits any more


async def off_loop(work: Callable[..., T], *args: Any) -> T:
    """Run blocking *work* on a thread of its OWN and wait for it.

    Not ``asyncio.to_thread``: that queues on the loop's default pool, behind
    whatever blocking work every sensor has put there (the 12x slowdown
    ``operation_advisor`` records), so a stop would wait for the very load it
    is there to end. The thread is named for the work and has ENDED when this
    returns. A wait that is cancelled stops waiting; the work, which cannot
    be interrupted, runs to its own bound on its thread and its outcome is
    dropped. Whatever *work* raises is raised here -- an exit it asks for
    (``SystemExit``, ``KeyboardInterrupt``) as a ``RuntimeError`` caused by
    it: raised as itself through the loop it would end the loop, and
    swallowed it would leave this wait without an end."""
    loop = asyncio.get_running_loop()
    done: "asyncio.Future[T]" = loop.create_future()
    thread = threading.Thread(target=_run_and_tell, args=(loop, done, work, args), daemon=True,
                              name=f"shared-stop-{getattr(work, '__name__', 'work')}")
    thread.start()
    try:
        return await done
    finally:
        if done.done() and not done.cancelled():
            thread.join()           # it has told the loop: all that is left of it is its return


# -- the one bounded stop of a process pool ----------------------------------------------------------------

def _alive(part: Any) -> bool:
    """Whether a worker process or a thread still runs. A process is asked
    through its SENTINEL, which is readable once it has exited whoever reaped
    it: ``is_alive()`` reaps, and the pool's own manager thread reaps the
    same workers -- the loser of that race reads a dead worker as alive."""
    try:
        sentinel = getattr(part, "sentinel", None)
        if sentinel is not None:
            return not _ready([sentinel], 0)
        return bool(part.is_alive())
    except Exception:  # noqa: BLE001 -- a torn-down handle may throw: it is not running
        return False


def _each(procs: List[Any], act: str) -> None:
    for proc in procs:
        try:
            getattr(proc, act)()
        except Exception:  # noqa: BLE001 -- already gone
            pass


def _join_until(parts: List[Any], deadline: float) -> None:
    for part in parts:
        try:
            part.join(timeout=max(0.0, deadline - time.monotonic()))
        except Exception:  # noqa: BLE001 -- never started, or already reaped
            pass


def _shut(pool: Any, drop_queued: bool) -> None:
    try:
        pool.shutdown(wait=False, cancel_futures=drop_queued)
    except Exception:  # noqa: BLE001 -- already shut, or broken: its workers are still joined below
        logger.debug("[SharedResources] pool shutdown raised", exc_info=True)


def drain_pool(pool: Any, deadline_s: float, *, drop_queued: bool = False) -> str:
    """Stop *pool* (a ``ProcessPoolExecutor``) and leave none of its workers
    or threads behind: no new work; wait *deadline_s* for the workers to
    finish what they were given (*drop_queued*: only what already runs);
    ``terminate`` those still alive and wait once more; ``kill`` the rest.
    ``"graceful"`` or ``"escalated"``. Blocking: from the event loop, wait for it with :func:`off_loop`.
    NEVER raises."""
    procs = list((getattr(pool, "_processes", None) or {}).values())    # shutdown() forgets them: read first
    manager = getattr(pool, "_executor_manager_thread", None)
    _shut(pool, drop_queued)
    _join_until(procs, time.monotonic() + deadline_s)
    stuck = [proc for proc in procs if _alive(proc)]
    if stuck:
        _each(stuck, "terminate")
        _join_until(stuck, time.monotonic() + deadline_s)
        _each([proc for proc in stuck if _alive(proc)], "kill")
    # A kill cannot be refused, only not yet carried out, and the pool's
    # manager thread ends once its workers have: both waits are the policy's
    # bound even when the caller gave the workers no time at all.
    _join_until(stuck + ([manager] if manager is not None else []),
                time.monotonic() + max(deadline_s, stop_timeout_s()))
    return "escalated" if stuck else "graceful"


def drain_threads(pool: Any, deadline_s: float) -> str:
    """Stop *pool* (a ``ThreadPoolExecutor``): no new work, and wait
    *deadline_s* for its threads to finish what they were given. A thread
    cannot be killed: one still running then is said, and ``"stuck"`` is
    returned (else ``"graceful"``). Blocking: from the event loop, wait for it with :func:`off_loop`.
    NEVER raises."""
    threads = list(getattr(pool, "_threads", None) or ())
    _shut(pool, False)
    _join_until(threads, time.monotonic() + deadline_s)
    stuck = [thread.name for thread in threads if _alive(thread)]
    if stuck:
        logger.warning("[SharedResources] %d thread(s) still run %.1fs after their pool was stopped: %s",
                       len(stuck), deadline_s, ", ".join(sorted(stuck)))
    return "stuck" if stuck else "graceful"


def reset_for_tests() -> None:
    with _said_lock:
        _said.clear()


__all__ = ["Bounds", "Holding", "Shared", "bounds", "drain_pool", "drain_threads", "parse", "reset_for_tests",
           "stop_timeout_s"]
