"""What one pass of the code graph's indexer may use.

A pass is one cold index or one change scan. Its allowance is the policy's
(``oracle_cache.index``, read by ``oracle_integrity.settings``):

* **CPU.** The indexer works a slice (``slice_s``), then rests long enough
  that work is at most its share of the time: ``cpu_share_idle`` while
  nothing else is running, ``cpu_share_busy`` while an operation is (the
  idle rule; ``busy`` is asked at every slice, so the share follows the
  moment). The rest is computed from the work actually done, never a fixed
  wait.
* **Files.** A pass indexes at most ``max_files_per_pass`` files, then ends.
  What it indexed is kept (every index path checkpoints), so the next pass
  goes on from there.
* **Memory.** At ``pause_at_pressure`` or above (the shared pressure gate's
  reading), the pass ends at once. The next poll looks again: the pause
  lasts exactly as long as the pressure does.

A pass that ended early says why (:attr:`Pass.stopped`); the caller leaves
its scan marked incomplete so the next one is whole.

With no settings (the policy does not hold) a pass has no allowance of its
own, as before. NEVER raises but for a cancellation.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Optional

from backend.core.ouroboros.oracle_integrity import PRESSURE, Settings

logger = logging.getLogger(__name__)


def advisor_busy() -> bool:
    """Whether an operation is being advised right now (the signal the
    periodic index poll already yields to)."""
    try:
        from backend.core.ouroboros.governance.operation_advisor import get_advisor_busy_count
        return get_advisor_busy_count() > 0
    except Exception:  # noqa: BLE001
        return False


def rest_for(worked_s: float, share: float) -> float:
    """How long to rest after *worked_s* of work so that work is *share* of the time."""
    if worked_s <= 0 or not 0 < share < 1:
        return 0.0
    return worked_s * (1.0 - share) / share


class Pass:
    """One pass's allowance. ``await after(n)`` once per unit of work, with
    the number of files it indexed; a non-empty answer is why the pass ends."""

    def __init__(self, settings: Optional[Settings], *, busy: Callable[[], bool] = advisor_busy,
                 pressure: Optional[Callable[[], str]] = None, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], Any] = asyncio.sleep) -> None:
        self._s, self._busy, self._pressure, self._clock, self._sleep = settings, busy, pressure, clock, sleep
        self._since = clock()
        self.files = 0
        self.rested_s = 0.0
        self.stopped = ""

    def _share(self) -> float:
        try:
            busy = bool(self._busy())
        except Exception:  # noqa: BLE001
            busy = True                              # not known to be idle: the smaller share
        return self._s.cpu_share_busy if busy else self._s.cpu_share_idle

    def _pressed(self) -> str:
        """The pressure level when it is at or past the pause level, else ``""``."""
        try:
            level = str(self._pressure()) if self._pressure is not None else "ok"
        except Exception:  # noqa: BLE001
            return ""
        if level in PRESSURE and PRESSURE.index(level) >= PRESSURE.index(self._s.pause_at_pressure):
            return level
        return ""

    async def _settle(self, worked: float) -> None:
        rest = rest_for(worked, self._share())
        if rest > 0:
            await self._sleep(rest)
            self.rested_s += rest
        self._since = self._clock()

    async def after(self, indexed: int = 0) -> str:
        """Account for one unit of work (*indexed* files); rest when a slice
        is done. ``""`` to go on, else why this pass ends."""
        if self._s is None or self.stopped:
            return self.stopped
        self.files += max(0, int(indexed))
        if self.files >= self._s.max_files_per_pass:
            self.stopped = f"this pass's {self._s.max_files_per_pass} files are indexed (oracle_cache.index.max_files_per_pass)"
            return self.stopped
        worked = self._clock() - self._since
        if worked < self._s.slice_s:
            return ""
        level = self._pressed()
        if level:
            self.stopped = f"memory pressure is {level} (oracle_cache.index.pause_at_pressure: {self._s.pause_at_pressure})"
            return self.stopped
        await self._settle(worked)
        return ""
