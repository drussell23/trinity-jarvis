"""Tests for Exercise 119.1. Run: pytest docs/architecture/paper_assets/exercises/s119 -k ex_119_1"""
from __future__ import annotations

import itertools
import random

from _exlib import load

m = load("ex_119_1_gate_cover")

PAID, PRIME = "voice_brain_lane.paid_call", "prime_client.post"
LEAN = "lean_loop.screencapture_fallback"


def is_path(graph, path):
    return all(b in set(graph.get(a, ())) for a, b in zip(path, path[1:]))


def model_pairs(graph, sources, sinks, gates):
    """The simple model: enumerate every simple path by DFS (exponential, fine for small graphs)."""
    gates, out = set(gates), set()

    def dfs(node, seen, src):
        if node in gates:
            return
        if node in sinks:
            out.add((src, node))
        for nxt in set(graph.get(node, ())):
            if nxt not in seen:
                dfs(nxt, seen | {nxt}, src)
    for s in sources:
        dfs(s, {s}, s)
    return out


def brute_min(graph, sources, sinks, gates, fixed):
    nodes = sorted((m.nodes_of(graph) | set(sources) | set(sinks)) - set(gates) - set(fixed))
    for k in range(len(nodes) + 1):
        for extra in itertools.combinations(nodes, k):
            if not model_pairs(graph, sources, set(sinks), set(gates) | set(extra)):
                return k
    return None


def random_graph(rng, n):
    names = [f"n{i}" for i in range(n)]
    graph = {v: tuple(w for w in names if w != v and rng.random() < 0.3) for v in names}
    sources = rng.sample(names, rng.randint(1, min(3, n)))
    sinks = rng.sample(names, rng.randint(1, min(3, n)))
    gates = [v for v in names if rng.random() < 0.15]
    fixed = [v for v in names if rng.random() < 0.15]
    return graph, sources, sinks, gates, fixed


def test_after_71356_every_capture_is_covered():
    assert m.ungated_pairs(m.AFTER_71356, m.CAPTURES, m.EXITS, [m.GATE]) == set()
    assert m.min_extra_gates(m.AFTER_71356, m.CAPTURES, m.EXITS, [m.GATE]) == frozenset()


def test_before_71356_lean_loop_reaches_the_paid_seam():
    assert m.ungated_pairs(m.BEFORE_71356, m.CAPTURES, m.EXITS, [m.GATE]) == {(LEAN, PAID)}
    path = m.shortest_ungated_path(m.BEFORE_71356, LEAN, PAID, [m.GATE])
    assert path == [LEAN, "lean_loop.messages", PAID]


def test_min_cut_nearest_the_sources_and_at_the_exit():
    # One extra gate suffices; of the minimum sets, the one nearest the sources is the capture itself.
    assert m.min_extra_gates(m.BEFORE_71356, m.CAPTURES, m.EXITS, [m.GATE]) == frozenset({LEAN})
    # With no gate at all, the exit is the only cut of size one.
    assert m.min_extra_gates(m.BEFORE_71356, m.CAPTURES, m.EXITS) == frozenset({PAID})
    # A new capture wired straight to the exit: if the exit is fixed, two gates are needed.
    g = dict(m.BEFORE_71356, **{"new.capture": (PAID,)})
    srcs = m.CAPTURES + ("new.capture",)
    assert m.min_extra_gates(g, srcs, m.EXITS, [m.GATE]) == frozenset({PAID})
    assert m.min_extra_gates(g, srcs, m.EXITS, [m.GATE], fixed=[PAID]) == frozenset({LEAN, "new.capture"})


def test_impossible_and_trivial_cases():
    g = {"s": ("t",)}
    assert m.min_extra_gates(g, ["s"], ["t"], fixed=["s", "t"]) is None
    assert m.min_extra_gates(g, ["s"], ["t"], fixed=["s"]) == frozenset({"t"})
    assert m.shortest_ungated_path(g, "s", "t", ["s"]) is None
    assert m.shortest_ungated_path(g, "t", "s", []) is None
    assert m.ungated_pairs(g, ["s"], ["t"], ["t"]) == set()


def test_zero_length_path_and_unknown_nodes():
    assert m.ungated_pairs({}, ["x"], ["x"], []) == {("x", "x")}
    assert m.shortest_ungated_path({}, "x", "x", []) == ["x"]
    assert m.min_extra_gates({}, ["x"], ["x"]) == frozenset({"x"})
    assert m.ungated_pairs({}, ["x"], ["y"], []) == set()


def test_diamond_chain_has_many_paths_and_a_cut_of_one():
    # k diamonds in a row: 2**k paths, every one through the joints; the first joint after the source.
    g, prev = {}, "s"
    for i in range(10):
        a, b, j = f"a{i}", f"b{i}", f"j{i}"
        g[prev], g[a], g[b] = (a, b), (j,), (j,)
        prev = j
    assert m.ungated_pairs(g, ["s"], [prev], []) == {("s", prev)}
    assert len(m.shortest_ungated_path(g, "s", prev, [])) == 21
    assert m.min_extra_gates(g, ["s"], [prev]) == frozenset({"s"})
    assert m.min_extra_gates(g, ["s"], [prev], fixed=["s"]) == frozenset({"j0"})


def test_random_graphs_against_path_enumeration():
    rng = random.Random(119)
    for _ in range(150):
        graph, sources, sinks, gates, fixed = random_graph(rng, rng.randint(2, 7))
        assert m.ungated_pairs(graph, sources, sinks, gates) == model_pairs(graph, sources, set(sinks), gates)
        for s in sources:
            for t in sinks:
                path = m.shortest_ungated_path(graph, s, t, gates)
                if (s, t) in model_pairs(graph, [s], {t}, gates):
                    assert path[0] == s and path[-1] == t and is_path(graph, path)
                    assert not set(path) & set(gates)
                else:
                    assert path is None


def test_random_graphs_min_cut_against_brute_force():
    rng = random.Random(7119)
    for _ in range(120):
        graph, sources, sinks, gates, fixed = random_graph(rng, rng.randint(2, 6))
        got = m.min_extra_gates(graph, sources, sinks, gates, fixed)
        want = brute_min(graph, sources, sinks, gates, fixed)
        if want is None:
            assert got is None
        else:
            assert got is not None and len(got) == want
            assert not got & (set(gates) | set(fixed))
            assert not m.ungated_pairs(graph, sources, sinks, set(gates) | got)
