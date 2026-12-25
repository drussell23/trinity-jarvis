"""Tests for Exercise 121.3: who can reach a thruster."""
from __future__ import annotations

import random

from _exlib import load

m = load("ex_121_3_thrust_reach")



def real():
    """The real data graph (built per test, so a starter fails each test rather than collection)."""
    return m.data_edges(m.BUSES)


def test_buses_are_cliques():
    graph = real()
    assert graph["brain"] == {"limiter", "bms", "radio"}
    assert graph["node_boot_l"] == {"limiter", "node_boot_r"}
    assert graph["limiter"] == {"brain", "bms", "imu_a", "imu_b", *m.NODES}
    assert all(v not in n for v, n in graph.items())
    assert m.data_edges([]) == {}


def test_brain_reaches_no_node_without_the_limiter():
    graph = real()
    assert m.brain_reaches_thrust(graph) == []
    assert m.reachable(graph, "brain", "limiter") == {"brain", "bms", "radio"}
    assert set(m.NODES) <= m.reachable(graph, "brain", "bms")


def test_a_shortcut_bus_is_caught():
    shortcut = m.data_edges(m.BUSES + [("diag", ["brain", "node_boot_l"])])
    assert m.brain_reaches_thrust(shortcut) == ["node_boot_l", "node_boot_r"]   # boot_r over can_legs
    added = m.data_edges([(n, list(ms) + (["node_palm_r"] if n == "can_brain" else [])) for n, ms in m.BUSES])
    assert m.brain_reaches_thrust(added) == ["node_palm_l", "node_palm_r"]
    assert m.isolating_parts(added) == set()


def test_reachable_edges():
    graph = real()
    assert m.reachable({}, "a", "b") == {"a"}
    assert m.reachable({"a": {"b"}, "b": {"a"}}, "a", "a") == {"a", "b"}
    assert "limiter" not in m.reachable(graph, "imu_a", "limiter")


def test_articulation_points_of_the_real_graph():
    graph = real()
    assert m.articulation_points(graph) == {"limiter", "brain"}      # brain cuts off only the radio
    assert m.isolating_parts(graph) == {"limiter"}


def test_articulation_small_cases():
    path = {"a": {"b"}, "b": {"a", "c"}, "c": {"b"}}
    assert m.articulation_points(path) == {"b"}
    tri = {"a": {"b", "c"}, "b": {"a", "c"}, "c": {"a", "b"}}
    assert m.articulation_points(tri) == set()
    star = {"h": {"x", "y", "z"}, "x": {"h"}, "y": {"h"}, "z": {"h"}}
    assert m.articulation_points(star) == {"h"}                     # a DFS root with three children
    two = {**path, "p": {"q"}, "q": {"p"}, "lone": set()}
    assert m.articulation_points(two) == {"b"}


def _components(edges, gone=None):
    left, count = set(edges) - {gone}, 0
    while left:
        count += 1
        left -= m.reachable({k: v for k, v in edges.items() if k != gone}, left.pop(), gone)
    return count


def test_property_tarjan_matches_brute_force():
    rng = random.Random(1213)
    for _ in range(200):
        names = [f"v{i}" for i in range(rng.randint(1, 10))]
        buses = [("b%d" % k, rng.sample(names, rng.randint(1, min(3, len(names))))) for k in range(rng.randint(0, 9))]
        edges = m.data_edges(buses)
        for v in names:
            edges.setdefault(v, set())
        base = _components(edges)
        brute = {v for v in edges if _components(edges, v) > base}
        assert m.articulation_points(edges) == brute


def test_property_isolating_parts_are_cut_vertices():
    rng = random.Random(12131)
    for _ in range(100):
        names = ["brain", "limiter", *m.NODES] + [f"x{i}" for i in range(rng.randint(0, 5))]
        buses = [("b%d" % k, rng.sample(names, rng.randint(2, 3))) for k in range(rng.randint(1, 8))]
        edges = m.data_edges(buses)
        if not set(m.NODES) & m.reachable(edges, "brain", "nobody"):
            continue
        assert m.isolating_parts(edges) <= m.articulation_points(edges)
