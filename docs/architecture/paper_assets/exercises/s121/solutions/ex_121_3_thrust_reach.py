"""Exercise 121.3 (reference solution): who can reach a thruster over N-120's data buses.

reachable and data_edges of backend/electrical/analysis.py:175-190 at ec0a853 (trinity-exosuit), which
brain_reaches_thrust (:193-196) uses to prove the brain reaches no node without the limiter. This goes
further: every articulation point of the data graph (Tarjan's low-link), and the parts whose loss alone
cuts the brain off from every thruster node. Run:

    pytest docs/architecture/paper_assets/exercises/s121 -k ex_121_3
"""
from __future__ import annotations

# config/suit_electrical.yaml:95-101 at ec0a853 (bus name, members), with the right side mirrored.
BUSES = [
    ("can_brain", ["brain", "limiter", "bms"]),
    ("can_legs", ["limiter", "node_boot_l", "node_boot_r"]),
    ("can_arms", ["limiter", "node_palm_l", "node_palm_r"]),
    ("spi_imu_a", ["limiter", "imu_a"]),
    ("spi_imu_b", ["limiter", "imu_b"]),
    ("eth_radio", ["brain", "radio"]),
]
NODES = ["node_boot_l", "node_boot_r", "node_palm_l", "node_palm_r"]

Edges = dict[str, set[str]]


def data_edges(buses) -> Edges:
    """Every bus is a clique: each member is joined to every other member of the same bus."""
    edges: Edges = {}
    for _name, members in buses:
        for a in members:
            edges.setdefault(a, set()).update(x for x in members if x != a)
    return edges


def reachable(edges: Edges, start: str, removed: str) -> set[str]:
    """Breadth-first: the parts start reaches without passing through `removed` (start always included)."""
    seen, frontier = {start}, [start]
    while frontier:
        nxt = {n for node in frontier for n in edges.get(node, set()) if n not in seen and n != removed}
        seen.update(nxt)
        frontier = list(nxt)
    return seen


def brain_reaches_thrust(edges: Edges, nodes=NODES) -> list[str]:
    """Sorted thruster nodes the brain reaches with the limiter removed: must be empty."""
    seen = reachable(edges, "brain", removed="limiter")
    return sorted(n for n in nodes if n in seen)


def _dfs(edges: Edges, v: str, parent, disc: dict, low: dict, cut: set) -> None:
    disc[v] = low[v] = len(disc)
    children = 0
    for w in sorted(edges.get(v, set())):
        if w not in disc:
            children += 1
            _dfs(edges, w, v, disc, low, cut)
            low[v] = min(low[v], low[w])
            if parent is not None and low[w] >= disc[v]:
                cut.add(v)            # w's subtree cannot climb above v without v
        elif w != parent:
            low[v] = min(low[v], disc[w])
    if parent is None and children > 1:
        cut.add(v)                    # a DFS root is a cut vertex iff it has two or more tree children


def articulation_points(edges: Edges) -> set[str]:
    """Tarjan's low-link DFS over every component: the vertices whose removal adds a component."""
    disc: dict[str, int] = {}
    low: dict[str, int] = {}
    cut: set[str] = set()
    for v in sorted(edges):
        if v not in disc:
            _dfs(edges, v, None, disc, low, cut)
    return cut


def isolating_parts(edges: Edges, source: str = "brain", targets=NODES) -> set[str]:
    """Parts other than source and the targets whose removal alone leaves source reaching none of targets."""
    out = set()
    for v in edges:
        if v != source and v not in targets and not reachable(edges, source, v) & set(targets):
            out.add(v)
    return out
