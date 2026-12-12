"""budget -- what the benchmark's paid calls may spend, and not a cent more.

Operator lock, 2026-12-11: **$1.50 for one level 3 run, $5.00 for the whole
baseline**; a run stops with ``outcome: capped`` BEFORE either would be
passed, however many requests are in flight.

Nothing here counts money. The limits are the policy's
(``task_budget.profiles.sight_bench_run`` / ``sight_bench_baseline``, the
``sight_benchmark`` spend pool), and the counting is the shared spend
ledger's (``backend.core.spend_ledger``): every paid call is reserved at the
most it can cost before it leaves, in one SQLite transaction that also
checks every frame the call runs inside -- so of N calls reserved at the
same instant, exactly as many pass as fit, in this process or any other.

* The **baseline** is one frame whose id is the policy's
  ``sight_bench.baseline``: every run of that baseline, today or next week,
  in whatever process, draws from the one $5.00.
* A **run** is a frame inside it: its own $1.50.

A call that does not fit raises :class:`Capped` and nothing is sent; the run
ends ``capped``.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator, Optional

from . import settings
from .settings import Refused

JOB = "sight_bench"
RUN_PROFILE, BASELINE_PROFILE = "sight_bench_run", "sight_bench_baseline"


class Capped(Refused):
    """A paid call would pass the run's cap, the baseline's, or the day's. Nothing was sent."""


def baseline_frame(name: Optional[str] = None) -> Any:
    """The baseline's frame: the same id, so the same pool in the ledger, wherever it is made."""
    from backend.core import task_budget

    soft, hard, calls = task_budget.limits(BASELINE_PROFILE)
    named = name or str(settings.get("baseline"))
    return task_budget.TaskBudget(f"{JOB}.baseline.{named}", soft, hard, calls, scope=BASELINE_PROFILE)


def run_frame(run_id: str, baseline: Optional[Any] = None) -> Any:
    """One run's frame, inside its baseline's."""
    from backend.core import task_budget

    parent = baseline if baseline is not None else baseline_frame()
    soft, hard, calls = task_budget.limits(RUN_PROFILE)
    return task_budget.TaskBudget(f"{parent.task_id}/{RUN_PROFILE}.{run_id}", soft, hard, calls, parent=parent,
                                  scope=RUN_PROFILE)


@contextmanager
def run_scope(run_id: str) -> Iterator[Any]:
    """Everything started inside spends from this run's frame (and its baseline's)."""
    from backend.core import task_budget

    with task_budget.frame_scope(run_frame(run_id)) as frame:
        yield frame


async def reserve(frame: Any, provider: str, model: str, usd: float) -> Any:
    """Hold the most a call can cost, or raise :class:`Capped` (nothing may then be sent).
    The hold is settled at what the call really cost (``spend_ledger.settle``) or released."""
    from backend.core import spend_ledger

    try:
        return await spend_ledger.reserve(provider, model, job=JOB, usd=usd, task=frame.caps)
    except spend_ledger.BudgetExhausted as exc:
        raise Capped(str(exc)) from exc
