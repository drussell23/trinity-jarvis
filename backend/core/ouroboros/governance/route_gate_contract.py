"""RouteGateContract -- per route, which tools the tool loop may run, which it
withholds until the op has explored, and which count as exploration.

Why this exists
---------------
Two gates judge a tool loop by tool name: the Iron Gate's exploration-first
check (``phase_runners/generate_runner``) credits calls to a set of
exploration tools, and stateful tool masking (``tool_masking``) withholds the
write tools until the op has explored. Each kept its own fixed list, in five
places that had already drifted (the validate phase counted three tools while
the gate credited six). Neither list knew the route the loop ran on, so a
route that offered a narrower set of tools -- the read-only web tools on a
BACKGROUND route that skips the Venom loop -- would meet a gate demanding
``read_file``/``search_code`` the model could not call. That is the Slice 45
deadlock (``dw_terminal_worker_policy``): a gate that requires what the loop
does not offer.

Here the lists are ONE declaration, ``route_gate_contract`` in
``brain_selection_policy.yaml``, one contract per route, and the rule that
rules the deadlock out is checked when it is read:

    required_evidence_tools  is inside  allowed_tools - masked_tools

A missing, malformed or rule-breaking contract, a route the router can
produce but the contract leaves out, a route or tool nobody knows: each is
refused by name (:class:`RouteGateContractError`), said once, and every
reader fails closed -- the tool loop does not run and the Iron Gate does not
pass a candidate -- until the contract holds.

``unrouted`` is the contract of a tool loop no router routed (a foreground
session, the general driver, an agent turn): they pass no route, and an empty
route is that one, by name.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Dict, FrozenSet, Iterable, Mapping, Set

logger = logging.getLogger(__name__)

POLICY_SECTION = "route_gate_contract"
UNROUTED = "unrouted"
_ROUTE_KEYS = ("allowed_tools", "masked_tools", "required_evidence_tools", "background_tools")

__all__ = [
    "POLICY_SECTION",
    "UNROUTED",
    "RouteGateContract",
    "RouteGateContractError",
    "RouteGates",
    "contract",
    "gates_for",
    "known_routes",
    "parse_contract",
    "tool_registry",
]


class RouteGateContractError(RuntimeError):
    """The route gate contract does not hold, or does not name the route
    asked for. A RuntimeError so a gate that raises it rejects the candidate
    through the same retry path as any other gate failure."""

    def __init__(self, reason: str) -> None:
        super().__init__(f"route_gate_contract_refused: {reason}")
        self.reason = reason


@dataclass(frozen=True)
class RouteGates:
    """One route's contract, as the gates read it."""

    route: str
    allowed_tools: FrozenSet[str]
    masked_tools: FrozenSet[str]
    required_evidence_tools: FrozenSet[str]
    background_tools: FrozenSet[str]
    navigation_tools: FrozenSet[str]


@dataclass(frozen=True)
class RouteGateContract:
    navigation_tools: FrozenSet[str]
    routes: Mapping[str, RouteGates]

    def for_route(self, route: Any) -> RouteGates:
        """The contract of *route* (empty: ``unrouted``); refused when unknown."""
        name = str(route or "").strip().lower() or UNROUTED
        found = self.routes.get(name)
        if found is None:
            raise RouteGateContractError(f"no contract for route {name!r}")
        return found


def known_routes() -> FrozenSet[str]:
    """Every route a contract must cover: each ``ProviderRoute`` the urgency
    router can stamp, plus ``unrouted``."""
    from backend.core.ouroboros.governance.urgency_router import ProviderRoute  # noqa: PLC0415

    return frozenset(r.value for r in ProviderRoute) | {UNROUTED}


def tool_registry() -> FrozenSet[str]:
    """The Venom tool registry's names (``tool_executor._L1_MANIFESTS``)."""
    from backend.core.ouroboros.governance.tool_executor import _L1_MANIFESTS  # noqa: PLC0415

    return frozenset(_L1_MANIFESTS)


def _tool_set(where: str, value: Any, registry: FrozenSet[str]) -> FrozenSet[str]:
    """A list of registry tool names, each once."""
    if not isinstance(value, list):
        raise RouteGateContractError(f"{where} is not a list of tool names")
    if not all(isinstance(v, str) and v.strip() for v in value):
        raise RouteGateContractError(f"{where} holds something that is not a tool name")
    names = [v.strip() for v in value]
    if len(set(names)) != len(names):
        raise RouteGateContractError(f"{where} names a tool twice")
    unknown = sorted(set(names) - registry)
    if unknown:
        raise RouteGateContractError(f"{where} names {unknown} -- not in the tool registry")
    return frozenset(names)


def _mapping(where: str, value: Any) -> Mapping[str, Any]:
    if not isinstance(value, dict) or not value:
        raise RouteGateContractError(f"{where} is missing or is not a mapping")
    return value


def _check_route(gates: RouteGates, mutation_tools: FrozenSet[str],
                 background_routes: FrozenSet[str]) -> None:
    """The rules one route's contract must keep."""
    where = f"{POLICY_SECTION}.routes.{gates.route}"
    usable = gates.allowed_tools - gates.masked_tools
    if not gates.masked_tools <= gates.allowed_tools:
        raise RouteGateContractError(f"{where}.masked_tools masks a tool it does not allow")
    if not gates.required_evidence_tools:
        raise RouteGateContractError(f"{where}.required_evidence_tools is empty: no exploration could count")
    if not gates.required_evidence_tools <= usable:
        missing = sorted(gates.required_evidence_tools - usable)
        raise RouteGateContractError(f"{where} requires {missing} as evidence but does not offer them "
                                     f"(allowed minus masked): the gate could never pass")
    if not gates.required_evidence_tools <= gates.navigation_tools:
        raise RouteGateContractError(f"{where}.required_evidence_tools is not inside navigation_tools")
    if gates.navigation_tools & gates.masked_tools:
        raise RouteGateContractError(f"{where}.masked_tools masks a navigation tool")
    _check_background(where, gates, usable, mutation_tools, background_routes)


def _check_background(where: str, gates: RouteGates, usable: FrozenSet[str],
                      mutation_tools: FrozenSet[str], background_routes: FrozenSet[str]) -> None:
    tools = gates.background_tools
    if not tools:
        return
    if gates.route not in background_routes:
        raise RouteGateContractError(f"{where}.background_tools is set on a route that never skips the Venom loop")
    if tools & mutation_tools:
        raise RouteGateContractError(f"{where}.background_tools holds a mutation tool {sorted(tools & mutation_tools)}")
    if not tools <= usable:
        raise RouteGateContractError(f"{where}.background_tools offers a tool the route does not allow unmasked")
    if not gates.required_evidence_tools <= tools:
        raise RouteGateContractError(f"{where}.background_tools leaves out required evidence "
                                     f"{sorted(gates.required_evidence_tools - tools)}: the gate could never pass")


def _parse_route(name: str, value: Any, navigation: FrozenSet[str],
                 registry: FrozenSet[str]) -> RouteGates:
    where = f"{POLICY_SECTION}.routes.{name}"
    found = _mapping(where, value)
    extra, absent = sorted(set(found) - set(_ROUTE_KEYS)), [k for k in _ROUTE_KEYS if k not in found]
    if extra or absent:
        raise RouteGateContractError(f"{where} must name exactly {list(_ROUTE_KEYS)} "
                                     f"(unknown {extra}, missing {absent})")
    sets = {k: _tool_set(f"{where}.{k}", found[k], registry) for k in _ROUTE_KEYS}
    return RouteGates(route=name, navigation_tools=navigation, **sets)


def parse_contract(section: Any, *, registry: Iterable[str], routes: Iterable[str],
                   mutation_tools: Iterable[str], background_routes: Iterable[str]) -> RouteGateContract:
    """*section* judged against the given registry and routes. Pure; raises
    :class:`RouteGateContractError` naming the first rule it breaks."""
    reg, wanted = frozenset(registry), frozenset(routes)
    found = _mapping(POLICY_SECTION, section)
    extra = sorted(set(found) - {"navigation_tools", "routes"})
    if extra:
        raise RouteGateContractError(f"{POLICY_SECTION} names unknown keys {extra}")
    navigation = _tool_set(f"{POLICY_SECTION}.navigation_tools", found.get("navigation_tools"), reg)
    declared = _mapping(f"{POLICY_SECTION}.routes", found.get("routes"))
    unknown, missing = sorted(set(declared) - wanted), sorted(wanted - set(declared))
    if unknown:
        raise RouteGateContractError(f"{POLICY_SECTION}.routes names unknown routes {unknown}")
    if missing:
        raise RouteGateContractError(f"{POLICY_SECTION}.routes has no contract for {missing}")
    parsed: Dict[str, RouteGates] = {}
    for name in sorted(declared):
        gates = _parse_route(name, declared[name], navigation, reg)
        _check_route(gates, frozenset(mutation_tools), frozenset(background_routes))
        parsed[name] = gates
    return RouteGateContract(navigation_tools=navigation, routes=parsed)


_said: Set[str] = set()


def _say_once(reason: str) -> None:
    if reason not in _said:
        _said.add(reason)
        logger.warning("[RouteGateContract] %s -- every tool loop and Iron Gate judgment refuses "
                       "until it holds (fail closed)", reason)


def contract() -> RouteGateContract:
    """The policy file's contract, judged now. Raises
    :class:`RouteGateContractError` (said once) when it does not hold."""
    from backend.core import policy_file  # noqa: PLC0415
    from backend.core.ouroboros.governance.route_predicates import VENOM_SKIP_REASONS  # noqa: PLC0415
    from backend.core.ouroboros.governance.scoped_tool_access import _MUTATION_TOOLS  # noqa: PLC0415

    try:
        try:
            section = policy_file.section(POLICY_SECTION)
        except Exception as exc:  # noqa: BLE001 -- an unreadable file is a refused contract
            raise RouteGateContractError(f"the policy file cannot be read ({exc})") from exc
        cost_routes = frozenset(r for r, why in VENOM_SKIP_REASONS.items() if why == "cost")
        return parse_contract(section, registry=tool_registry(), routes=known_routes(),
                              mutation_tools=_MUTATION_TOOLS, background_routes=cost_routes)
    except RouteGateContractError as exc:
        _say_once(exc.reason)
        raise


def gates_for(route: Any) -> RouteGates:
    """The contract of *route*. Raises :class:`RouteGateContractError` when
    the contract does not hold or does not name the route."""
    try:
        return contract().for_route(route)
    except RouteGateContractError as exc:
        _say_once(exc.reason)
        raise


def reset_for_tests() -> None:
    _said.clear()
