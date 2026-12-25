"""Exercise 119.1 (reference solution): paths that avoid every gate, and the fewest gates that cover them.

See the starter, ``s119/ex_119_1_gate_cover.py``, for the statement. Run the tests with
    pytest docs/architecture/paper_assets/exercises/s119 -k ex_119_1
Use only the standard library.
"""
from __future__ import annotations

from collections import deque
from typing import Dict, FrozenSet, Iterable, List, Mapping, Optional, Set, Tuple

Graph = Mapping[str, Iterable[str]]

#: A small graph drawn from §119.4 (AG7) and the ratchet test's BUILDERS table at 6cb13aea1b.
#: Each edge stands for a chain of calls; nothing here was traced call by call.
CAPTURES = ("ucp.screencapture", "lean_loop.screencapture_fallback", "look_and_act.picture_of_the_display")
EXITS = ("voice_brain_lane.paid_call", "prime_client.post")
GATE = "frame_gate.require_payload_egress"
AFTER_71356: Dict[str, Tuple[str, ...]] = {
    "ucp.screencapture": ("ucp.handle_screen_observation",),
    "ucp.handle_screen_observation": (GATE,),
    "lean_loop.screencapture_fallback": ("lean_loop.messages",),
    "lean_loop.messages": (GATE,),
    "look_and_act.picture_of_the_display": ("look_and_act.ask",),
    "look_and_act.ask": (GATE,),
    GATE: ("voice_brain_lane.paid_call",),
}
#: The same, with lean_loop's messages going straight to the paid seam, as AG7 says they did at 882a27d390.
BEFORE_71356: Dict[str, Tuple[str, ...]] = dict(AFTER_71356, **{"lean_loop.messages": ("voice_brain_lane.paid_call",)})


def nodes_of(graph: Graph) -> Set[str]:
    """Every node named in *graph*, as a key or as a successor."""
    out: Set[str] = set(graph)
    for succ in graph.values():
        out.update(succ)
    return out


def _reach(graph: Graph, start: str, blocked: FrozenSet[str]) -> Dict[str, Optional[str]]:
    """BFS from *start* that never enters a blocked node: node -> predecessor (start -> None).
    Successors are visited in sorted order, so the result is deterministic."""
    if start in blocked:
        return {}
    parent: Dict[str, Optional[str]] = {start: None}
    queue = deque([start])
    while queue:
        node = queue.popleft()
        for nxt in sorted(set(graph.get(node, ()))):
            if nxt not in parent and nxt not in blocked:
                parent[nxt] = node
                queue.append(nxt)
    return parent


def ungated_pairs(graph: Graph, sources: Iterable[str], sinks: Iterable[str],
                  gates: Iterable[str]) -> Set[Tuple[str, str]]:
    """Every (source, sink) joined by a path on which no node is a gate (endpoints included)."""
    blocked, targets = frozenset(gates), set(sinks)
    pairs: Set[Tuple[str, str]] = set()
    for src in set(sources):
        reached = _reach(graph, src, blocked)
        pairs.update((src, t) for t in targets if t in reached)
    return pairs


def shortest_ungated_path(graph: Graph, source: str, sink: str, gates: Iterable[str]) -> Optional[List[str]]:
    """A path with the fewest edges from *source* to *sink* through no gate, or None."""
    parent = _reach(graph, source, frozenset(gates))
    if sink not in parent:
        return None
    path: List[str] = [sink]
    while parent[path[-1]] is not None:
        path.append(parent[path[-1]])  # type: ignore[arg-type]
    return path[::-1]


# -- minimum vertex cut by max-flow on the split graph ------------------------------------------------
# Each node v becomes v_in -> v_out. That edge has capacity 1 if a gate may be put on v, and INF if v is
# fixed. Every original edge u -> v becomes u_out -> v_in with capacity INF. A super-source feeds every
# source's v_in and every sink's v_out drains into a super-sink, both with INF. Existing gates are removed,
# because no ungated path can pass through them. A finite minimum cut then cuts split edges only.

SRC, SNK = ("", "source"), ("", "sink")


def _network(graph: Graph, sources: Iterable[str], sinks: Iterable[str], gates: FrozenSet[str],
             fixed: FrozenSet[str]) -> Tuple[Dict[tuple, Dict[tuple, int]], int]:
    nodes = nodes_of(graph) | set(sources) | set(sinks)
    inf = len(nodes) + 1                       # more than any cut made of unit split edges
    cap: Dict[tuple, Dict[tuple, int]] = {SRC: {}, SNK: {}}
    live = [v for v in nodes if v not in gates]
    for v in live:
        cap.setdefault(("in", v), {})[("out", v)] = inf if v in fixed else 1
        cap.setdefault(("out", v), {})
    for u in live:
        for v in set(graph.get(u, ())):
            if v not in gates:
                cap[("out", u)][("in", v)] = inf
    for s in set(sources) - gates:
        cap[SRC][("in", s)] = inf
    for t in set(sinks) - gates:
        cap[("out", t)][SNK] = inf
    return cap, inf


def _augmenting_path(res: Dict[tuple, Dict[tuple, int]]) -> Optional[Dict[tuple, tuple]]:
    """BFS in the residual network from SRC; the parent map if SNK is reached, else None."""
    parent = {SRC: SRC}
    queue = deque([SRC])
    while queue:
        u = queue.popleft()
        for v, c in res[u].items():
            if c > 0 and v not in parent:
                parent[v] = u
                if v == SNK:
                    return parent
                queue.append(v)
    return None


def _max_flow(res: Dict[tuple, Dict[tuple, int]], inf: int) -> int:
    """Edmonds-Karp on *res* in place; stops early once the flow reaches *inf* (no finite cut)."""
    for u in list(res):
        for v in list(res[u]):
            res.setdefault(v, {}).setdefault(u, 0)       # reverse edges
    flow = 0
    while flow < inf:
        parent = _augmenting_path(res)
        if parent is None:
            break
        v, push = SNK, inf
        while v != SRC:
            push, v = min(push, res[parent[v]][v]), parent[v]
        v = SNK
        while v != SRC:
            u = parent[v]
            res[u][v] -= push
            res[v][u] += push
            v = u
        flow += push
    return flow


def min_extra_gates(graph: Graph, sources: Iterable[str], sinks: Iterable[str], gates: Iterable[str] = (),
                    fixed: Iterable[str] = ()) -> Optional[FrozenSet[str]]:
    """The fewest nodes, none of them fixed, whose gating with *gates* leaves no ungated pair.
    Of the minimum sets, the one nearest the sources. None when no such set exists."""
    sources, sinks, gate_set = list(sources), list(sinks), frozenset(gates)
    res, inf = _network(graph, sources, sinks, gate_set, frozenset(fixed))
    if _max_flow(res, inf) >= inf:
        return None
    seen = set(_reach({u: [v for v, c in res[u].items() if c > 0] for u in res}, SRC, frozenset()))
    return frozenset(v for kind, v in seen if kind == "in" and ("out", v) not in seen)
