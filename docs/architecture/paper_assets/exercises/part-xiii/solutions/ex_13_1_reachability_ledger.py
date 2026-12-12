"""Reference solution for Exercise 13.1."""
from __future__ import annotations

import ast
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional

REGISTERED = "registered"
INVOKED = "invoked"
EFFECTIVE = "effective"
FAILED = "failed"
RECOVERED = "recovered"
TIERS = (REGISTERED, INVOKED, EFFECTIVE, FAILED, RECOVERED)

DEFAULT_MAX_RECORDS = 50_000
DEFAULT_FAILING_STREAK = 3
DEFAULT_FAILURE_DETAIL_CHARS = 240


@dataclass
class CapabilityState:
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
    failing_since: float = 0.0
    last_failure_at: float = 0.0
    last_failure: str = ""
    alarms: int = 0
    recoveries: int = 0

    @property
    def inert(self) -> bool:
        return self.invoked > 0 and self.effective == 0

    @property
    def dormant(self) -> bool:
        return self.registered > 0 and self.invoked == 0

    @property
    def failing(self) -> bool:
        return self.failing_since > 0.0


def _ast_similarity(before: str, after: str) -> float:
    """OutputComparator's AST mode: 0.0 if either side fails to parse, 1.0 for equal dumps,
    else the common-prefix length of the dumps over the longer dump."""
    try:
        a = ast.dump(ast.parse(before))
    except SyntaxError:
        return 0.0
    try:
        b = ast.dump(ast.parse(after))
    except SyntaxError:
        return 0.0
    if a == b:
        return 1.0
    longest = max(len(a), len(b))
    if longest == 0:
        return 1.0
    common = 0
    for x, y in zip(a, b):
        if x != y:
            break
        common += 1
    return common / longest


class Effect:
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
        self._effective = True
        self._detail = detail

    def fail(self, detail: str) -> None:
        self._failure = detail or "failed"

    def ast_mutation(self, before: str, after: str, *, detail: str = "") -> bool:
        if not after or before == after:
            self._detail = detail or "identical text"
            return False
        score = _ast_similarity(before, after)
        changed = score < 1.0
        self._effective = changed       # note: assigned, so a later identical edit un-marks
        self._detail = detail or f"ast_similarity={score:.3f}"
        return changed


class Ledger:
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

    # -- writing -------------------------------------------------------
    def _state_for(self, capability: str, now: float) -> CapabilityState:
        st = self._states.get(capability)
        if st is None:
            st = CapabilityState(capability=capability, first_seen=now)
            self._states[capability] = st
        return st

    def _append(self, capability: str, tier: str, op_id: str, detail: str, at: float,
                health: str = "") -> None:
        # The cap counts every line this ledger ever wrote and is never reset: once it is
        # reached nothing more is written, failures and alarms included (Exercise 13.2).
        if not self.persist or len(self.records) >= self.max_records:
            return
        rec = {"at": round(at, 3), "capability": capability, "tier": tier,
               "op_id": op_id, "detail": detail}
        if health:
            rec["health"] = health
        self.records.append(rec)

    def record(self, capability: str, tier: str, *, op_id: str = "", detail: str = "",
               durable: bool = True) -> CapabilityState:
        if tier == FAILED:
            return self.settle(capability, ok=False, op_id=op_id, detail=detail)
        if tier == RECOVERED:
            return self.settle(capability, ok=True, op_id=op_id, detail=detail)
        now = self.clock()
        st = self._state_for(capability, now)
        if tier == REGISTERED:
            st.registered += 1
        elif tier == INVOKED:
            st.invoked += 1
            st.last_invoked_at = now
        else:
            st.effective += 1
            st.last_effective_at = now
        if detail:
            st.last_detail = detail
        if durable:
            self._append(capability, tier, op_id, detail, now)
        return st

    def settle(self, capability: str, *, ok: bool, op_id: str = "", detail: str = "") -> CapabilityState:
        now = self.clock()
        st = self._state_for(capability, now)
        if ok:
            if st.failing:
                down = now - st.failing_since
                streak = st.consecutive_failures
                st.failing_since = 0.0
                st.recoveries += 1
                self._append(capability, RECOVERED, op_id,
                             f"recovered after {streak} consecutive failures ({down:.0f}s failing)", now)
            st.consecutive_failures = 0
            return st
        reason = (detail or "failed")[: self.failure_detail_chars]
        st.failed += 1
        st.consecutive_failures += 1
        st.last_failure_at = now
        st.last_failure = reason
        if not st.failing and st.consecutive_failures >= self.failing_streak:
            st.failing_since = now
            st.alarms += 1
            self._append(capability, FAILED, op_id, reason, now, health="alarm")
        elif st.consecutive_failures == 1:
            self._append(capability, FAILED, op_id, reason, now, health="first")
        return st

    # -- reading -------------------------------------------------------
    def state(self, capability: str) -> CapabilityState:
        return self._states.get(capability) or CapabilityState(capability=capability)

    def inert(self, *, min_invocations: int = 1) -> List[CapabilityState]:
        return sorted((s for s in self._states.values()
                       if s.invoked >= min_invocations and s.effective == 0),
                      key=lambda s: -s.invoked)

    def dormant(self) -> List[CapabilityState]:
        return sorted((s for s in self._states.values() if s.dormant), key=lambda s: s.capability)

    def failing(self) -> List[CapabilityState]:
        return sorted((s for s in self._states.values() if s.failing), key=lambda s: s.failing_since)


def track(ledger: Ledger, capability: str, body: Callable[[Effect], Any], *, op_id: str = "",
          durable: bool = True) -> Any:
    # INVOKED on entry: a call that raises still ran.
    ledger.record(capability, INVOKED, op_id=op_id, durable=durable)
    effect = Effect()
    raised = ""
    completed = False
    try:
        result = body(effect)
        completed = True
        return result
    except Exception as exc:
        raised = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        # Runs on every ending, a BaseException included: an effect the body established
        # is recorded even when the call was then torn down.
        if effect.effective:
            ledger.record(capability, EFFECTIVE, op_id=op_id, detail=effect.detail, durable=durable)
        if raised or effect.failed:
            ledger.settle(capability, ok=False, op_id=op_id, detail=raised or effect.failure)
        elif completed:
            ledger.settle(capability, ok=True, op_id=op_id)
