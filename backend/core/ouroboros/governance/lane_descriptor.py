"""lane_descriptor -- one description of a lane, and the one choice between them.

North Star design, section 2.7 (reports/2026-12-03-north-star-autonomy-and-cockpit-design.md):
whoever ranks lanes ranks DESCRIPTORS, and a lane that cannot be used is just a missing
candidate. Each field has one source, which this module only reads:

* admission    -- ``paid_lanes.allowed_verdict`` (switched on, not observed unfunded);
* liveness     -- ``provider_availability`` (breaker, surface health): never money;
* call_usd     -- ``spend_estimate.forecast``, one call of this class at the price table;
* attempts     -- ``lane_attempts``, how many of those calls completing is expected to need.

A Claude breaker that is open past its recovery window does not make the lane down: a lane
nobody asks again would never be seen to recover, and any call that succeeds closes it.

Not described: what a model can do (vision, tools, context), which no ranking asks yet, and
the owner's own J-Prime node, which no health source here covers.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, replace
from typing import Any, List, Optional, Sequence, Tuple

logger = logging.getLogger("Ouroboros.LaneDescriptor")


@dataclass(frozen=True)
class LaneDescriptor:
    """What is known of one lane for one class of operation."""

    name: str
    model: str
    #: Why the lane may not be used ("" when it may), and why it cannot answer ("" when it can).
    refused: str = ""
    down: str = ""
    #: One call's forecast; None when the model is not priced or nothing is predicted.
    call_usd: Optional[float] = None
    attempts: float = 1.0

    @property
    def why_not(self) -> str:
        """Why the lane is not a candidate; "" when it is one."""
        return self.refused or self.down or ("" if self.call_usd is not None else "not priced")

    @property
    def usd_to_complete(self) -> float:
        return float("inf") if self.call_usd is None else self.call_usd * self.attempts

    def said(self) -> str:
        return f"{self.name}={self.why_not or f'${self.call_usd:.4f} x{self.attempts:.2f}'}"


def _down(name: str) -> str:
    """Why lane *name* cannot answer now, or "". Blocking (the health ledger is a file)."""
    from backend.core.ouroboros.governance import claude_circuit_breaker, provider_availability

    breaker = claude_circuit_breaker.get_claude_circuit_breaker()
    health = provider_availability.collect_provider_availability(breaker=breaker)
    if name == "claude":
        return "" if health.claude_available or breaker.recovery_due() else f"down: {health.claude_reason}"
    if name == "doubleword":
        return "" if health.dw_healthy else f"down: {health.dw_reason}"
    return "down: no health source"


async def _describe(name: str, model: str, job: str) -> LaneDescriptor:
    from backend.core import spend_estimate
    from backend.core.ouroboros.governance import paid_lanes

    verdict = paid_lanes.allowed_verdict(name)
    if not verdict.allowed:
        return LaneDescriptor(name, model, refused=verdict.reason or "refused")
    quote = await spend_estimate.forecast(name, model, job=job)
    return LaneDescriptor(name, model, down=await asyncio.to_thread(_down, name),
                          call_usd=None if quote is None else quote.usd)


async def describe(lanes: Sequence[Tuple[str, str]], context: Any, job: str) -> List[LaneDescriptor]:
    """A descriptor of each ``(lane, model)``, in order. Track records are
    compared between candidates only: a lane that cannot be used neither
    lends its record nor withholds it."""
    from backend.core.ouroboros.governance import lane_attempts

    found = [await _describe(name, model, job) for name, model in lanes]
    usable = [i for i, lane in enumerate(found) if not lane.why_not]
    tries = await lane_attempts.expected_attempts([found[i].model for i in usable], context)
    for i, attempts in zip(usable, tries):
        found[i] = replace(found[i], attempts=attempts)
    return found


def cheapest(lanes: Sequence[LaneDescriptor]) -> Optional[LaneDescriptor]:
    """The candidate cheapest to complete with; the LATER of two that cost
    the same (the lane the route takes anyway). None when none is a candidate."""
    usable = [lane for lane in reversed(lanes) if not lane.why_not]
    return min(usable, key=lambda lane: lane.usd_to_complete, default=None)


__all__ = ["LaneDescriptor", "cheapest", "describe"]
