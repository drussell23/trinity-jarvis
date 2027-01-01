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

After every look at the line the owner is asked about the jobs still in it
that a yes would pay for (:meth:`BudgetDesk.ask_owner`, ``core.spend_ask``);
:func:`answer` carries the answer out.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, replace
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from backend.core import policy_file, spend_ask, spend_ledger
from backend.core.ouroboros.governance import cheaper_model, economic_admission as ea, fsm_checkpoint
from backend.core.ouroboros.governance.budget_wait import BudgetQueue, Waiting, max_waiting, max_waits_per_job
from backend.core.ouroboros.governance.preemption import OperationPreemptedError

logger = logging.getLogger("Ouroboros.BudgetDesk")

#: The checkpoint's ``resume_reason`` and the operation ledger's state.
REASON = "waiting_for_budget"
wall_clock: Callable[[], float] = time.time


class WaitForBudget(OperationPreemptedError):
    """The operation cannot be paid for now and can be at ``job.resume_at``."""

    phase = "WAITING_FOR_BUDGET"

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
        self._saved: Dict[str, Any] = {}                 # op id -> its checkpoint, for one of a process before
        self._jobs: Dict[str, str] = {}                  # op id -> the job a yes to it is bound to
        self._coming: Set[str] = set()                   # told to wait, not in the line yet
        self._waits: Dict[str, int] = {}                 # op id -> how often it has waited
        #: Held from a job's save to its place in the line, and while the file of one let go is removed:
        #: the file on disk is always the one of its latest wait.
        self._files = asyncio.Lock()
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
        await self._settle_old_questions()
        await self.queue.run(looked=self.ask_owner)

    async def load(self) -> int:
        """The jobs an earlier process left waiting join the line; how many did."""
        found = fsm_checkpoint.waiting_ones(await asyncio.to_thread(fsm_checkpoint.list_pending))
        dropped = {ask.job_id: ask.answered_at for ask in await spend_ledger.asks(spend_ask.DROPPED)}
        loaded = 0
        for cp in found:
            if dropped.get(str(cp.waiting.get("job_id")), 0.0) > cp.created_at:     # the process ended while it was dropped
                await asyncio.to_thread(fsm_checkpoint.mark_resumed, cp.op_id)
                continue
            loaded += self._load(cp)
        return loaded

    async def _settle_old_questions(self) -> None:
        """What an earlier process asked: a yes still counts; a question about a job that no longer waits expires."""
        try:
            for ask in await spend_ledger.asks(spend_ask.APPROVED):
                self.queue.approve(ask.job_id)
            here = {job.job_id for job in self.queue.waiting()}
            for ask in await spend_ledger.asks(spend_ask.PENDING, spend_ask.WAITING):
                if ask.job_id not in here:
                    await spend_ledger.unask(ask.job_id)
        except Exception as exc:  # noqa: BLE001 -- the line is served all the same
            logger.warning("[BudgetDesk] the questions of before were not read (%s: %s)", type(exc).__name__, exc)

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
        self._saved[op_id], self._waits[op_id], self._jobs[op_id] = cp, waits, job.job_id
        cheaper_model.halt(op_id, job.cheaper_failed)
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
        job = replace(job, say=" ".join(str(getattr(context, "description", "") or "").split()))
        async with self._files:
            if not await asyncio.to_thread(self._save, context, job, waits):
                logger.warning("[BudgetDesk] op=%s waits, but could not be saved: a restart would forget it", job.op_id)
            self._contexts[job.op_id], self._waits[job.op_id], self._jobs[job.op_id] = context, waits, job.job_id
            self._coming.discard(job.op_id)
            if self.queue.add(job):
                return True
        await self.over(job.op_id)
        await asyncio.to_thread(fsm_checkpoint.mark_resumed, job.op_id)
        await ended_waiting(context, job.op_id, "too_many_jobs_wait")
        return False

    @staticmethod
    def _save(context: Any, job: Waiting, waits: int) -> Optional[str]:
        cp = fsm_checkpoint.capture_from_context(context, phase="GENERATE", resume_reason=REASON)
        if cp is None:
            return None
        cp.waiting = {**asdict(job), "waits": waits}
        return fsm_checkpoint.write_checkpoint(cp)

    async def _wake(self, job: Waiting) -> None:
        await spend_ledger.unask(job.job_id)             # it goes on: from here on no answer can drop it
        if not self.queue.holds(job.op_id):
            return                                       # dropped a moment before
        context = self._contexts.get(job.op_id)
        if context is None:
            await self._wake_saved(job)
            return
        await self._resubmit(context)
        async with self._files:
            if not self.queue.came_back(job.op_id):      # else both are its new wait's
                self._contexts.pop(job.op_id, None)
                await asyncio.to_thread(fsm_checkpoint.mark_resumed, job.op_id)

    async def _wake_saved(self, job: Waiting) -> None:
        saved_as = self._saved[job.op_id].op_id
        await self._resume_saved(saved_as)
        async with self._files:
            left = await asyncio.to_thread(fsm_checkpoint.list_pending)
            if any(cp.op_id == saved_as for cp in left) and not self.queue.came_back(job.op_id):
                raise RuntimeError("the intake has not taken it")
        self._saved.pop(job.op_id, None)

    async def cancel(self, op_id: str) -> bool:
        """*op_id* waits no more, here or after a restart; whether it did."""
        job = next((job for job in self.queue.waiting() if job.op_id == op_id), None)
        if job is None:
            return False
        self.queue.drop(op_id)
        saved, context = self._saved.get(op_id), self._contexts.get(op_id)
        await asyncio.to_thread(fsm_checkpoint.mark_resumed, saved.op_id if saved is not None else op_id)
        await self.over(op_id)
        await ended_waiting(context or saved, op_id, "cancelled_while_waiting_for_budget")
        return True

    async def over(self, op_id: str) -> None:
        """:meth:`ended`, and the yes or the question its job had goes with it."""
        job_id = self._jobs.pop(op_id, "")
        self.ended(op_id)
        cheaper_model.forget(op_id)
        if job_id:
            try:
                await spend_ledger.withdraw(job_id)
                await spend_ledger.unask(job_id)
            except Exception as exc:  # noqa: BLE001 -- the grant ends by its own time
                logger.warning("[BudgetDesk] the yes to %s was not ended (%s: %s)", job_id, type(exc).__name__, exc)

    # -- the owner -------------------------------------------------------------------------------------------------
    async def ask_owner(self) -> None:
        """Ask about each job still in the line that a yes would pay for, and tell who listens. NEVER raises."""
        for job in self.queue.waiting():
            if job.asked_by_a_person:
                continue
            try:
                asked = await spend_ledger.ask(spend_ask.Ask(0, job.job_id, job.say, job.est_usd, job.resume_at))
            except Exception as exc:  # noqa: BLE001 -- it waits, unasked
                logger.warning("[BudgetDesk] the owner was not asked about op=%s (%s: %s)", job.op_id, type(exc).__name__, exc)
                return
            if asked is not None:
                logger.info("[BudgetDesk] budget question #%d asked about op=%s", asked.ask_id, job.op_id)
                _tell(asked)

    def ended(self, op_id: str) -> None:
        """The operation is over: nothing is expected of it, and a new run of it counts anew."""
        for held in (self._contexts, self._saved, self._waits):
            held.pop(op_id, None)
        self._coming.discard(op_id)
        self.queue.settled(op_id)


async def ended_waiting(held: Any, op_id: str, reason: str) -> None:
    """The operation ends without running again: said in the cockpit, and its
    goal is let go. *held*: its context, or the checkpoint of an earlier process."""
    from backend.core.ouroboros.governance import goal_reconciliation_ledger as goals, op_events
    from backend.core.ouroboros.governance.op_context import OperationPhase
    if hasattr(held, "advance"):
        op_events.ended(held.advance(OperationPhase.CANCELLED, terminal_reason_code=reason))
    goal_id, _ = goals.binding_from_evidence(getattr(held, "intake_evidence_json", "") or "")
    if goal_id:
        await goals.record_terminal(goal_id=goal_id, op_id=op_id, outcome=f"CANCELLED:{reason}")


#: Who hears of a new question (the cockpit).
_LISTENERS: Dict[object, Callable[[Any], None]] = {}


def on_question(tell: Callable[[Any], None]) -> Callable[[], None]:
    """Call *tell* with each new ``spend_ask.Ask``; returns how to stop."""
    mark = object()
    _LISTENERS[mark] = tell

    def stop() -> None:
        _LISTENERS.pop(mark, None)
    return stop


def _tell(ask: Any) -> None:
    for tell in list(_LISTENERS.values()):
        try:
            tell(ask)
        except Exception:  # noqa: BLE001 -- one listener's fault is its own
            logger.warning("[BudgetDesk] a question was not shown", exc_info=True)


async def answer(ask_id: int, to: str) -> Any:
    """The owner's answer, carried out: as ``spend_ledger.answer`` gives it.
    Raises ``RuntimeError`` when no job pool runs here to carry it out."""
    from backend.core.ouroboros.governance._governance_state import get_bound_bg_pool
    pool = get_bound_bg_pool()
    if getattr(pool, "budget", None) is None:
        raise RuntimeError("no jobs run in this process")
    ask, moved, grant = await spend_ledger.answer(ask_id, to)
    if moved and to == spend_ask.APPROVED:
        pool.budget.queue.approve(ask.job_id)
    elif moved and to == spend_ask.DROPPED:
        await pool.drop_waiting(ask.job_id)
    if moved:
        pool.budget.queue.changed()                      # one fewer stands: the next may be asked about
    return ask, moved, grant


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
    failed = cheaper_model.failures(op_id)
    return [Waiting(op_id, r.task_id, r.provider, r.needed_usd, None, "", metered_claude.asked_var.get(), r.job, cheaper_failed=failed)
            for r in refusals if r.verdict == ea.DAILY_CAP_REACHED and r.needed_usd is not None]


async def _first_to_open(jobs: List[Waiting]) -> Optional[Waiting]:
    found = [(job, await ledger_opening(job, job.est_usd)) for job in jobs]
    opens = [replace(job, resume_at=o.at, reason=o.limit) for job, o in found if o.at is not None]
    if opens:
        return min(opens, key=lambda job: job.resume_at)
    for job, o in found:                                 # waiting never helps; the owner's yes would
        if not job.asked_by_a_person and await spend_ledger.yes_would_pay(job.job_id, job.est_usd):
            return replace(job, resume_at=None, reason=o.limit)
    return None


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


__all__ = ["BudgetDesk", "REASON", "WaitForBudget", "answer", "ended_waiting", "held", "instead_of_ending", "ledger_opening", "on_question"]
