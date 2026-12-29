"""lane_attempts -- how often a lane's attempt passes, and so how many attempts it is expected to need.

North Star design, section 2.5 (reports/2026-12-03-north-star-autonomy-and-cockpit-design.md):
a lane's cost is the EXPECTED COST TO COMPLETE, not one call's::

    ECC(lane) = sum over attempts k of P(attempt k is needed) x predicted cost of attempt k

``spend_estimate.forecast`` already predicts one call. This is the other half: the track
record P comes from. Attempt k is needed when the k-1 before it failed, so with a pass rate
p and at most n attempts the sum is ``1 + (1-p) + ... + (1-p)^(n-1)`` calls.

An ATTEMPT is one pool of candidates a lane generated, judged by the VALIDATE ladder
(``validate_runner._judged``), counted once however often the pool is judged. It passed
when any sibling did. It failed only when every sibling failed for a reason that is the
candidate's (:data:`LANE_FAULTS`): a host that could not run the test, a budget that ran
out, or a missing covering test says nothing of the lane, and is not kept.

A record is structure only: when, the model, the route and complexity, passed or not. No
code, no test name, no error text.

With too few attempts of a model kept there is no pass rate, and the asker ranks lanes by
one call, as before: no prior is invented. L2's own iterations are not counted, and the
escalation to another lane (2.3) is not built, so it has no term here.

The bounds are the policy's (``allocator.attempts``). Without them nothing is kept, said once.
"""
from __future__ import annotations

import asyncio
import logging
import time
import weakref
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Set

from backend.core import state_dirs as _sd
from backend.core.bounded_ledger import BoundedLedger

logger = logging.getLogger("Ouroboros.LaneAttempts")

SCHEMA = "lane_attempts.1"
SECTION, KEY = "allocator", "attempts"
#: Validator verdicts that are the candidate's own failure.
LANE_FAULTS = frozenset({"test", "build", "hollow_test", "duplication", "security"})

_SAID: Set[str] = set()
_PENDING: Set["asyncio.Future[Any]"] = set()
#: Pools already counted, by identity, for as long as each is alive.
_COUNTED: "weakref.WeakValueDictionary[int, Any]" = weakref.WeakValueDictionary()


def _policy() -> Optional[Dict[str, Any]]:
    """``allocator.attempts``, validated, or None (nothing is kept or predicted, said once)."""
    try:
        from backend.core import policy_file

        declared = (policy_file.section(SECTION) or {})[KEY]
        found = BoundedLedger.bounds_of(declared)
        least = declared["min_samples"]
        if isinstance(least, bool) or not isinstance(least, int) or not 1 <= least <= found["max_records"]:
            raise ValueError("min_samples is a whole number, 1 to max_records")
        return {**found, "min_samples": least}
    except Exception as exc:  # noqa: BLE001 -- no bounds: lanes are ranked by one call
        if KEY not in _SAID:
            _SAID.add(KEY)
            logger.warning("[LaneAttempts] %s.%s is absent or unsound in the policy (%r): no attempt is kept",
                           SECTION, KEY, exc)
        return None


def ledger_path() -> Path:
    return _sd.get().data_dir / "ouroboros" / "lane_attempts.json"


_LEDGER = BoundedLedger(SCHEMA, lambda: ledger_path(), _policy)


def task_class(context: Any) -> str:
    """The class an operation's calls are predicted as (``spend_estimate.class_scope``)."""
    return f"{getattr(context, 'provider_route', '') or ''}:{getattr(context, 'task_complexity', '') or ''}"


def verdict_of(validations: Sequence[Any]) -> Optional[bool]:
    """Did the attempt pass? None when what stopped it was not the lane's doing, or is not known."""
    if any(getattr(v, "passed", False) for v in validations):
        return True
    if validations and all(getattr(v, "failure_class", None) in LANE_FAULTS for v in validations):
        return False
    return None


def entry_of(context: Any, generation: Any, validations: Sequence[Any]) -> Optional[Dict[str, Any]]:
    """One judged attempt as the ledger keeps it, or None when it says nothing of a lane."""
    model, passed = str(getattr(generation, "model_id", "") or ""), verdict_of(validations)
    if not model or passed is None:
        return None
    return {"at": time.time(), "model": model, "class": task_class(context), "passed": passed}


def keep_soon(context: Any, generation: Any, validations: Sequence[Any]) -> None:
    """Keep one judged attempt from the event loop without waiting for the
    write. A pool already counted is not counted again. NEVER raises."""
    try:
        entry = entry_of(context, generation, validations)
        if entry is None or _COUNTED.get(id(generation)) is generation:
            return
        _COUNTED[id(generation)] = generation
        pending = asyncio.get_running_loop().run_in_executor(None, _LEDGER.keep, entry)
        _PENDING.add(pending)
        pending.add_done_callback(_PENDING.discard)
    except Exception:  # noqa: BLE001 -- a record that cannot be kept ends nothing
        logger.debug("[LaneAttempts] an attempt was not kept", exc_info=True)


async def settled() -> None:
    """Wait for every write begun by :func:`keep_soon` (a shutdown, a test)."""
    while _PENDING:
        await asyncio.gather(*list(_PENDING), return_exceptions=True)


def pass_rate(model: str, wanted: str, records: Sequence[Mapping[str, Any]], least: int) -> Optional[float]:
    """The share of *model*'s attempts that passed: those of the class *wanted*
    when there are *least* of them, else all of the model's; None with fewer."""
    mine = [r for r in records if r.get("model") == model]
    for found in ([r for r in mine if r.get("class") == wanted], mine):
        if len(found) >= least:
            return sum(1 for r in found if r.get("passed") is True) / len(found)
    return None


def calls_expected(rate: float, most: int) -> float:
    """How many attempts are expected, at a pass rate and at most *most* of them."""
    return sum((1.0 - rate) ** k for k in range(max(1, most)))


def _expected(model: str, wanted: str) -> Optional[float]:
    from backend.core.ouroboros.governance.test_timeout_derivation import ladder_depth

    pol = _policy()
    rate = None if pol is None else pass_rate(model, wanted, _LEDGER.records(), pol["min_samples"])
    return None if rate is None else calls_expected(rate, ladder_depth())


async def expected_attempts(models: Sequence[str], context: Any) -> List[float]:
    """The expected attempts of each of *models* on *context*'s class of
    operation: what multiplies one call's forecast. All 1.0 unless EVERY model
    has a track record -- a lane with one is never set against a lane without.
    The ledger is read off the loop. NEVER raises."""
    try:
        wanted = task_class(context)
        found = [await asyncio.to_thread(_expected, model, wanted) for model in models]
        if all(value is not None for value in found):
            return [float(value) for value in found if value is not None]
    except Exception:  # noqa: BLE001 -- no track record: one call each, as before
        logger.debug("[LaneAttempts] no expectation", exc_info=True)
    return [1.0] * len(models)


def reset_for_tests() -> None:
    _LEDGER.reset()
    _SAID.clear()
    _COUNTED.clear()


__all__ = ["KEY", "LANE_FAULTS", "SCHEMA", "SECTION", "calls_expected", "entry_of", "expected_attempts", "keep_soon",
           "ledger_path", "pass_rate", "reset_for_tests", "settled", "task_class", "verdict_of"]
