"""Exercise 10.5 — GATE's settle step: a fold over the tier lattice that remembers who asked for a person (§60).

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
    """A ``Tier`` is returned as is. Anything else is read as a member NAME: ``str(value or "")``,
    stripped, upper-cased, looked up in ``Tier``; no such member -> None. So ``"approval_required"``
    -> ``Tier.APPROVAL_REQUIRED``, ``None`` -> None, ``"critical_elevation"`` -> None."""
    raise NotImplementedError


class Settler:
    """The two lists GATE keeps for one op: ``steps`` (``(before.name, after.name, why)`` per change) and
    ``demands`` (the distinct ``why`` strings of the checks that asked for a person, first-seen order)."""

    def __init__(self) -> None:
        self.steps: List[Tuple[str, str, str]] = []
        self.demands: List[str] = []

    def settle(self, before: Tier, after: Any, why: Any, *,
               asks_human: Optional[bool] = None, at_least: bool = False) -> Tier:
        """One check's effect. In order:

        1. If ``at_least``: ``after`` is a FLOOR (a ``Tier`` or a name). ``floor = as_tier(after)``; if it
           is None, return ``before`` and record nothing. If ``asks_human`` is None, it becomes
           ``floor.value >= APPROVAL_REQUIRED.value``. ``after`` becomes the stricter of ``floor`` and
           ``before`` (``before`` on a tie).
        2. If ``after`` is not a ``Tier`` (a name is NOT accepted without ``at_least``), return ``before``
           and record nothing.
        3. If ``after is not before``, append ``(before.name, after.name, str(why or ""))`` to ``steps``.
        4. If ``asks_human`` is still None, it becomes True iff the tier ROSE and the new tier is at least
           APPROVAL_REQUIRED.
        5. If ``asks_human`` and ``str(why or "")`` is non-empty and not already in ``demands``, append it.
        6. Return ``after``. Without ``at_least`` the step may LOWER the tier (trust widening, a clean
           review); with it, it never does. O(len(demands)).
        """
        raise NotImplementedError
