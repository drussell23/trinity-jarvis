"""Where the job pool, the waiting line and a job's saved state meet.

A job no lane can pay for used to end. Now, when the ledger can name a time
the call could be paid for, it leaves its worker the way a job that yields to
the user does (:class:`WaitForBudget` is a resumable yield), and

* it stands in the one line (``budget_wait.BudgetQueue``) until then,
* its signed checkpoint says so (``fsm_checkpoint``: ``waiting``), so a
  restart finds it. There is no second store.

It ends as before when waiting cannot help (:func:`instead_of_ending`): no
opening, its own budget used up, the line full, or refused more often than
``allowance.wait.max_waits_per_job`` allows.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, replace
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from backend.core import policy_file, spend_ledger
from backend.core.ouroboros.governance import economic_admission as ea, fsm_checkpoint
from backend.core.ouroboros.governance.budget_wait import BudgetQueue, Waiting, max_waiting, max_waits_per_job
from backend.core.ouroboros.governance.preemption import OperationPreemptedError

logger = logging.getLogger("Ouroboros.BudgetDesk")

#: The checkpoint's ``resume_reason`` and the operation ledger's state.
REASON = "waiting_for_budget"
wall_clock: Callable[[], float] = time.time


class WaitForBudget(OperationPreemptedError):
    """The operation cannot be paid for now and can be at ``job.resume_at``."""

    def __init__(self, job: Waiting) -> None:
        super().__init__(job.op_id)
        self.job = job
        self.args = (f"waits for the {job.reason} limit: {job.op_id}",)


async def ledger_opening(job: Waiting, usd: float) -> Any:
    """When *job*'s call of *usd* could be paid for, under its own task's frame."""
    from backend.core import spend_pools, task_budget
    pool = spend_pools.pool_of(job.job)
    profile = pool.task_profile if pool is not None else ""
    task = spend_ledger.TaskCaps(job.job_id, *task_budget.limits(profile), scope=profile) if job.job_id and profile else None
    return await spend_ledger.opening(job.provider, job=job.job, usd=usd, task=task)


class BudgetDesk:
    """The pool's waiting jobs. *resubmit*: hands a context back to the pool;
    *resume_saved*: has the intake resume the checkpoint of an op id."""

    def __init__(self, resubmit: Any, resume_saved: Optional[Callable[[str], Awaitable[Any]]] = None) -> None:
        self._resubmit, self._resume_saved = resubmit, resume_saved
        self.queue = BudgetQueue(lambda job, usd: ledger_opening(job, usd), self._wake, clock=lambda: wall_clock(),
                                 limit=lambda: max_waiting())
        self._contexts: Dict[str, Any] = {}              # op id -> its context, for a job of this process
        self._saved: Dict[str, str] = {}                 # op id -> its checkpoint's, for one of a process before
        self._coming: Set[str] = set()                   # told to wait, not in the line yet
        self._waits: Dict[str, int] = {}                 # op id -> how often it has waited
        self._task: Optional[asyncio.Task] = None
        self._unfollow: Callable[[], None] = lambda: None

    # -- life ------------------------------------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    def start(self) -> None:
        if not self.running:
            self._unfollow = policy_file.on_change(self.queue.changed)
            self._task = asyncio.create_task(self._serve(), name="budget-desk")

    async def stop(self) -> None:
        """The line ends with the process; the checkpoints stay for the next one."""
        self._unfollow()
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def _serve(self) -> None:
        if self._resume_saved is not None and fsm_checkpoint.resume_enabled():
            await self.load()
        await self.queue.run()

    async def load(self) -> int:
        """The jobs an earlier process left waiting join the line; how many did."""
        found = fsm_checkpoint.waiting_ones(await asyncio.to_thread(fsm_checkpoint.list_pending))
        return sum(self._load(cp) for cp in found)

    def _load(self, cp: Any) -> bool:
        op_id = str((cp.trace_lineage or {}).get("origin_goal_id") or cp.op_id)     # the id it comes back with
        try:
            said = dict(cp.waiting)
            waits = int(said.pop("waits"))
            job = Waiting(**{**said, "op_id": op_id, "est_usd": float(said["est_usd"])})
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("[BudgetDesk] what op=%s waits for does not read (%s); it stays on disk", cp.op_id, exc)
            return False
        if not self.queue.add(job):
            logger.warning("[BudgetDesk] too many jobs wait; op=%s stays on disk", cp.op_id)
            return False
        self._saved[op_id], self._waits[op_id] = cp.op_id, waits
        return True

    # -- waiting ---------------------------------------------------------------------------------------------------
    def may_wait(self, op_id: str) -> bool:
        others = {job.op_id for job in self.queue.waiting()} | self._coming
        return self._waits.get(op_id, 0) < max_waits_per_job() and len(others - {op_id}) < max_waiting()

    def expect(self, op_id: str) -> None:
        self._coming.add(op_id)

    async def park(self, context: Any, job: Waiting) -> bool:
        """*context*'s job waits, and its checkpoint says so. False: the line is full.
        It is saved BEFORE it stands in the line: a job let go at once would
        otherwise leave a file behind, and run again after a restart."""
        waits = self._waits.get(job.op_id, 0) + 1
        if not await asyncio.to_thread(self._save, context, job, waits):
            logger.warning("[BudgetDesk] op=%s waits, but could not be saved: a restart would forget it", job.op_id)
        self._contexts[job.op_id], self._waits[job.op_id] = context, waits
        self._coming.discard(job.op_id)
        if self.queue.add(job):
            return True
        self.ended(job.op_id)
        await asyncio.to_thread(fsm_checkpoint.mark_resumed, job.op_id)
        return False

    @staticmethod
    def _save(context: Any, job: Waiting, waits: int) -> Optional[str]:
        cp = fsm_checkpoint.capture_from_context(context, phase="GENERATE", resume_reason=REASON)
        if cp is None:
            return None
        cp.waiting = {**asdict(job), "waits": waits}
        return fsm_checkpoint.write_checkpoint(cp)

    async def _wake(self, job: Waiting) -> None:
        context = self._contexts.get(job.op_id)
        if context is None:
            await self._wake_saved(job)
            return
        await self._resubmit(context)
        self._contexts.pop(job.op_id, None)
        await asyncio.to_thread(fsm_checkpoint.mark_resumed, job.op_id)

    async def _wake_saved(self, job: Waiting) -> None:
        saved_as = self._saved[job.op_id]
        await self._resume_saved(saved_as)
        left = await asyncio.to_thread(fsm_checkpoint.list_pending)
        if any(cp.op_id == saved_as for cp in left):
            raise RuntimeError("the intake has not taken it")
        self._saved.pop(job.op_id, None)

    async def cancel(self, op_id: str) -> bool:
        """*op_id* waits no more, here or after a restart; whether it did."""
        job = next((job for job in self.queue.waiting() if job.op_id == op_id), None)
        if job is None:
            return False
        self.queue.drop(op_id)
        await asyncio.to_thread(fsm_checkpoint.mark_resumed, self._saved.get(op_id, op_id))
        self.ended(op_id)
        await spend_ledger.withdraw(job.job_id)
        return True

    def ended(self, op_id: str) -> None:
        """The operation is over: nothing is expected of it, and a new run of it counts anew."""
        for held in (self._contexts, self._saved, self._waits):
            held.pop(op_id, None)
        self._coming.discard(op_id)
        self.queue.settled(op_id)


def _desk() -> Tuple[Optional[BudgetDesk], str]:
    """This process's desk and the pool's operation under way, or ``(None, "")``."""
    from backend.core.ouroboros.governance import live_preemption
    from backend.core.ouroboros.governance._governance_state import get_bound_bg_pool
    return getattr(get_bound_bg_pool(), "budget", None), live_preemption.current_op()


def held() -> None:
    """A call of the operation under way is held in the ledger: it is counted there now."""
    desk, op_id = _desk()
    if desk is not None and op_id:
        desk.queue.settled(op_id)


def _asked_for(op_id: str, refusals: Tuple[ea.Refusal, ...]) -> List[Waiting]:
    """A job per lane only a limit of time refused; none when something waiting cannot mend did too."""
    if any(r.verdict in (ea.TASK_BUDGET_EXHAUSTED, ea.SPEND_HALTED) for r in refusals):
        return []
    from backend.core.ouroboros.governance import metered_claude
    return [Waiting(op_id, r.task_id, r.provider, r.needed_usd, None, "", metered_claude.asked_var.get(), r.job)
            for r in refusals if r.verdict == ea.DAILY_CAP_REACHED and r.needed_usd is not None]


async def _first_to_open(jobs: List[Waiting]) -> Optional[Waiting]:
    found = [(job, await ledger_opening(job, job.est_usd)) for job in jobs]
    opens = [replace(job, resume_at=o.at, reason=o.limit) for job, o in found if o.at is not None]
    return min(opens, key=lambda job: job.resume_at, default=None)


async def instead_of_ending(exc: BaseException) -> None:
    """Called where an operation would end because no lane could be paid for:
    raises :class:`WaitForBudget` when waiting can help, else returns."""
    try:
        desk, op_id = _desk()
        if desk is None or not op_id or not desk.may_wait(op_id):
            return
        job = await _first_to_open(_asked_for(op_id, ea.refusals_of(exc)))
    except Exception as fault:  # noqa: BLE001 -- not known whether waiting helps: it ends, as before
        logger.warning("[BudgetDesk] could not tell when it can be paid for: %s: %s", type(fault).__name__, fault)
        return
    if job is not None:
        desk.expect(op_id)
        raise WaitForBudget(job)


__all__ = ["BudgetDesk", "REASON", "WaitForBudget", "held", "instead_of_ending", "ledger_opening"]
