"""
process_exit - be told when a process ends, instead of looking at it on a timer.

The kernel starts O+V beside itself, or adopts one already running
(``core.ov_sibling``). Neither ending was noticed (audit 2026-12-01): a child
that died stayed "starting" with its memory grant held until a pressure report
happened to look, and an adopted organism that went away left JARVIS with no
O+V until the kernel restarted.

The system says when a process ends, for a child or any process this user may
see, through a descriptor the event loop waits on, at no cost in between:
macOS by a kqueue (``EVFILT_PROC`` / ``NOTE_EXIT``), Linux by a pidfd. Neither
takes the exit code from the process's parent.

Where the system has neither (Windows, a Linux before 5.3) a thread waits on
the process (``psutil``). It is that wait's OWN thread, never one of the
loop's pool, and a daemon: a wait for a process that outlives this one cannot
be interrupted, and ``asyncio.run`` and the interpreter both wait for pool
threads -- a wait given up used to hold the whole shutdown until the process
it was about ended (2026-12-31, on Linux, which then had no other way here).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import select
import threading
from typing import Any, Callable, Optional, Tuple

logger = logging.getLogger(__name__)


async def exited(pid: object, *, timeout_s: Optional[float] = None) -> bool:
    """Wait until *pid* has ended (or never was); True then, False when
    *timeout_s* passes first. A pid that is no process id is "never was".
    NEVER raises but a cancellation."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return True
    loop = asyncio.get_running_loop()
    ended: "asyncio.Future[None]" = loop.create_future()
    try:
        let_go = _watch(pid, loop, ended)
    except ProcessLookupError:
        return True            # ended before it could be watched (a zombie child too); after, the event comes
    if let_go is None:
        _wait_apart(pid, timeout_s, loop, ended)
    try:
        # asyncio.wait, not wait_for: on 3.11 wait_for loses a cancellation that lands as the process ends
        return bool((await asyncio.wait([ended], timeout=timeout_s))[0])
    finally:
        if let_go is not None:
            let_go()


def _tell(ended: "asyncio.Future[None]") -> None:
    if not ended.done():
        ended.set_result(None)


def _notice(pid: int) -> Optional[Tuple[int, Callable[[], None]]]:
    """(a descriptor that is readable once *pid* has ended, what closes it), or None where the system has none.
    RAISES ProcessLookupError when it has ended already."""
    if hasattr(select, "kqueue"):
        queue = select.kqueue()
        try:
            queue.control([select.kevent(pid, filter=select.KQ_FILTER_PROC,
                                         flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                         fflags=select.KQ_NOTE_EXIT)], 0)
        except BaseException:
            queue.close()
            raise
        return queue.fileno(), queue.close
    if hasattr(os, "pidfd_open"):
        fd = os.pidfd_open(pid)
        return fd, lambda: os.close(fd)
    return None


def _watch(pid: int, loop: Any, ended: "asyncio.Future[None]") -> Optional[Callable[[], None]]:
    """Have *loop* set *ended* when the system says *pid* has; what stops that, or None when it cannot be had."""
    try:
        notice = _notice(pid)
    except ProcessLookupError:
        raise
    except Exception:  # noqa: BLE001 -- an older kernel, a sandbox, no descriptors left: a thread waits instead
        logger.debug("[ProcessExit] the system will not say when %s ends", pid, exc_info=True)
        return None
    if notice is None:
        return None
    fd, close = notice
    try:
        loop.add_reader(fd, _tell, ended)
    except Exception:  # noqa: BLE001 -- a loop that waits on no descriptors
        logger.debug("[ProcessExit] the loop cannot wait on a descriptor", exc_info=True)
        close()
        return None

    def let_go() -> None:
        loop.remove_reader(fd)
        close()
    return let_go


def _wait_apart(pid: int, timeout_s: Optional[float], loop: Any, ended: "asyncio.Future[None]") -> None:
    """A thread of this wait's own sets *ended* when *pid* has ended (module docstring)."""
    def wait() -> None:
        try:
            import psutil
            psutil.Process(pid).wait(timeout=timeout_s)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "TimeoutExpired":
                return
        try:
            loop.call_soon_threadsafe(_tell, ended)
        except RuntimeError:                               # the loop has closed: nobody waits any more
            pass
    threading.Thread(target=wait, name=f"process-exit-{pid}", daemon=True).start()


__all__ = ["exited"]
