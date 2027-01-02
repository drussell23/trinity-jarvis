"""finishing_money -- which job is getting closer, and so may use the finishing money.

The money is the ledger's (``core.spend_finish``: once per job, out of the owner's reserve).
Who may draw on it is decided here (operator, 2026-12-31):

* the operation under way whose LATEST try failed fewer tests than the one before it.
  Only tries whose tests ran to the end count, and a try that ran fewer tests than the one
  before says nothing about it: deleting a test is not getting closer;
* a job that repairs a failed JARVIS start (``boot_repair``), until a try of it got no closer.

A cheaper model that may do the step comes first (``metered_claude``). What an owner asked for
themselves is not the engine's own work and never draws on it.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Sequence, Tuple

logger = logging.getLogger("Ouroboros.FinishingMoney")

#: pytest's exit code for "every test ran, some failed"; any other failure was cut short.
_RAN_AND_FAILED = 1
_COUNT = re.compile(r"(\d+) (failed|passed|errors?)\b")
#: How the closing line ends: "... in 0.15s". No line a test prints of itself is taken for it.
_TOOK = re.compile(r" in \d+(\.\d+)?s\b")
_KEPT = 256


@dataclass(frozen=True)
class Tried:
    failed: int
    ran: int
    #: It failed fewer than the try before; None: there was none to compare with.
    closer: Optional[bool] = None


_tries: Dict[str, Tried] = {}                            # operation -> its latest try (bounded: the newest)


def counted(stdout: str, returncode: int) -> Optional[Tuple[int, int]]:
    """``(failed, ran)`` of a pytest run by its own closing line, or None when it did not run to its end."""
    from backend.core.ouroboros.governance.pytest_traceback import strip_ansi
    if returncode != _RAN_AND_FAILED:
        return None
    for line in reversed(strip_ansi(str(stdout or "")).splitlines()):
        found = {word.rstrip("s"): int(n) for n, word in _COUNT.findall(line)} if _TOOK.search(line) else {}
        if found:
            failed = found.get("failed", 0) + found.get("error", 0)
            return (failed, failed + found.get("passed", 0)) if failed else None
    return None


def _op() -> str:
    from backend.core.ouroboros.governance import live_preemption
    return live_preemption.current_op()


def tried(count: Optional[Tuple[int, int]]) -> None:
    """The latest try of the operation under way failed *count* = ``(failed, ran)`` tests; None: they did not run to the end."""
    op_id = _op()
    before = _tries.pop(op_id, None)
    if not op_id:
        return
    if count is None:                                    # no closer than before, and nothing to measure the next by
        _tries[op_id] = Tried(0, 0, False if before is not None else None)
    else:
        failed, ran = count
        comparable = before is not None and before.ran > 0
        _tries[op_id] = Tried(failed, ran, (ran >= before.ran and failed < before.failed) if comparable else None)
    while len(_tries) > _KEPT:
        _tries.pop(next(iter(_tries)))


def tried_candidates(results: Sequence[Any]) -> None:
    """One attempt's candidates were judged and none passed (``ValidationResult``): the best of them is the try. NEVER raises."""
    try:
        counts = [(int(r.test_failed), int(r.test_total)) for r in results
                  if getattr(r, "failure_class", None) == "test" and 0 < int(r.test_failed) <= int(r.test_total)]
        tried(min(counts, key=lambda one: (one[0], -one[1])) if counts else None)
    except Exception:  # noqa: BLE001 -- a count that cannot be read helps no job
        logger.debug("[FinishingMoney] a try was not counted", exc_info=True)
        _tries.pop(_op(), None)


async def may_use() -> bool:
    """Whether the operation under way may draw on the finishing money now. NEVER raises but CancelledError."""
    from backend.core.ouroboros.governance import boot_repair, metered_claude
    op_id, goal = _op(), metered_claude.goal_var.get()
    if not op_id or not goal or metered_claude.asked_var.get():
        return False
    latest = _tries.get(op_id)
    if latest is not None and latest.closer is not None:
        return latest.closer
    try:
        return await asyncio.to_thread(boot_repair.repairs, goal)
    except Exception:  # noqa: BLE001 -- not known: no extra
        logger.debug("[FinishingMoney] whether a start is repaired cannot be read", exc_info=True)
        return False


# -- telling the owner ---------------------------------------------------------------------------------------

_LISTENERS: Dict[object, Callable[[str], None]] = {}


def on_used(tell: Callable[[str], None]) -> Callable[[], None]:
    """Call *tell* with a line each time a job starts on the finishing money; returns how to stop."""
    mark = object()
    _LISTENERS[mark] = tell
    return lambda: _LISTENERS.pop(mark, None) and None


def used(hold: Any) -> None:
    """A call is held (``spend_ledger.Hold``): said once, when it opened its job's finishing money. NEVER raises."""
    most = float(getattr(hold, "extra_opened_usd", 0.0) or 0.0)
    if most <= 0:
        return
    op_id = _op()
    latest = _tries.get(op_id)
    why = (f"its last try failed {latest.failed} of {latest.ran} tests, fewer than the one before"
           if latest is not None and latest.closer else "it repairs a change that stopped JARVIS from starting")
    line = f"Finishing money: {op_id} may use up to ${most:.2f} more of your reserve to finish ({why}). It gets this once."
    logger.info("[FinishingMoney] %s", line)
    for tell in list(_LISTENERS.values()):
        try:
            tell(line)
        except Exception:  # noqa: BLE001 -- one listener's fault is its own
            logger.warning("[FinishingMoney] not shown", exc_info=True)


__all__ = ["Tried", "counted", "may_use", "on_used", "tried", "tried_candidates", "used"]
