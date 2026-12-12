"""The one boundary every Python callable handed to Objective-C as a block crosses.

Why it exists
-------------
A block PyObjC hands to Cocoa (``addObserverForName_object_queue_usingBlock_``,
``...completionHandler_``, ``...resultHandler_``) is declared ``void``. When the
Python callable behind it returns a value, PyObjC raises ``ValueError: ... did
not return None, expecting void return value``. When it raises, the exception is
converted to an Objective-C exception. Either way, on a thread with no Python
frame beneath the block (an operation queue, a notification posted by the
system), that exception is uncaught: the process aborts with SIGABRT.

That is how the kernel died on 2026-12-02 at 19:24:04: plugging the Mac in
posted ``NSProcessInfoPowerStateDidChangeNotification``, the power-source
observer was ``lambda _note: self.changed()``, ``changed()`` returned the new
reading, and the whole organism went down.

What it guarantees
------------------
:func:`objc_void_callback` wraps *fn* so the block:

* always returns ``None``, whatever *fn* returns;
* never lets an exception cross into Objective-C. An ``Exception`` is logged
  and dropped. ``KeyboardInterrupt`` and ``SystemExit`` are not dropped: they are
  re-delivered to the main thread as the signal they stand for, outside any
  Objective-C frame;
* with *loop*, runs *fn* on that event loop (``call_soon_threadsafe``) instead
  of the posting thread. An awaitable *fn* returns, for example a coroutine
  function's, is scheduled as a task there, and its failure is logged. A loop
  that is closed, or closes before the call lands, is not an error;
* without *loop*, runs *fn* where Cocoa calls it. An awaitable returned there
  has no loop to run on, so it is closed and the fact logged, never left to leak.

``tests/core/test_objc_boundary.py`` refuses any block argument in ``backend/``
that is not built here.
"""
from __future__ import annotations

import asyncio
import functools
import inspect
import logging
import signal
import _thread
from typing import Any, Callable, Optional

logger = logging.getLogger("Jarvis.ObjcBoundary")

#: The signal each process-ending exception stands for, re-delivered to the main
#: thread so the process's own handlers decide, outside the Objective-C frame.
_REDELIVERED = ((KeyboardInterrupt, signal.SIGINT), (SystemExit, signal.SIGTERM))


def _redeliver(exc: BaseException, name: str) -> bool:
    """Re-deliver a process-ending exception to the main thread as its signal.
    True when *exc* is one. NEVER raises."""
    for kind, signum in _REDELIVERED:
        if isinstance(exc, kind):
            logger.warning("[ObjcBoundary] %s raised %s inside an Objective-C block: "
                           "re-delivered to the main thread as %s", name, kind.__name__,
                           signal.Signals(signum).name)
            try:
                try:
                    _thread.interrupt_main(signum)
                except TypeError:              # Python < 3.10 takes no signal: SIGINT
                    _thread.interrupt_main()
            except Exception:  # noqa: BLE001
                logger.debug("[ObjcBoundary] re-delivery failed", exc_info=True)
            return True
    return False


def _contain(exc: BaseException, name: str) -> None:
    """What the boundary does with anything *fn* raised. NEVER raises."""
    if not _redeliver(exc, name):
        logger.warning("[ObjcBoundary] %s raised inside an Objective-C block (%s: %s); "
                       "contained, the block returned nothing", name, type(exc).__name__, exc,
                       exc_info=(type(exc), exc, exc.__traceback__))


def _task_done(name: str) -> Callable[[Any], None]:
    """Report a scheduled coroutine's failure (it runs on the loop, not in Objective-C)."""
    def done(task: Any) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            _contain(exc, name)
    return done


def objc_void_callback(fn: Callable[..., Any], *, loop: Optional[asyncio.AbstractEventLoop] = None,
                       name: Optional[str] = None) -> Callable[..., None]:
    """*fn* as a block Objective-C can call safely (see the module docstring)."""
    label = name or getattr(fn, "__qualname__", None) or repr(fn)

    def invoke(*args: Any) -> None:
        """Run *fn*; schedule an awaitable it returns. On the loop when there is one."""
        try:
            result = fn(*args)
            if inspect.isawaitable(result):
                if loop is None:
                    closer = getattr(result, "close", None)
                    if callable(closer):
                        closer()
                    logger.warning("[ObjcBoundary] %s returned an awaitable but has no loop "
                                   "to run on: dropped", label)
                    return
                asyncio.ensure_future(result, loop=loop).add_done_callback(_task_done(label))
        except BaseException as exc:  # noqa: BLE001 -- nothing may cross into Objective-C
            _contain(exc, label)

    @functools.wraps(fn)
    def block(*args: Any) -> None:
        try:
            if loop is None:
                invoke(*args)
                return None
            loop.call_soon_threadsafe(invoke, *args)
        except RuntimeError:                   # the loop is closed, or closed as it was handed over
            logger.debug("[ObjcBoundary] %s: its loop is closed; nothing to run on", label)
        except BaseException as exc:  # noqa: BLE001
            _contain(exc, label)
        return None

    return block


__all__ = ["objc_void_callback"]
