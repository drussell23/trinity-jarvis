"""Exercise 121.1 routing N-120's buses over the harness.

route_m and chain_length_m of backend/electrical/analysis.py:140-168 at ec0a853 (trinity-exosuit), over a
plain adjacency dict. A bus's graph joins two parts by every cable that carries the bus, weighted by that
cable's length (analysis.py:129-137). Run:

    pytest docs/architecture/paper_assets/exercises/s121 -k ex_121_1
"""
from __future__ import annotations

import heapq
import math
from typing import Optional

# (cable, from, to, length in metres, circuits it carries). Lengths are cable_length_m at ec0a853, rounded to
# 0.1 mm (n120_electrical_snapshot.json); the carried buses are read from config/suit_electrical.yaml:126-152,
# with the right side mirrored as backend/electrical/spec.py does.
CABLES = [
    ("brain_feed", "pdu", "brain", 0.5100, {"can_brain"}),
    ("radio_link", "brain", "radio", 0.1922, {"eth_radio"}),
    ("limiter_bus", "pdu", "limiter", 0.2110, {"can_brain", "can_legs", "can_arms"}),
    ("bms_link", "pdu", "bms", 0.4000, {"can_brain"}),
    ("imu_a_link", "limiter", "imu_a", 0.4326, {"spi_imu_a"}),
    ("imu_b_link", "limiter", "imu_b", 0.4581, {"spi_imu_b"}),
    ("estop_chest_link", "pdu", "estop_chest", 0.8305, {"estop"}),
    ("leg_l", "pdu", "node_boot_l", 1.3599, {"can_legs"}),
    ("leg_r", "pdu", "node_boot_r", 1.3599, {"can_legs"}),
    ("arm_l", "pdu", "node_palm_l", 1.6535, {"can_arms", "estop"}),
    ("arm_r", "pdu", "node_palm_r", 1.6535, {"can_arms", "estop"}),
    ("wrist_l", "node_palm_l", "estop_wrist_l", 0.1922, {"estop"}),
    ("wrist_r", "node_palm_r", "estop_wrist_r", 0.1922, {"estop"}),
]

Graph = dict[str, list[tuple[str, float]]]


def bus_graph(cables, bus: str) -> Graph:
    """Undirected adjacency {part: [(neighbour, length)]} over the cables that carry `bus`.

    cables are (name, from, to, length_m, set of buses) rows like CABLES. Each carrying cable adds an edge in
    both directions; parallel cables between the same pair are both kept. A part no carrying cable touches
    is absent. O(len(cables)).
    """
    raise NotImplementedError


def route_m(graph: Graph, start: str, goal: str) -> Optional[float]:
    """Shortest wired distance from start to goal, or None if no path joins them.

    Dijkstra with a binary heap (heapq): O((V + E) log V). start == goal gives 0.0, even if start is absent
    from the graph (analysis.py pops the start before it looks at any edge); any other absent part gives None.
    """
    raise NotImplementedError


def chain_length_m(graph: Graph, members: list[str], closed: bool = False) -> Optional[float]:
    """Wire length of a chain through members in order: the sum of route_m over each consecutive pair.

    closed=True adds the leg from the last member back to the first (the e-stop loop). Returns None as soon
    as any leg has no path. A chain of one member is 0.0 open, and 0.0 closed (its one leg is start == goal).
    """
    raise NotImplementedError
