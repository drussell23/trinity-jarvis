"""capability_contract - a capability goal says what it will be allowed to do before it is planned.

A capability goal is new behaviour: something the user asked for that JARVIS
could not do (operator, 2026-11-28: "the senses also raise capability
goals"). Unlike a defect fix it ADDS what JARVIS can do on the user's behalf,
so before one may enter the pipeline it must carry its safety contract
(safeguard 5, approved 2026-11-28; contract terms 2026-11-30):

* ``effect_tier`` -- what the capability does, in the plan audit's own words
  (``intent_audit.EFFECTS``);
* ``data_impact`` -- what it costs content the user already has
  (``intent_audit.DATA_IMPACTS``);
* ``requires_consent`` -- whether its use asks first. It must say yes when
  the plan audit's one rule (``intent_audit.asks``) would ask for that
  effect and impact; and the work itself then waits for a person
  (``requires_human_ack``);
* ``sessions`` / ``operator_confirmed`` -- recurrence across separate runs
  (``ouroboros_goal_kinds.capability.min_sessions``) or the operator's own
  confirmation; never one turn;
* ``speaker_rejected`` -- never raised from words a rejected speaker said;
* no target file in a protected zone (``protected_zones.zone_of``).

Which sources raise capability goals is the policy's
(``ouroboros_goal_kinds.capability.sources``). :func:`refusal` is asked by
the one route every producer of model-proposed work takes
(``proposal_inbox.route_proposal``) and again where Goal Discovery takes a
proposal from the inbox (a rule that changed since must still hold). A
refusal is a finding, said; nothing about the guard itself is proposed.
NEVER raises.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

logger = logging.getLogger("Ouroboros.CapabilityContract")

KIND = "capability"
#: The key of a proposal's (and its envelope's) evidence that carries the contract.
EVIDENCE_KEY = "capability_contract"


def _kind_spec() -> Optional[Mapping[str, Any]]:
    from backend.core import policy_file
    found = (policy_file.section("ouroboros_goal_kinds") or {}).get(KIND)
    return found if isinstance(found, Mapping) else None


def applies(source: Any) -> bool:
    """Is work from intake *source* a capability goal?"""
    from backend.core.ouroboros.governance.protected_zones import goal_rules
    return goal_rules(str(source or "")).get("kind") == KIND


def refusal(source: Any, evidence: Any, target_files: Iterable[Any], *, requires_human_ack: bool,
            repo_root: Any) -> str:
    """Why work from *source* may not enter the pipeline as it is ("" when it
    may: not a capability goal, or its contract holds). Unreadable rules
    refuse. NEVER raises."""
    try:
        if not applies(source):
            return ""
        from backend.core import intent_audit
        from backend.core.ouroboros.governance.protected_zones import zone_of
        spec = _kind_spec()
        if spec is None:
            return "the capability goal kind is not in the policy"
        floor = int(spec["min_sessions"])
        contract = (evidence or {}).get(EVIDENCE_KEY) if isinstance(evidence, Mapping) else None
        if not isinstance(contract, Mapping):
            return "a capability goal carries no safety contract"
        effect, impact = contract.get("effect_tier"), contract.get("data_impact")
        if effect not in intent_audit.EFFECTS:
            return f"its effect_tier {effect!r} is not one of {list(intent_audit.EFFECTS)}"
        if impact not in intent_audit.DATA_IMPACTS:
            return f"its data_impact {impact!r} is not one of {list(intent_audit.DATA_IMPACTS)}"
        consent = contract.get("requires_consent")
        if not isinstance(consent, bool):
            return "it does not say whether its use requires consent"
        if intent_audit.asks(effect, impact) and not consent:
            return f"a capability that {effect} with data impact {impact} must ask before it runs"
        if consent and not requires_human_ack:
            return "a capability whose use requires consent is acknowledged by a person before it is built"
        if contract.get("speaker_rejected") is not False:
            return "it does not show its evidence came from the owner's own voice"
        sessions = contract.get("sessions")
        confirmed = contract.get("operator_confirmed") is True
        if not confirmed and not (isinstance(sessions, int) and not isinstance(sessions, bool) and sessions >= floor):
            return f"seen in {sessions!r} separate runs, under {floor}, and not confirmed by the operator"
        root = Path(str(repo_root))
        for path in target_files:
            zone = zone_of(str(path), root)
            if zone is not None:
                return f"it targets {path}, in the protected zone {zone.zone}"
        return ""
    except Exception as exc:  # noqa: BLE001 -- a contract that cannot be read is one that does not hold
        return f"its safety contract could not be checked ({type(exc).__name__}: {exc})"


__all__ = ["EVIDENCE_KEY", "KIND", "applies", "refusal"]
