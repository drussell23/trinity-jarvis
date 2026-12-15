"""latest -- one look in flight, the newest change winning (an M/G/1/1 queue, preemptive).

:meth:`LatestWins.ask` runs a look; a newer ask cancels the one in flight (its asker is told
:class:`Superseded`), so the answer that comes back is always about the newest change and
freshness cannot grow however fast the screen changes. A look cancelled mid-stream has spent what
its paid seam records; the seam, not this queue, keeps that account.
"""
from __future__ import annotations

import asyncio
from typing import Awaitable, Callable, Optional, TypeVar

T = TypeVar("T")


class Superseded(Exception):
    """A newer change took this look's place."""


class LatestWins:
    def __init__(self) -> None:
        self._flight: Optional["asyncio.Task[object]"] = None
        self.preempted = 0

    @property
    def busy(self) -> bool:
        return self._flight is not None and not self._flight.done()

    async def ask(self, look: Callable[[], Awaitable[T]]) -> T:
        """*look*'s answer; :class:`Superseded` when a newer ask preempted it."""
        if self.busy:
            assert self._flight is not None
            self._flight.cancel()
            self.preempted += 1
        task: "asyncio.Task[T]" = asyncio.ensure_future(look())
        self._flight = task                                  # type: ignore[assignment]
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled() and self._flight is not task:
                raise Superseded() from None
            task.cancel()                                    # the asker itself was cancelled
            raise
        finally:
            if self._flight is task and task.done():
                self._flight = None

    async def close(self) -> None:
        """The look in flight, if any, cancelled and let go of."""
        flight, self._flight = self._flight, None
        if flight is not None and not flight.done():
            flight.cancel()
            await asyncio.gather(flight, return_exceptions=True)


__all__ = ["LatestWins", "Superseded"]
