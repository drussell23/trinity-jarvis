"""vision_brain -- who answers the assistant's looks at the screen (``vision_brain`` in
brain_selection_policy.yaml).

Every look the assistant takes goes through ``local_vision_client`` (a screen question, a watch,
a click's "where is it", the vision loop's step). Where the policy says ``serves_from: apis``,
the look is put to each role's two paths -- Claude and DoubleWord, directly -- through sight's
lanes (``backend.vision.understand.lanes``: the one paid seam, streamed) and its hedge (the
second asked when the first fails or passes the tail of its own answer time, learned per
role). Where it says ``mind``, or the section is absent, the client asks J-Prime as before.

A section that is present but malformed lets no look leave (:class:`BrainUnreadable`, naming
what is wrong): a policy typo never sends pictures somewhere nobody chose.

The pictures were cleared by the screen gate as the caller ``mind`` before they reach here;
each path's ledger job is ``mind:<role>``, which ``image_egress`` names as that caller.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Dict, Mapping, Optional, Sequence, Tuple

SECTION = "vision_brain"
APIS, MIND = "apis", "mind"
SERVES = (APIS, MIND)
#: The ledger job's base (the screen gate's and image_egress's caller for these pictures).
JOB = "mind"


class BrainUnreadable(ValueError):
    """The ``vision_brain`` section is present but cannot be followed: no look leaves."""


@dataclass(frozen=True)
class Role:
    name: str
    primary: Mapping[str, Any]
    second: Mapping[str, Any]
    hedge: Any                          # understand.hedge.Settings


@dataclass(frozen=True)
class Brain:
    serves_from: str
    role_default: str
    answer_timeout_s: float             # what understand.engine.ask_path bounds a path by
    first_token_timeout_s: float
    roles: Mapping[str, Role]

    def role(self, name: Optional[str]) -> Role:
        """The role asked for; a role the policy does not name is asked as the default one."""
        return self.roles.get(name or "") or self.roles[self.role_default]


def _section() -> Optional[Mapping[str, Any]]:
    from backend.core import policy_file

    return policy_file.section(SECTION)


def serves_from(given: Optional[Mapping[str, Any]] = None) -> str:
    """``apis`` or ``mind``: the section's word; ``mind`` when there is no section. A section
    with any other word is :data:`APIS`'s to refuse (:func:`read` says why), never J-Prime's."""
    found = _section() if given is None else given
    if found is None:
        return MIND
    return MIND if isinstance(found, Mapping) and found.get("serves_from") == MIND else APIS


def _path(role: str, which: str, value: Any) -> Mapping[str, Any]:
    from backend.vision.understand import engine

    grid = value.get("grid") if isinstance(value, Mapping) else None
    if not (isinstance(value, Mapping) and value.get("via") in engine.VIA and isinstance(value.get("job"), str)
            and value["job"].strip()):
        raise BrainUnreadable(f"{SECTION}.roles.{role}.{which} needs via ({', '.join(engine.VIA)}) and a job")
    if grid is not None and (isinstance(grid, bool) or not isinstance(grid, int) or grid <= 0):
        raise BrainUnreadable(f"{SECTION}.roles.{role}.{which}.grid is a whole number above 0, or absent")
    return dict(value)


def _role(name: str, value: Any, hedge_default: Mapping[str, Any]) -> Role:
    from backend.vision.understand import hedge

    if not isinstance(value, Mapping):
        raise BrainUnreadable(f"{SECTION}.roles.{name} names a primary and a second path")
    own = value.get("hedge")
    try:
        bounds = hedge.settings({**hedge_default, **(own if isinstance(own, Mapping) else {})})
    except ValueError as exc:
        raise BrainUnreadable(f"{SECTION}.roles.{name}.hedge: {exc}") from None
    return Role(name, _path(name, "primary", value.get("primary")), _path(name, "second", value.get("second")), bounds)


def _numbers(found: Mapping[str, Any]) -> Tuple[float, float]:
    try:
        answer, first = (float(found[k]) for k in ("answer_timeout_s", "first_token_timeout_s"))
    except (KeyError, TypeError, ValueError):
        raise BrainUnreadable(f"{SECTION} needs answer_timeout_s and first_token_timeout_s (seconds)") from None
    if not 0 < first <= answer:
        raise BrainUnreadable(f"{SECTION}: 0 < first_token_timeout_s <= answer_timeout_s")
    return answer, first


def read(given: Optional[Mapping[str, Any]] = None) -> Brain:
    """The section as a :class:`Brain`; :class:`BrainUnreadable` when it cannot be followed."""
    found = _section() if given is None else given
    if not isinstance(found, Mapping) or found.get("serves_from") not in SERVES:
        raise BrainUnreadable(f"{SECTION}.serves_from is one of {', '.join(SERVES)}")
    answer, first = _numbers(found)
    raw_roles, hedge_default = found.get("roles"), found.get("hedge")
    if not isinstance(raw_roles, Mapping) or not raw_roles or not isinstance(hedge_default, Mapping):
        raise BrainUnreadable(f"{SECTION} needs roles (each a primary and a second path) and a hedge")
    roles = {str(name): _role(str(name), value, hedge_default) for name, value in raw_roles.items()}
    default = found.get("role_default")
    if default not in roles:
        raise BrainUnreadable(f"{SECTION}.role_default names one of its roles ({', '.join(roles)})")
    return Brain(str(found["serves_from"]), str(default), answer, first, roles)


# ------------------------------------------------------------------ asking
_HEDGES: Dict[Tuple[str, Any], Any] = {}


def _hedge_for(role: Role) -> Any:
    """One hedge per role and bounds, kept for the process: its tail is learned look by look."""
    from backend.vision.understand.hedge import Hedge

    key = (role.name, role.hedge)
    if key not in _HEDGES:
        _HEDGES[key] = Hedge(role.hedge, time.monotonic)
    return _HEDGES[key]


@dataclass(frozen=True)
class Looked:
    """One look's answer, as the client reports it."""
    answer: Any                         # understand.lanes.Answer
    role: str
    lane: str                           # "primary" | "second"
    grid: Optional[int]                 # the grid the answer's positions are on (None: the picture's pixels)


async def ask(messages: Sequence[Mapping[str, Any]], *, max_tokens: int, role: Optional[str] = None,
              brain: Optional[Brain] = None) -> Looked:
    """*messages* (OpenAI-compatible, pictures already cleared as ``mind``) put to the role's
    paths, hedged. Never raises past :class:`BrainUnreadable`: every way a path ends is its answer's."""
    from backend.vision.understand import engine, lanes

    brain = read() if brain is None else brain
    chosen = brain.role(role)
    asked, job = lanes.Conversation(tuple(messages), max_tokens), f"{JOB}:{chosen.name}"
    answer, lane = await _hedge_for(chosen).ask(lambda: engine.ask_path(chosen.primary, asked, brain, job),
                                                lambda: engine.ask_path(chosen.second, asked, brain, job))
    path = chosen.primary if lane == "primary" else chosen.second
    return Looked(answer, chosen.name, lane, path.get("grid"))


def reset_for_tests() -> None:
    _HEDGES.clear()


__all__ = ["APIS", "Brain", "BrainUnreadable", "JOB", "Looked", "MIND", "Role", "SECTION", "ask", "read",
           "serves_from"]
