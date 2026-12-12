"""
boot_narration - what the kernel says while it boots, never waited for by the boot.

WHY
---
2026-11-25 10:52:16: the intelligence phase finished in 13.5 s, and the boot
then awaited its own announcement -- "Core systems are up. Still starting the
rest." (``progressive_readiness`` tier listener -> ``safe_say``) -- behind the
one speech gate, held by a line whose ``afplay`` never returned. The kernel
waited there until the phase-hold hard cap killed it five minutes later. A
boot that waits for its narration makes the narration a dependency of the
boot; nothing the kernel says is.

WHAT
----
:class:`LatestWins` -- ONE slot, one worker:

* :meth:`LatestWins.offer` puts an announcement in the slot and returns at
  once (it never awaits, so it never delays the boot);
* an announcement not yet started is REPLACED by a newer one -- a burst of
  phase transitions says where the boot is now, not each step it passed
  through, and nothing piles up behind the speech gate; the one replaced is
  closed, never left un-awaited;
* the worker says each in turn; an announcement already being said is never
  cut, and a fault in one never stops the next.

What an announcement may take is bounded where it is said (the speech gate
and every step of a line: ``unified_voice_orchestrator.speech_bound_s``), so
a hung line can hold up later announcements, never the boot.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import inspect
import logging
from typing import Any, Awaitable, Callable, Optional, Tuple

logger = logging.getLogger(__name__)


def _discard(announcement: Any) -> None:
    """An announcement that will never be said: a coroutine is closed (no
    'never awaited' warning, nothing started). NEVER raises."""
    try:
        if inspect.iscoroutine(announcement):
            announcement.close()
    except Exception:  # noqa: BLE001
        pass


class LatestWins:
    """One slot of boot announcements and the worker that says them."""

    def __init__(self, *, on_worker: Optional[Callable[["asyncio.Task[Any]"], Any]] = None) -> None:
        #: (label, awaitable) waiting to be said; None when the slot is empty.
        self._pending: Optional[Tuple[str, Awaitable[Any]]] = None
        self._wake: Optional[asyncio.Event] = None
        self._worker: Optional["asyncio.Task[Any]"] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._on_worker = on_worker
        #: Announcements replaced before they were started, and said.
        self.superseded = 0
        self.said = 0
        self.failed = 0

    def offer(self, label: str, announcement: Awaitable[Any]) -> None:
        """Say *announcement* (an awaitable: a narrator's coroutine, a
        ``safe_say(...)``) when the worker is free -- unless a newer one is
        offered before it starts. Returns at once. NEVER raises: outside a
        running loop it is discarded (there is no one to say it)."""
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            _discard(announcement)
            return
        if self._loop is not loop:
            self._bind(loop)
        if self._pending is not None:
            old_label, old = self._pending
            self.superseded += 1
            logger.debug("[BootNarration] %r replaced by %r before it was said", old_label, label)
            _discard(old)
        self._pending = (str(label or ""), announcement)
        assert self._wake is not None
        self._wake.set()
        if self._worker is None or self._worker.done():
            self._worker = loop.create_task(self._run(), name="boot-narration")
            if self._on_worker is not None:
                try:
                    self._on_worker(self._worker)
                except Exception:  # noqa: BLE001 -- the caller's registry never stops a line
                    logger.debug("[BootNarration] worker not registered", exc_info=True)

    def _bind(self, loop: asyncio.AbstractEventLoop) -> None:
        """A new loop (a process runs one; tests run many): a fresh slot."""
        if self._pending is not None:
            _discard(self._pending[1])
        self._pending = None
        self._loop, self._wake, self._worker = loop, asyncio.Event(), None

    @property
    def pending(self) -> Optional[str]:
        return self._pending[0] if self._pending is not None else None

    async def _run(self) -> None:
        assert self._wake is not None
        while True:
            await self._wake.wait()
            self._wake.clear()
            item, self._pending = self._pending, None
            if item is None:
                continue
            label, announcement = item
            try:
                await announcement
                self.said += 1
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 -- a line that failed never stops the next
                self.failed += 1
                logger.debug("[BootNarration] %r not said: %r", label, exc)

    async def close(self) -> None:
        """Discard what is waiting and stop the worker. NEVER raises."""
        if self._pending is not None:
            _discard(self._pending[1])
            self._pending = None
        worker, self._worker = self._worker, None
        if worker is not None and not worker.done():
            worker.cancel()
            try:
                await worker
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass


__all__ = ["LatestWins"]
