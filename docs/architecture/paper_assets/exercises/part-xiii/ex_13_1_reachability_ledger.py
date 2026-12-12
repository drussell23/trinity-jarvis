"""Exercise 13.1 — the reachability ledger: registered, invoked, effective, and a failure streak (§93.12).

Reimplement ``backend/core/ouroboros/governance/reachability_ledger.py`` (jarvis 9d0399add4) without
asyncio, locks or files: the durable JSONL becomes the list ``Ledger.records``, and the clock is
injected. Fill in every body that raises NotImplementedError. Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-xiii -k ex_13_1
Use only the standard library.
"""
from __future__ import annotations

import ast
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

# The tier values (``Tier``, reachability_ledger.py:137-148).
REGISTERED = "registered"
INVOKED = "invoked"
EFFECTIVE = "effective"
FAILED = "failed"
RECOVERED = "recovered"
TIERS = (REGISTERED, INVOKED, EFFECTIVE, FAILED, RECOVERED)

# Defaults (reachability_ledger.py:87, :118-119).
DEFAULT_MAX_RECORDS = 50_000
DEFAULT_FAILING_STREAK = 3
DEFAULT_FAILURE_DETAIL_CHARS = 240


@dataclass
class CapabilityState:
    """What a capability has proven about itself (``CapabilityState``, :151-185)."""

    capability: str
    registered: int = 0
    invoked: int = 0
    effective: int = 0
    first_seen: float = 0.0
    last_invoked_at: float = 0.0
    last_effective_at: float = 0.0
    last_detail: str = ""
    failed: int = 0
    consecutive_failures: int = 0
    failing_since: float = 0.0          # 0.0 = not in a FAILING episode
    last_failure_at: float = 0.0
    last_failure: str = ""
    alarms: int = 0
    recoveries: int = 0

    @property
    def inert(self) -> bool:
        """Reached, and never changed anything: invoked > 0 and effective == 0."""
        raise NotImplementedError

    @property
    def dormant(self) -> bool:
        """Loaded, and never reached: registered > 0 and invoked == 0."""
        raise NotImplementedError

    @property
    def failing(self) -> bool:
        """In a FAILING episode: failing_since > 0."""
        raise NotImplementedError


class Effect:
    """A caller's claim that its capability changed something (``Effect``, :218-287).

    ``mark(detail)`` asserts effectiveness and sets the detail. ``fail(detail)`` records a fail-soft
    failure (an empty detail becomes ``"failed"``); ``failed`` is True once a failure is recorded.
    """

    __slots__ = ("_effective", "_detail", "_failure")

    def __init__(self) -> None:
        self._effective = False
        self._detail = ""
        self._failure = ""

    @property
    def effective(self) -> bool:
        return self._effective

    @property
    def detail(self) -> str:
        return self._detail

    @property
    def failed(self) -> bool:
        return bool(self._failure)

    @property
    def failure(self) -> str:
        return self._failure

    def mark(self, detail: str = "") -> None:
        raise NotImplementedError

    def fail(self, detail: str) -> None:
        raise NotImplementedError

    def ast_mutation(self, before: str, after: str, *, detail: str = "") -> bool:
        """Effective iff ``after`` is a structurally different program (:263-287).

        * ``after`` empty or ``before == after``: detail = ``detail or "identical text"``, return
          False, and leave ``effective`` as it was.
        * Otherwise compute the similarity of ``shadow_harness.OutputComparator`` in AST mode:
          0.0 if either side raises SyntaxError, 1.0 if the ``ast.dump`` strings are equal,
          else (length of their common prefix) / (length of the longer dump).
          ``changed = similarity < 1.0``; set ``effective = changed`` (assigned, not or-ed);
          detail = ``detail or f"ast_similarity={similarity:.3f}"``; return ``changed``.
        """
        raise NotImplementedError


class Ledger:
    """Counters plus an append-only record (``ReachabilityLedger``, :290-525).

    ``persist=False`` is the ledger with no path: counters only, ``records`` stays empty.
    Every durable line is a dict ``{"at": round(now, 3), "capability", "tier", "op_id", "detail"}``,
    plus ``"health"`` (``"first"`` or ``"alarm"``) on failure lines. A line is appended only while
    ``len(records) < max_records``; the cap is never reset.
    """

    def __init__(self, *, persist: bool = True, max_records: int = DEFAULT_MAX_RECORDS,
                 failing_streak: int = DEFAULT_FAILING_STREAK,
                 failure_detail_chars: int = DEFAULT_FAILURE_DETAIL_CHARS,
                 clock: Callable[[], float] = time.time) -> None:
        self.persist = persist
        self.max_records = max_records
        self.failing_streak = failing_streak
        self.failure_detail_chars = failure_detail_chars
        self.clock = clock
        self.records: List[Dict[str, Any]] = []
        self._states: Dict[str, CapabilityState] = {}

    def record(self, capability: str, tier: str, *, op_id: str = "", detail: str = "",
               durable: bool = True) -> CapabilityState:
        """Append one observation (:308-343) and return the capability's state.

        FAILED is ``settle(ok=False)`` and RECOVERED is ``settle(ok=True)`` (same op_id, detail).
        Otherwise read the clock once; create the state on first sight with ``first_seen = now``;
        REGISTERED adds 1 to ``registered``; INVOKED adds 1 to ``invoked`` and sets
        ``last_invoked_at``; EFFECTIVE adds 1 to ``effective`` and sets ``last_effective_at``.
        A non-empty detail becomes ``last_detail``. Append a line only when ``durable``. O(1).
        """
        raise NotImplementedError

    def settle(self, capability: str, *, ok: bool, op_id: str = "", detail: str = "") -> CapabilityState:
        """How one invocation ended (:352-405). Read the clock once; create the state if new.

        ok: if FAILING, end the episode (``failing_since = 0``, ``recoveries += 1``) and append a
        RECOVERED line whose detail is
        ``f"recovered after {streak} consecutive failures ({now - failing_since:.0f}s failing)"``;
        in every case reset ``consecutive_failures`` to 0. Nothing is appended when not FAILING.

        not ok: ``reason = (detail or "failed")[:failure_detail_chars]``; ``failed += 1``,
        ``consecutive_failures += 1``, ``last_failure_at = now``, ``last_failure = reason``. If not
        FAILING and the streak has reached ``failing_streak``: start the episode
        (``failing_since = now``, ``alarms += 1``) and append a FAILED line with health
        ``"alarm"``. Else if this is the first failure of a streak, append a FAILED line with
        health ``"first"``. Any other failure is counted, not written. O(1).
        """
        raise NotImplementedError

    def state(self, capability: str) -> CapabilityState:
        """The stored state, or a fresh ``CapabilityState(capability)`` that is NOT stored."""
        raise NotImplementedError

    def inert(self, *, min_invocations: int = 1) -> List[CapabilityState]:
        """States with invoked >= min_invocations and effective == 0, most-invoked first
        (stable for ties). O(n log n)."""
        raise NotImplementedError

    def dormant(self) -> List[CapabilityState]:
        """Dormant states, sorted by capability name."""
        raise NotImplementedError

    def failing(self) -> List[CapabilityState]:
        """FAILING states, longest-failing (smallest failing_since) first."""
        raise NotImplementedError


def track(ledger: Ledger, capability: str, body: Callable[[Effect], Any], *, op_id: str = "",
          durable: bool = True) -> Any:
    """The synchronous ``track_reachability`` (:563-608): run ``body(effect)`` and return its result.

    1. Record INVOKED on entry (with ``durable``), before the body runs.
    2. Run the body. An ``Exception`` sets ``raised = f"{type(exc).__name__}: {exc}"`` and is
       re-raised; a ``BaseException`` that is not an ``Exception`` passes through untouched.
    3. On EVERY ending: if ``effect.effective``, record EFFECTIVE with ``effect.detail`` (with
       ``durable``). Then, if ``raised`` or ``effect.failed``, settle ok=False with detail
       ``raised or effect.failure``; else, if the body completed, settle ok=True. So a body that
       ends by a BaseException and never called ``fail`` settles nothing.
    """
    raise NotImplementedError
