"""Reference solution for Exercise 1.4."""
from typing import Mapping, NamedTuple, Optional, Sequence

TIER_ORDER = ("SAFE_AUTO", "NOTIFY_APPLY", "APPROVAL_REQUIRED")
RED = "BLOCKED"
ASKS_A_PERSON = "APPROVAL_REQUIRED"
DEFAULT_CEILING = "APPROVAL_REQUIRED"
ON_WORDS = ("1", "true", "yes", "on")

RULES = ("sentinel_off", "floor", "red", "unknown_tier", "above_ceiling",
         "no_gate_evidence", "review_demand", "compliance", "approved")


class Verdict(NamedTuple):
    approved: bool
    rule: str
    tier: str


def sentinel_enabled(raw: Optional[str]) -> bool:
    return (raw or "").strip().lower() in ON_WORDS


def normalise_tier(risk_tier: Optional[str]) -> str:
    name = str(risk_tier or "").strip().upper()
    return name.rsplit(".", 1)[-1] if "." in name else name


def tier_index(tier: Optional[str]) -> int:
    if tier is None:
        return -1
    name = normalise_tier(tier)
    # BLOCKED is not in TIER_ORDER, so it can never sit at or below any ceiling.
    return TIER_ORDER.index(name) if name in TIER_ORDER else -1


def tier_ceiling(raw: Optional[str]) -> str:
    name = (raw or "").strip().upper()
    return name if name in TIER_ORDER else DEFAULT_CEILING


def compliance_ok(checks: Mapping[str, bool]) -> bool:
    return bool(checks) and all(checks.values())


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
    tier = normalise_tier(risk_tier)
    if not sentinel_enabled(sentinel_raw):
        return Verdict(False, "sentinel_off", tier)
    # The floor comes before anything that could be scored or configured.
    if floor_reason:
        return Verdict(False, "floor", tier)
    if tier == RED or not tier:          # an unreadable tier is treated as red
        return Verdict(False, "red", tier)
    idx = tier_index(tier)
    if idx < 0:
        return Verdict(False, "unknown_tier", tier)
    if idx > tier_index(tier_ceiling(ceiling_raw)):
        return Verdict(False, "above_ceiling", tier)
    if idx >= tier_index(ASKS_A_PERSON):
        # Orange for size is allowed; orange because a check asked for a person is not, and with
        # no GATE evidence the two cannot be told apart.
        if not has_gate_evidence:
            return Verdict(False, "no_gate_evidence", tier)
        if any(str(d) for d in review_demands):
            return Verdict(False, "review_demand", tier)
    if not compliance_ok(compliance_checks):
        return Verdict(False, "compliance", tier)
    return Verdict(True, "approved", tier)
