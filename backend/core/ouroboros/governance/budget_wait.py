"""Jobs that cannot be paid for now wait here, and are let go one at a time.

A job the spend ledger refuses is not over: the hour, the day or the month
opens again at a time the ledger can name (``spend_ledger.opening``). The one
queue of this process holds such jobs and lets them go in one order -- what a
person asked for first, then the longest waiting:

* **No stampede.** A job let go has not made its call yet, so what it is
  expected to cost is added to what the next in line asks for
  (:meth:`BudgetQueue.look`) until its own hold is in the ledger
  (:meth:`BudgetQueue.settled`). The ledger's own transaction stays the one
  authority on every call.
* **Nobody is overtaken.** The first in line that cannot be paid for yet stops
  the look; one that waiting can no longer help (``resume_at`` None: the owner
  must be asked) is passed over.
* **Computed, not polled.** The queue sleeps until the first opening. It looks
  again when a job arrives, a call settles or the policy file changes, and at
  least every ``longest_sleep_s``: a timer does not run while the Mac sleeps,
  so the wall clock is read again after every wait.

The queue holds no job's work: *wake* hands the job back to the pool.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import math
import time
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set

logger = logging.getLogger("Ouroboros.BudgetWait")


@dataclass(frozen=True)
class Waiting:
    op_id: str
    #: The task the ledger counts the job's calls under, and a grant is bound to.
    job_id: str
    provider: str
    est_usd: float
    #: When it can be paid for (wall time); None: never, as the limits stand.
    resume_at: Optional[float]
    reason: str
    asked_by_a_person: bool = False
    #: The ledger job its call is held under (whose pool pays).
    job: str = ""
    #: What it does, for the question to the owner.
    say: str = ""
    #: The owner said yes to it: it goes before what nobody asked for.
    approved: bool = False
    #: How often a cheaper model failed it (``cheaper_model``): kept over a restart.
    cheaper_failed: int = 0


def _rule(name: str) -> float:
    """``allowance.wait``'s amount *name*; 0 when it is not one above 0."""
    from backend.core import policy_file
    try:
        value = policy_file.section("allowance")["wait"][name]
        sound = not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(value) and value > 0
        return float(value) if sound else 0.0
    except Exception:  # noqa: BLE001 -- no rule
        return 0.0


def max_waiting() -> int:
    """How many jobs may wait; 0 without a rule that holds: none does."""
    return int(_rule("max_waiting_jobs"))


def max_waits_per_job() -> int:
    """How often one job may wait before it ends as it did without the line."""
    return int(_rule("max_waits_per_job"))


def longest_sleep_s() -> float:
    return _rule("longest_sleep_s")


def retry_s() -> float:
    return _rule("retry_s")


async def _until(event: asyncio.Event, seconds: Optional[float]) -> None:
    """*event*, or *seconds* gone by. (Not ``asyncio.wait_for``: before 3.12 it
    drops a cancellation that arrives in the turn the event is set.)"""
    timer = None if seconds is None else asyncio.get_running_loop().call_later(seconds, event.set)
    try:
        await event.wait()
    finally:
        if timer is not None:
            timer.cancel()


class BudgetQueue:
    """The jobs of this process that wait for money. Used from one loop."""

    def __init__(self, opening: Callable[[Waiting, float], Awaitable[Any]], wake: Callable[[Waiting], Awaitable[Any]], *,
                 clock: Callable[[], float] = time.time, limit: Callable[[], int] = max_waiting) -> None:
        self._opening, self._wake, self._clock, self._limit = opening, wake, clock, limit
        self._line: Dict[str, Waiting] = {}              # in order of arrival
        self._let_go: Dict[str, float] = {}              # op id -> what it is expected to hold
        self._came_back: Set[str] = set()                # put in the line since it was last let go
        self._look_again = asyncio.Event()

    def add(self, job: Waiting) -> bool:
        """*job* waits (again: in its old place, at its new estimate). False: too many do."""
        if job.op_id not in self._line and len(self._line) >= self._limit():
            return False
        self._let_go.pop(job.op_id, None)
        self._line[job.op_id] = job
        self._came_back.add(job.op_id)
        self._look_again.set()
        return True

    def drop(self, op_id: str) -> bool:
        """*op_id* waits no more (cancelled); whether it did."""
        self._came_back.discard(op_id)
        return self._line.pop(op_id, None) is not None

    def approve(self, job_id: str) -> None:
        """The owner said yes to *job_id*: look now, at it first."""
        for op_id, job in self._line.items():
            if job.job_id == job_id:
                self._line[op_id] = replace(job, approved=True)
        self._look_again.set()

    def settled(self, op_id: str) -> None:
        """*op_id*'s call is held in the ledger, or it ended: it is counted there now."""
        self._let_go.pop(op_id, None)
        self._look_again.set()

    def changed(self) -> None:
        """A limit may have changed: look now."""
        self._look_again.set()

    def holds(self, op_id: str) -> bool:
        return op_id in self._line

    def came_back(self, op_id: str) -> bool:
        """Whether *op_id* was refused again since it was let go: its place, its file and its context are the new wait's."""
        return op_id in self._came_back

    def waiting(self) -> List[Waiting]:
        """Who waits, first in line first."""
        return sorted(self._line.values(), key=lambda job: not (job.asked_by_a_person or job.approved))

    def expected(self) -> Dict[str, float]:
        """What each job let go is expected to hold, while its call is not in the ledger."""
        return dict(self._let_go)

    async def look(self) -> Optional[float]:
        """Let go every job that can be paid for now, in order. Seconds until
        the next one can be; None when only a change could help."""
        for job in self.waiting():
            try:
                found = await self._opening(job, job.est_usd)
                room = found.at is None or found.at > self._clock() or await self._room_beside(job)
            except Exception as exc:  # noqa: BLE001 -- not known: nobody goes, ask again soon
                logger.warning("[BudgetWait] the ledger could not say when op=%s can be paid for: %s", job.op_id, exc)
                return retry_s()
            job = self._line.get(job.op_id)              # as it stands now: the ledger took its time
            if job is None:
                continue                                 # cancelled meanwhile
            if found.at is not None and found.at > self._clock():
                self._line[job.op_id] = replace(job, resume_at=found.at, reason=found.limit)
                return found.at - self._clock()
            if found.at is None:
                self._line[job.op_id] = replace(job, resume_at=None, reason=found.limit)
            elif not room:
                return longest_sleep_s()                 # a settled call looks again sooner
            elif not await self._release(job):
                return retry_s()
        return None

    async def _room_beside(self, job: Waiting) -> bool:
        """Whether *job* can be paid for together with every job let go whose call is not held yet."""
        if not self._let_go:
            return True
        found = await self._opening(job, job.est_usd + math.fsum(self._let_go.values()))
        return found.at is not None and found.at <= self._clock()

    async def _release(self, job: Waiting) -> bool:
        self._let_go[job.op_id] = job.est_usd
        self._came_back.discard(job.op_id)
        try:
            await self._wake(job)
        except Exception as exc:  # noqa: BLE001 -- it keeps its place
            self._let_go.pop(job.op_id, None)
            logger.warning("[BudgetWait] op=%s could not be resumed (%s: %s); it keeps waiting", job.op_id,
                           type(exc).__name__, exc)
            return False
        if not self.came_back(job.op_id):
            self._line.pop(job.op_id, None)
        return True

    async def run(self, *, wait: Callable[[asyncio.Event, Optional[float]], Awaitable[None]] = _until,
                  looked: Optional[Callable[[], Awaitable[None]]] = None) -> None:
        """Serve the line until cancelled. *looked* is awaited after every look."""
        while True:
            self._look_again.clear()                     # before the look: a change during it is not missed
            after = await self.look()
            if looked is not None:
                await looked()
            await wait(self._look_again, None if after is None else min(after, longest_sleep_s()))


__all__ = ["BudgetQueue", "Waiting", "longest_sleep_s", "max_waiting", "max_waits_per_job", "retry_s"]
