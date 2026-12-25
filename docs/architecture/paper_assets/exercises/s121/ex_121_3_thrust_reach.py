"""Exercise 121.3: who can reach a thruster over N-120's data buses.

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
    """Undirected data graph: every bus is a clique, each member joined to every other member of that bus.

    Returns {part: set of neighbours}; a part on no bus is absent. A part never neighbours itself. O(sum of
    members squared).
    """
    raise NotImplementedError


def reachable(edges: Edges, start: str, removed: str) -> set[str]:
    """Breadth-first search: the parts start reaches without ever entering `removed`.

    start is always in the result, even when start == removed or start has no edges. `removed` is never in
    the result unless it is start. O(V + E).
    """
    raise NotImplementedError


def brain_reaches_thrust(edges: Edges, nodes=NODES) -> list[str]:
    """Sorted list of the thruster nodes "brain" reaches with "limiter" removed. N-120 needs it empty."""
    raise NotImplementedError


def articulation_points(edges: Edges) -> set[str]:
    """Every articulation point (cut vertex) of the undirected graph, by Tarjan's low-link DFS, O(V + E).

    A vertex is a cut vertex when removing it (and its edges) increases the number of connected
    components. Handle every component, isolated vertices and a DFS root with one or several children.
    Recursion is fine: the graphs here have at most a few dozen vertices.
    """
    raise NotImplementedError


def isolating_parts(edges: Edges, source: str = "brain", targets=NODES) -> set[str]:
    """Parts v, other than source and the targets, such that reachable(edges, source, v) holds no target.

    For N-120 this must be exactly {"limiter"}: the limiter is the one part between the brain and thrust.
    """
    raise NotImplementedError
