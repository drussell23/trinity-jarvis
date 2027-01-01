"""One task's own spending limits, shared by everything the task starts.

A task (one command's goal) can make many cloud calls -- a planner, a step
executor, a vision loop, each retrying. Besides each provider's daily cap
(``spend_ledger``), the task has limits of its own, from ``task_budget`` in
the policy file:

* ``task_soft_cap_usd`` -- past it (or on its last cloud call allowed) the
  task CONSERVES: a job with a cheaper qualified model in the policy
  (``conserve:``) uses it, and the loops are told to finish;
* ``task_hard_cap_usd`` -- a call that would pass it is refused
  (``task_budget_exhausted``) and nothing is sent;
* ``max_cloud_calls`` -- the most paid calls the task may make.

The task's scope (:func:`task_scope`) is a context variable holding ONE
object: a child ``asyncio`` task forked inside it inherits the same object,
so every fork draws from one pool. The pool itself is counted in the shared
ledger, in the same transaction as the daily cap: no two forks can both pass
the last dollar.

A JOB INSIDE A TASK IS A FRAME OF ITS OWN
-----------------------------------------
A job that names a profile inside a running task (a look at the screen,
``screen_question``: three calls) opens a CHILD frame: its own limits, linked
to the task's. A call made in it counts against the child AND every frame
above it, all in the ledger's one transaction, so what it may spend is the
least that any frame in the chain has left -- min(child, parent, ...) -- and a
profile can never widen the task. Leaving the job is leaving its frame: the
task's own limits were never touched, so nothing has to be restored and two
jobs running side by side cannot race over a shared limit. 2026-11-25 22:26: a
screen look NARROWED the whole voice turn from 40 calls to 3, for good; the
turn had made 9, so every later call was refused ("9 cloud calls, its limit")
and the summary was never asked for.
"""
from __future__ import annotations

import contextvars
import logging
import threading
import uuid
from contextlib import contextmanager
from typing import Iterator, Optional, Sequence

logger = logging.getLogger("JARVIS.TaskBudget")


class TaskBudget:
    """One frame of a task: its id, its limits (never changed once made), the
    frame it runs inside (None: the task itself), and whether it conserves."""

    def __init__(self, task_id: str, soft_usd: float, hard_usd: float, max_calls: int, *,
                 parent: Optional["TaskBudget"] = None, scope: str = "", finishing: bool = False) -> None:
        from backend.core.spend_ledger import TaskCaps

        self.parent = parent
        self.caps = TaskCaps(task_id, soft_usd, hard_usd, max_calls, scope=scope,
                             parent=parent.caps if parent is not None else None, finishing=finishing)
        self._lock = threading.Lock()
        self._conserving = False
        #: app (casefolded) -> the causal ledger of the task's work in it
        #: (``direct_dispatch.ledger_for``): every run of the hands and the
        #: agent by sight in this command shares it, and it ends with the task
        #: -- one dict for every frame of the task.
        self.ledgers: dict = parent.ledgers if parent is not None else {}

    @property
    def task_id(self) -> str:
        return self.caps.task_id

    @property
    def scope(self) -> str:
        return self.caps.scope

    def frames(self) -> Iterator["TaskBudget"]:
        """This frame, then each frame it runs inside, out to the task."""
        frame: Optional[TaskBudget] = self
        while frame is not None:
            yield frame
            frame = frame.parent

    @property
    def conserving(self) -> bool:
        """This frame, or any frame it runs inside, is conserving."""
        for frame in self.frames():
            with frame._lock:
                if frame._conserving:
                    return True
        return False

    def conserve(self, scopes: Optional[Sequence[str]] = None) -> None:
        """Conserve from now on: this frame, or -- given the ledger's word on
        which frames reached their soft cap or last call (*scopes*, ids) --
        exactly those frames of this chain."""
        for frame in self.frames():
            if scopes is not None and frame.task_id not in scopes:
                continue
            with frame._lock:
                if not frame._conserving:
                    logger.info("[TaskBudget] %s is past its soft cap or its last call: conserving",
                                frame.caps.describe())
                frame._conserving = True
            if scopes is None:
                return


_current: "contextvars.ContextVar[Optional[TaskBudget]]" = contextvars.ContextVar("task_budget", default=None)


def limits(profile: Optional[str] = None) -> tuple:
    """``(soft_usd, hard_usd, max_calls)`` from the policy's ``task_budget``:
    its defaults, or *profile*'s (``task_budget.profiles``; a key a profile
    leaves out is the default's). Missing or malformed: raised, never
    silently unlimited; an unknown profile is the defaults."""
    try:
        from backend.core import policy_file

        section = policy_file.section("task_budget")          # parsed once per change, never per task
        if profile:
            section.update((section.get("profiles") or {}).get(profile) or {})
        soft, hard = float(section["task_soft_cap_usd"]), float(section["task_hard_cap_usd"])
        calls = int(section["max_cloud_calls"])
        if not (0 <= soft <= hard) or calls < 1:
            raise ValueError("soft <= hard and at least one call")
        return soft, hard, calls
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"task_budget in the policy file is missing or malformed: {exc}") from exc


@contextmanager
def task_scope(task_id: Optional[str] = None, profile: Optional[str] = None, *, finishing: bool = False) -> Iterator[TaskBudget]:
    """The task's budget. Inside a running task: that task (a step of it),
    or -- when a job names *profile* -- a child frame with the profile's
    limits, linked to it, for as long as the job runs. Outside any task: a
    new one with the policy's limits (*profile*'s, when named), which may draw on
    its finishing money when *finishing* (``spend_finish``). Everything started
    inside sees it."""
    existing = _current.get()
    if existing is not None and not profile:
        yield existing
        return
    soft, hard, calls = limits(profile)
    if existing is not None:
        budget = TaskBudget(f"{existing.task_id}/{profile}.{uuid.uuid4().hex[:8]}", soft, hard, calls,
                            parent=existing, scope=str(profile))
    else:
        budget = TaskBudget(task_id or uuid.uuid4().hex, soft, hard, calls, scope=str(profile or ""), finishing=finishing)
    reset = _current.set(budget)
    try:
        yield budget
    finally:
        _current.reset(reset)


@contextmanager
def frame_scope(budget: TaskBudget) -> Iterator[TaskBudget]:
    """Run inside *budget*, a frame its owner made itself -- one whose id is
    chosen, so that work done in several processes draws from the same frame
    in the ledger (a benchmark's baseline: ``scripts/benchmarks/sight/budget``).
    Everything started inside sees it; the frame before is back after."""
    reset = _current.set(budget)
    try:
        yield budget
    finally:
        _current.reset(reset)


def current() -> Optional[TaskBudget]:
    return _current.get()


__all__ = ["TaskBudget", "current", "frame_scope", "limits", "task_scope"]
