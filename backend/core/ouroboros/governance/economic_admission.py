"""Economic admission: whether a call may be paid for. Never a provider fault.

Two axes that never mix:

* **Provider liveness** -- 5xx, timeouts, 401/auth, transport. The provider
  was asked and failed: the circuit breaker, failover and the exhaustion
  watcher are for this.
* **Economic admission** -- the call was never sent, because the allowance
  it would be paid from cannot hold what it is predicted to cost. Nothing
  about the provider was learned. It must never trip a breaker, be counted
  as provider exhaustion, or mark a lane unhealthy; it moves the operation to
  a lane it can afford, or ends it with a reason a person can act on.

The live case this separates (bt-2026-12-03-185656): a trivial owner goal
under a $0.40 budget was refused at ``est=$0.5000``, which tripped
``circuit_breaker_tripped:terminal_structural``, was recorded as
``all_providers_exhausted`` and parked the operation in a provider cooldown.

:func:`refusal_of` is the one classifier: it reads the refusals the money
gates already raise (the session budget's, the spend ledger's caps) and
answers with one typed :class:`Refusal`. A refusal is terminal for the lane
it came from -- asking again cannot change an inequality (the 35-minute retry
storm of bt-2026-05-21-214521) -- so nothing here ever retries.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Tuple

ALLOWANCE_INSUFFICIENT = "allowance_insufficient"
DAILY_CAP_REACHED = "daily_cap_reached"
TASK_BUDGET_EXHAUSTED = "task_budget_exhausted"
SPEND_HALTED = "spend_halted"
REASON_PREFIX = "economic_admission"

#: The spend ledger's refusals at the paid seam (voice_brain_lane.BrainFault kinds).
_FAULT_VERDICTS = {"spend_cap": DAILY_CAP_REACHED, "task_budget_exhausted": TASK_BUDGET_EXHAUSTED}
_CHAIN_DEPTH = 8


def _usd(amount: float) -> str:
    """Four places; an amount that would round to nothing says it is not nothing."""
    return "<$0.0001" if 0.0 < amount < 0.00005 else f"${amount:.4f}"


@dataclass(frozen=True)
class Refusal:
    """One lane's verdict: what the call needed and what was left."""

    verdict: str
    provider: str = ""
    model: str = ""
    needed_usd: Optional[float] = None
    remaining_usd: Optional[float] = None
    detail: str = ""
    #: The ledger job and task the refused call was made under.
    job: str = ""
    task_id: str = ""

    @property
    def reason_code(self) -> str:
        return f"{REASON_PREFIX}:{self.verdict}"

    @property
    def message(self) -> str:
        """What a person is shown: the need, the lane, what is left."""
        where = self.model or self.provider or "the paid lane"
        if self.needed_usd is not None and self.remaining_usd is not None:
            return f"needs ≈{_usd(self.needed_usd)} on {where}; {_usd(self.remaining_usd)} left"
        return f"{self.verdict.replace('_', ' ')} on {where}" + (f": {self.detail}" if self.detail else "")


class EconomicAdmissionRefused(Exception):
    """No lane the operation may use can be paid for. Carries each lane's
    :class:`Refusal`; :attr:`refusal` is the one closest to fitting."""

    def __init__(self, refusals: Tuple[Refusal, ...]) -> None:
        self.refusals: Tuple[Refusal, ...] = tuple(refusals)
        self.refusal: Refusal = min(
            self.refusals, key=lambda r: r.needed_usd if r.needed_usd is not None else float("inf"))
        self.reason_code = self.refusal.reason_code
        self.operator_message = "; ".join(r.message for r in self.refusals)
        super().__init__(f"{self.reason_code}: {self.operator_message}")

    def also(self, *more: Refusal) -> "EconomicAdmissionRefused":
        """This refusal with the lanes tried before it."""
        return EconomicAdmissionRefused(tuple(more) + self.refusals)


def _one(exc: BaseException) -> Optional[Tuple[Refusal, ...]]:
    if isinstance(exc, EconomicAdmissionRefused):
        return exc.refusals
    from backend.core.ouroboros.governance.session_budget_authority import SessionBudgetPreflightRefused

    if isinstance(exc, SessionBudgetPreflightRefused):
        halted = "soak_circuit_tripped" in exc.reason
        return (Refusal(SPEND_HALTED if halted else ALLOWANCE_INSUFFICIENT, exc.provider, exc.model,
                        None if halted else exc.estimated_cost_usd, None if halted else exc.session_remaining_usd,
                        exc.reason),)
    kind = getattr(exc, "kind", None)
    if kind in _FAULT_VERDICTS and type(exc).__name__ == "BrainFault":
        asked = getattr(exc, "wanted", None)
        named = {} if asked is None else {"provider": asked.provider, "model": asked.model, "needed_usd": asked.usd,
                                          "job": asked.job, "task_id": asked.task_id}
        return (Refusal(_FAULT_VERDICTS[kind], detail=str(exc)[:200], **named),)
    return None


def refusals_of(exc: Optional[BaseException]) -> Tuple[Refusal, ...]:
    """Every lane's refusal *exc* is, or was caused by; ``()`` when it is not
    an economic refusal (a provider fault, a cancellation, a bug). Walks the
    cause chain: a transport that wraps the gate's refusal does not turn it
    into a provider fault. NEVER raises."""
    try:
        seen, cur = 0, exc
        while cur is not None and seen < _CHAIN_DEPTH:
            found = _one(cur)
            if found is not None:
                return found
            cur = cur.__cause__ if cur.__cause__ is not None else cur.__context__
            seen += 1
    except Exception:  # noqa: BLE001 -- unclassified is a provider fault, handled as before
        pass
    return ()


def refusal_of(exc: Optional[BaseException]) -> Optional[Refusal]:
    """The refusal closest to fitting, or None when *exc* is not economic."""
    found = refusals_of(exc)
    return EconomicAdmissionRefused(found).refusal if found else None


def refused(exc: BaseException, *before: Refusal) -> Optional[EconomicAdmissionRefused]:
    """*exc* as the typed refusal to raise (with the lanes refused *before*
    it), or None when it is not economic."""
    if isinstance(exc, EconomicAdmissionRefused) and not before:
        return exc                              # already typed: the same refusal, not a copy of it
    found = refusals_of(exc)
    return EconomicAdmissionRefused(tuple(before) + found) if found else None


__all__ = ["ALLOWANCE_INSUFFICIENT", "DAILY_CAP_REACHED", "EconomicAdmissionRefused", "REASON_PREFIX", "Refusal",
           "SPEND_HALTED", "TASK_BUDGET_EXHAUSTED", "refusal_of", "refusals_of", "refused"]
