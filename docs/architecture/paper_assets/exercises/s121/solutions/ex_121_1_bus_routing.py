"""Exercise 121.1 (reference solution): routing N-120's buses over the harness.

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
    """Undirected adjacency {part: [(neighbour, length)]} over the cables that carry `bus`."""
    graph: Graph = {}
    for _name, a, b, length, buses in cables:
        if bus in buses:
            graph.setdefault(a, []).append((b, length))
            graph.setdefault(b, []).append((a, length))
    return graph


def route_m(graph: Graph, start: str, goal: str) -> Optional[float]:
    """Shortest wired distance from start to goal (Dijkstra with a binary heap), or None."""
    best, queue = {start: 0.0}, [(0.0, start)]
    while queue:
        dist, node = heapq.heappop(queue)
        if node == goal:
            return dist
        if dist > best.get(node, math.inf):
            continue                      # a stale heap entry: a shorter one was already settled
        for nxt, length in graph.get(node, []):
            if dist + length < best.get(nxt, math.inf):
                best[nxt] = dist + length
                heapq.heappush(queue, (dist + length, nxt))
    return None


def chain_length_m(graph: Graph, members: list[str], closed: bool = False) -> Optional[float]:
    """Sum of route_m over consecutive members (and back to the first if closed); None if any leg is None."""
    stops = members + members[:1] if closed else members
    total = 0.0
    for a, b in zip(stops, stops[1:]):
        leg = route_m(graph, a, b)
        if leg is None:
            return None
        total += leg
    return total
