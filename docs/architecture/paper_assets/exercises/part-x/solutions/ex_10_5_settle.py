"""Reference solution for Exercise 10.5 — GATE's settle step: a fold over the tier lattice that remembers who asked for a person (§60).

§60's trade-off is decided at GATE. Every check that may move an op's risk tier does it through one
method, ``GATERunner._settle`` (``backend/core/ouroboros/governance/phase_runners/gate_runner.py:234-270``),
which returns the new tier, appends ``(from, to, why)`` to the op's risk path when the tier changed,
and appends ``why`` to the op's *review demands* when the check asked for a person. The review
demands are what the Sentinel later refuses to auto-approve over (Exercise 1.4, rule
``review_demand``). Rebuild ``_as_tier`` (``:111-120``) and ``_settle`` over the enum ``Tier`` below,
whose members and order are those of ``RiskTier`` (``risk_engine.py:40-72``).

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-x -k ex_10_5
Use only the standard library.
"""
from __future__ import annotations

from enum import Enum
from typing import Any, List, Optional, Tuple


class Tier(Enum):
    """``RiskTier``: values rise with strictness (``auto()`` from 1)."""
    SAFE_AUTO = 1
    NOTIFY_APPLY = 2
    APPROVAL_REQUIRED = 3
    BLOCKED = 4
    ORDER_2_GOVERNANCE = 5


def as_tier(value: Any) -> Optional[Tier]:
    if isinstance(value, Tier):
        return value
    try:
        return Tier[str(value or "").strip().upper()]
    except KeyError:
        return None


class Settler:
    def __init__(self) -> None:
        self.steps: List[Tuple[str, str, str]] = []
        self.demands: List[str] = []

    def settle(self, before: Tier, after: Any, why: Any, *,
               asks_human: Optional[bool] = None, at_least: bool = False) -> Tier:
        if at_least:
            floor = as_tier(after)
            if floor is None:
                return before          # a floor the enum cannot spell is silently no floor (Ex. 10.6)
            if asks_human is None:
                # A check whose floor is orange asked for a person even if the op already was orange.
                asks_human = floor.value >= Tier.APPROVAL_REQUIRED.value
            after = floor if floor.value > before.value else before
        if not isinstance(after, Tier):
            return before
        if after is not before:
            self.steps.append((before.name, after.name, str(why or "")))
        if asks_human is None:
            asks_human = after.value > before.value and after.value >= Tier.APPROVAL_REQUIRED.value
        reason = str(why or "")
        if asks_human and reason and reason not in self.demands:
            self.demands.append(reason)
        return after
