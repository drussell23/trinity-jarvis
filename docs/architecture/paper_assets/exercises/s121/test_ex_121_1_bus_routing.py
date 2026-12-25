"""Tests for Exercise 121.1: routing N-120's buses."""
from __future__ import annotations

import itertools
import math
import random

import pytest

from _exlib import load

m = load("ex_121_1_bus_routing")

# bus: (members in order, length from n120_electrical_snapshot.json at ec0a853)
BUSES = {
    "can_brain": (["brain", "limiter", "bms"], 1.332),
    "can_legs": (["limiter", "node_boot_l", "node_boot_r"], 4.291),
    "can_arms": (["limiter", "node_palm_l", "node_palm_r"], 5.171),
    "spi_imu_a": (["limiter", "imu_a"], 0.433),
    "spi_imu_b": (["limiter", "imu_b"], 0.458),
    "eth_radio": (["brain", "radio"], 0.192),
}
ESTOP = ["pdu", "estop_chest", "estop_wrist_l", "estop_wrist_r"]


@pytest.mark.parametrize("bus", sorted(BUSES))
def test_real_bus_lengths(bus):
    members, length = BUSES[bus]
    got = m.chain_length_m(m.bus_graph(m.CABLES, bus), members)
    assert got == pytest.approx(length, abs=6e-4)


def test_can_legs_by_hand():
    g = m.bus_graph(m.CABLES, "can_legs")
    assert m.route_m(g, "limiter", "node_boot_l") == pytest.approx(0.2110 + 1.3599)
    assert m.route_m(g, "node_boot_l", "node_boot_r") == pytest.approx(2 * 1.3599)


def test_estop_loop_is_closed_and_counts_every_cable_twice():
    g = m.bus_graph(m.CABLES, "estop")
    loop = m.chain_length_m(g, ESTOP, closed=True)
    assert loop == pytest.approx(9.0437, abs=6e-4)
    estop_cables = [c[3] for c in m.CABLES if "estop" in c[4]]
    assert loop == pytest.approx(2 * sum(estop_cables))
    assert m.chain_length_m(g, ESTOP) == pytest.approx(loop - (0.1922 + 1.6535))


def test_disconnected_and_absent_parts():
    g = m.bus_graph(m.CABLES, "can_legs")
    assert m.route_m(g, "limiter", "brain") is None          # brain is not on can_legs
    assert m.chain_length_m(g, ["limiter", "node_boot_l", "brain"]) is None
    assert m.route_m(g, "brain", "brain") == 0.0             # start == goal, though absent
    assert m.route_m({}, "a", "b") is None
    assert m.bus_graph(m.CABLES, "no_such_bus") == {}


def test_parallel_cables_and_single_member_chains():
    cables = [("x", "a", "b", 3.0, {"k"}), ("y", "a", "b", 1.0, {"k"}), ("z", "b", "c", 2.0, {"j"})]
    g = m.bus_graph(cables, "k")
    assert sorted(g["a"]) == [("b", 1.0), ("b", 3.0)] and "c" not in g
    assert m.route_m(g, "b", "a") == 1.0
    assert m.chain_length_m(g, ["a"]) == 0.0 and m.chain_length_m(g, ["a"], closed=True) == 0.0
    assert m.chain_length_m(g, ["a", "b"], closed=True) == 2.0


def test_a_longer_direct_cable_loses_to_a_shorter_detour():
    g = {"a": [("b", 1.0), ("c", 5.0)], "b": [("a", 1.0), ("c", 1.0)], "c": [("a", 5.0), ("b", 1.0)]}
    assert m.route_m(g, "a", "c") == 2.0


def _floyd(nodes, cables):
    d = {(u, v): (0.0 if u == v else math.inf) for u in nodes for v in nodes}
    for _n, a, b, w, _s in cables:
        d[a, b] = d[b, a] = min(d[a, b], w)
    for k, i, j in itertools.product(nodes, nodes, nodes):
        if d[i, k] + d[k, j] < d[i, j]:
            d[i, j] = d[i, k] + d[k, j]
    return d


def test_property_dijkstra_matches_floyd_warshall():
    rng = random.Random(1211)
    for _ in range(60):
        nodes = [f"n{i}" for i in range(rng.randint(2, 9))]
        cables = [(f"c{k}", rng.choice(nodes), rng.choice(nodes), rng.uniform(0.05, 3.0), {"bus"})
                  for k in range(rng.randint(0, 14))]
        g, d = m.bus_graph(cables, "bus"), _floyd(nodes, cables)
        for u, v in itertools.product(nodes, nodes):
            got = m.route_m(g, u, v)
            if math.isinf(d[u, v]):
                assert got is None
            else:
                assert got == pytest.approx(d[u, v])
        order = rng.sample(nodes, len(nodes))
        legs = [d[a, b] for a, b in zip(order + order[:1], order[1:] + order[:1])]
        want = sum(legs)
        got = m.chain_length_m(g, order, closed=True)
        assert got is None if math.isinf(want) else got == pytest.approx(want)
