"""Exercise 1.4 — may this op apply without a person? The Sentinel's verdict (§4.1, Key code 1).

§4 says discipline must be structural because an agent has no fear; §4.1 shows where that fear was
moved into code: ``auto_approval_verdict`` (``autonomy/sentinel.py:311-397``). Rebuild it as a pure
function. The two expensive sub-questions are passed in already answered:

* ``floor_reason`` is what ``human_floor_reason`` (``sentinel.py:421-460``) returned: ``""`` when
  nothing forces a person, otherwise the reason (governance substrate, Order-2 change, recursion
  bound, untrusted telemetry, or an unreadable floor);
* ``compliance_checks`` are the named checks ``spec_compliance_verdict`` (``:192-288``) computed.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-i -k ex_1_4
Use only the standard library.
"""
from typing import Mapping, NamedTuple, Optional, Sequence

#: Ascending autonomy cost (sentinel.py:103-107). BLOCKED is deliberately NOT in the tuple.
TIER_ORDER = ("SAFE_AUTO", "NOTIFY_APPLY", "APPROVAL_REQUIRED")
RED = "BLOCKED"                        # sentinel.py:108
ASKS_A_PERSON = "APPROVAL_REQUIRED"    # sentinel.py:110
DEFAULT_CEILING = "APPROVAL_REQUIRED"  # tier_ceiling's fallback, sentinel.py:145
ON_WORDS = ("1", "true", "yes", "on")  # sentinel_enabled, sentinel.py:121

#: The rule that decided, in the order the real function tests them.
RULES = ("sentinel_off", "floor", "red", "unknown_tier", "above_ceiling",
         "no_gate_evidence", "review_demand", "compliance", "approved")


class Verdict(NamedTuple):
    approved: bool
    rule: str          # one of RULES
    tier: str          # the normalised tier name ("" when unreadable)


def sentinel_enabled(raw: Optional[str]) -> bool:
    """``JARVIS_SENTINEL_MODE_ENABLED``: True iff the stripped, lower-cased value is in ``ON_WORDS``.
    ``None`` means unset."""
    raise NotImplementedError


def normalise_tier(risk_tier: Optional[str]) -> str:
    """``str(risk_tier or "")`` stripped and upper-cased; if it contains a ``"."``, keep only the part
    after the last dot (so ``"RiskTier.SAFE_AUTO"`` and ``" safe_auto "`` both give ``"SAFE_AUTO"``)."""
    raise NotImplementedError


def tier_index(tier: Optional[str]) -> int:
    """Position of the normalised tier in ``TIER_ORDER``; -1 for ``None``, ``BLOCKED`` or unknown."""
    raise NotImplementedError


def tier_ceiling(raw: Optional[str]) -> str:
    """``JARVIS_SENTINEL_AUTO_APPROVE_MAX_TIER`` (``sentinel.py:124-145``): the stripped, upper-cased
    value if it is exactly a member of ``TIER_ORDER``; otherwise ``DEFAULT_CEILING``. Note: no dot
    handling here, and ``BLOCKED`` is refused like any unknown value."""
    raise NotImplementedError


def compliance_ok(checks: Mapping[str, bool]) -> bool:
    """A perfect score only: every check True AND at least one check (``sentinel.py:286-288``)."""
    raise NotImplementedError


def auto_approval(
    *,
    sentinel_raw: Optional[str],
    ceiling_raw: Optional[str],
    floor_reason: str,
    risk_tier: Optional[str],
    has_gate_evidence: bool,
    review_demands: Sequence[str],
    compliance_checks: Mapping[str, bool],
) -> Verdict:
    """Decide, testing the rules in exactly this order and stopping at the first that fires:

    1. sentinel off                                  -> (False, "sentinel_off")
    2. ``floor_reason`` non-empty                    -> (False, "floor")
    3. normalised tier is ``BLOCKED`` or empty       -> (False, "red")
    4. tier unknown (index -1)                       -> (False, "unknown_tier")
    5. tier index above the ceiling's index          -> (False, "above_ceiling")
    6. tier at or above ``ASKS_A_PERSON`` and no GATE evidence -> (False, "no_gate_evidence")
    7. tier at or above ``ASKS_A_PERSON`` and any non-empty review demand -> (False, "review_demand")
    8. compliance not perfect                        -> (False, "compliance")
    9. otherwise                                     -> (True, "approved")

    ``tier`` in the result is the normalised tier name. O(len(checks) + len(demands)).
    """
    raise NotImplementedError
