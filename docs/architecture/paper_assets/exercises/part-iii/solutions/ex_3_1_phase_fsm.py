"""Reference solution for Exercise 3.1."""
from __future__ import annotations

from collections import deque
from typing import Dict, FrozenSet, Iterable, List, Mapping, Optional, Set

PHASES = (
    "CLASSIFY", "ROUTE", "CONTEXT_EXPANSION", "PLAN", "GENERATE", "GENERATE_RETRY",
    "VALIDATE", "VALIDATE_RETRY", "GATE", "APPROVE", "APPLY", "VERIFY", "VISUAL_VERIFY",
    "COMPLETE", "CANCELLED", "EXPIRED", "POSTMORTEM",
)
TERMINALS = frozenset({"COMPLETE", "CANCELLED", "EXPIRED", "POSTMORTEM"})
FORWARD: Dict[str, Set[str]] = {
    "CLASSIFY": {"ROUTE"},
    "ROUTE": {"CONTEXT_EXPANSION", "PLAN", "GENERATE"},
    "CONTEXT_EXPANSION": {"PLAN", "GENERATE"},
    "PLAN": {"GENERATE"},
    "GENERATE": {"VALIDATE", "GENERATE_RETRY"},
    "GENERATE_RETRY": {"VALIDATE", "GENERATE_RETRY"},
    "VALIDATE": {"GATE", "VALIDATE_RETRY"},
    "VALIDATE_RETRY": {"GATE", "VALIDATE_RETRY"},
    "GATE": {"APPROVE", "APPLY"},
    "APPROVE": {"APPLY"},
    "APPLY": {"VERIFY"},
    "VERIFY": {"VISUAL_VERIFY"},
    "VISUAL_VERIFY": {"VALIDATE_RETRY"},
    "COMPLETE": set(),
    "CANCELLED": set(),
    "EXPIRED": set(),
    "POSTMORTEM": set(),
}

_ORDER = {p: i for i, p in enumerate(PHASES)}


def _order_key(p: str):
    return (_ORDER.get(p, len(_ORDER)), p)


def close_table(forward: Mapping[str, Iterable[str]], terminals: Iterable[str]) -> Dict[str, Set[str]]:
    term = set(terminals)
    out: Dict[str, Set[str]] = {}
    for phase, allowed in forward.items():
        s = set(allowed)               # a copy: the caller's sets are never touched
        if phase not in term:
            s |= term                  # set union: idempotent by construction
        out[phase] = s
    return out


def verify_closed(table: Mapping[str, Iterable[str]], terminals: Iterable[str]) -> None:
    term = set(terminals)
    for phase, allowed in table.items():
        allowed = set(allowed)
        if phase in term:
            if allowed:
                raise ValueError(f"terminal phase {phase} has outgoing transitions {sorted(allowed)}")
            continue
        missing = term - allowed
        if missing:
            raise ValueError(f"phase {phase} is missing terminal escapes {sorted(missing)}")


def is_legal(table: Mapping[str, Iterable[str]], src: str, dst: str) -> bool:
    return dst in table.get(src, set())


def _graph(table: Mapping[str, Iterable[str]]) -> Dict[str, List[str]]:
    g: Dict[str, List[str]] = {p: sorted(set(t), key=_order_key) for p, t in table.items()}
    for targets in list(g.values()):
        for t in targets:
            g.setdefault(t, [])
    return g


def cyclic_components(table: Mapping[str, Iterable[str]]) -> List[FrozenSet[str]]:
    # Tarjan's algorithm: one DFS, each node and edge handled once -> O(V + E).
    g = _graph(table)
    index: Dict[str, int] = {}
    low: Dict[str, int] = {}
    on_stack: Set[str] = set()
    stack: List[str] = []
    sccs: List[FrozenSet[str]] = []
    counter = [0]

    def strong(v: str) -> None:
        index[v] = low[v] = counter[0]
        counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in g[v]:
            if w not in index:
                strong(w)
                low[v] = min(low[v], low[w])
            elif w in on_stack:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:          # v is the root of a component
            comp = set()
            while True:
                w = stack.pop()
                on_stack.discard(w)
                comp.add(w)
                if w == v:
                    break
            sccs.append(frozenset(comp))

    for v in sorted(g, key=_order_key):
        if v not in index:
            strong(v)
    cyclic = [c for c in sccs if len(c) > 1 or next(iter(c)) in g[next(iter(c))]]
    return sorted(cyclic, key=lambda c: sorted(c))


def shortest_path(table: Mapping[str, Iterable[str]], src: str, dst: str,
                  avoid: Iterable[str] = ()) -> Optional[List[str]]:
    if src == dst:
        return [src]
    banned = set(avoid) - {src, dst}
    g = _graph(table)
    parent: Dict[str, Optional[str]] = {src: None}
    q = deque([src])
    while q:
        v = q.popleft()
        for w in g.get(v, []):          # targets in PHASES order: deterministic tie-break
            if w in parent or w in banned:
                continue
            parent[w] = v
            if w == dst:
                path = [w]
                while parent[path[-1]] is not None:
                    path.append(parent[path[-1]])
                return path[::-1]
            q.append(w)
    return None
