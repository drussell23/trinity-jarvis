"""
process_exit - be told when a process ends, instead of looking at it on a timer.

The kernel starts O+V beside itself, or adopts one already running
(``core.ov_sibling``). Neither ending was noticed (audit 2026-12-01): a child
that died stayed "starting" with its memory grant held until a pressure report
happened to look, and an adopted organism that went away left JARVIS with no
O+V until the kernel restarted.

macOS says when a process ends: a kqueue ``EVFILT_PROC`` / ``NOTE_EXIT``
event, for a child or any process this user may see. The event loop waits on
the queue's descriptor and costs nothing in between. Where the system has no
kqueue, a worker thread waits on the process instead (``psutil``), bounded.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import select
from typing import Optional

logger = logging.getLogger(__name__)


async def exited(pid: object, *, timeout_s: Optional[float] = None) -> bool:
    """Wait until *pid* has ended (or never was); True then, False when
    *timeout_s* passes first. A pid that is no process id is "never was".
    NEVER raises but a cancellation."""
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return True
    if not hasattr(select, "kqueue"):
        return await _exited_by_thread(pid, timeout_s)
    loop = asyncio.get_running_loop()
    queue = select.kqueue()
    try:
        try:
            queue.control([select.kevent(pid, filter=select.KQ_FILTER_PROC,
                                         flags=select.KQ_EV_ADD | select.KQ_EV_ONESHOT,
                                         fflags=select.KQ_NOTE_EXIT)], 0, 0)
        except ProcessLookupError:
            return True        # ended before it could be watched (a zombie child too); after, the event comes
        ended = asyncio.Event()
        loop.add_reader(queue.fileno(), ended.set)
        try:
            await asyncio.wait_for(ended.wait(), timeout_s)
            return True
        except asyncio.TimeoutError:
            return False
        finally:
            loop.remove_reader(queue.fileno())
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 -- the queue failed: a thread waits instead
        logger.debug("[ProcessExit] kqueue wait failed for %s", pid, exc_info=True)
        return await _exited_by_thread(pid, timeout_s)
    finally:
        queue.close()


async def _exited_by_thread(pid: int, timeout_s: Optional[float]) -> bool:
    """Where there is no kqueue: a worker waits on the process, bounded."""
    def wait() -> bool:
        try:
            import psutil
            psutil.Process(pid).wait(timeout=timeout_s)
            return True
        except Exception as exc:  # noqa: BLE001
            return type(exc).__name__ != "TimeoutExpired"
    return await asyncio.to_thread(wait)


__all__ = ["exited"]
