"""The engine stops what it is spending on when the user starts talking.

The self-development engine's spending yields to the user (``spend_pools``):
its work does not START while the user is being served. This module is the
other half -- what is ALREADY under way when the user starts:

* every operation the background pool runs is bound to its id (:func:`bound`,
  inherited by every task the operation starts);
* every paid call made for it, while in flight, is registered with how to stop
  it (:func:`inflight`, from ``metered_claude._paid``, which every engine Claude
  and DoubleWord call goes through);
* when the voice surface leaves idle and a live session is confirmed
  (``spend_pools.live_now``), the pool asks each operation that yields to stop
  (:func:`preempt`): its calls in flight stop at once -- settled at what they
  used, by the paid seam's own cut-short settlement -- and the operation
  raises ``preemption.OperationPreemptedError``, the pool's existing resumable
  yield (Slice 246): it is re-ingested with its context intact, resumes from
  its last durable phase, and waits at the start gate until the user has been
  quiet for the pool's window.

A call is stopped one of two ways, each where the call is waiting: the task
inside the call is cancelled and the cancellation, ours alone, becomes the
yield (:func:`yielded`); or a stream handed back to its reader has the yield
set on it, so the reader's next read raises it. Nothing is stopped between
calls -- no write, no test, no file -- so nothing is left half done.

Thread-safe: the voice surface notes from its own thread; the registry is
read under a lock, and every stop is scheduled on the loop that owns the call.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, Optional

logger = logging.getLogger(__name__)

#: The operation the code under way works for ("" outside one).
_op: ContextVar[str] = ContextVar("ouroboros_live_preemption_op", default="")
#: The message a stop is cancelled with: how a cancellation that is ours is told apart.
STOP_MESSAGE = "ouroboros: yielding to the user"

_lock = threading.Lock()
_inflight: Dict[str, Dict[int, "Inflight"]] = {}


@dataclass
class Inflight:
    """One paid call in flight for an operation, and how to stop it."""

    op_id: str
    loop: asyncio.AbstractEventLoop
    stop: Callable[[], Any]
    stopped: bool = False
    _id: int = field(default=0, repr=False)

    def stop_with(self, stop: Callable[[], Any]) -> None:
        """From here on, stop it this way (a stream handed back to its reader)."""
        self.stop = stop


@contextlib.contextmanager
def bound(op_id: str) -> Iterator[None]:
    """The enclosed code (and every task it starts) works for *op_id*."""
    token = _op.set(str(op_id or ""))
    try:
        yield
    finally:
        _op.reset(token)


def current_op() -> str:
    return _op.get()


def _cancel_task(task: "asyncio.Task[Any]") -> Callable[[], Any]:
    return lambda: task.cancel(STOP_MESSAGE)


@contextlib.contextmanager
def inflight(stop: Optional[Callable[[], Any]] = None) -> Iterator[Optional[Inflight]]:
    """Register the paid call the enclosed block makes, for the operation under
    way, as one that :func:`preempt` may stop; *stop* defaults to cancelling the
    task in the call. Outside an operation (or a loop): nothing is registered."""
    op_id = current_op()
    try:
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
    except RuntimeError:
        loop, task = None, None
    if not op_id or loop is None or (stop is None and task is None):
        yield None
        return
    entry = Inflight(op_id, loop, stop if stop is not None else _cancel_task(task))  # type: ignore[arg-type]
    entry._id = id(entry)
    with _lock:
        _inflight.setdefault(op_id, {})[entry._id] = entry
    try:
        yield entry
    finally:
        with _lock:
            calls = _inflight.get(op_id)
            if calls is not None:
                calls.pop(entry._id, None)
                if not calls:
                    _inflight.pop(op_id, None)


def in_flight(op_id: str) -> int:
    """How many paid calls are in flight for *op_id*."""
    with _lock:
        return len(_inflight.get(op_id, {}))


def preempt(op_id: str) -> int:
    """Stop every paid call in flight for *op_id* (each on its own loop).
    Returns how many were stopped -- none of an op that stands shielded
    (``preemption.shielded``: the owner's own work). NEVER raises."""
    from backend.core.ouroboros.governance import preemption
    if preemption.is_shielded(op_id):
        return 0
    with _lock:
        calls = list(_inflight.get(op_id, {}).values())
    stopped = 0
    for call in calls:
        if call.stopped:
            continue
        call.stopped = True
        try:
            if call.loop.is_closed():
                continue
            call.loop.call_soon_threadsafe(call.stop)
            stopped += 1
        except Exception:  # noqa: BLE001 -- a closed loop: its call ended with it
            logger.debug("[LivePreemption] a call for %s could not be stopped", op_id, exc_info=True)
    return stopped


def yielded(entry: Optional[Inflight], exc: BaseException) -> Optional[BaseException]:
    """The yield to raise in place of *exc* -- a cancellation that was this
    module's stop, and no one else's -- or None (*exc* stands)."""
    if entry is None or not entry.stopped or not isinstance(exc, asyncio.CancelledError):
        return None
    task = asyncio.current_task()
    if task is None or task.uncancel() > 0:
        return None                        # another cancellation is pending too: it wins
    from backend.core.ouroboros.governance.preemption import OperationPreemptedError
    return OperationPreemptedError(entry.op_id)


def yield_error(op_id: str) -> BaseException:
    from backend.core.ouroboros.governance.preemption import OperationPreemptedError
    return OperationPreemptedError(op_id)


def reset_for_tests() -> None:
    with _lock:
        _inflight.clear()


__all__ = ["Inflight", "STOP_MESSAGE", "bound", "current_op", "in_flight", "inflight", "preempt",
           "reset_for_tests", "yield_error", "yielded"]
