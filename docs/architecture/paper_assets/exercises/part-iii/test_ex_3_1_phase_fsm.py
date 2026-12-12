"""Tests for Exercise 3.1. Run: pytest docs/architecture/paper_assets/exercises/part-iii -k ex_3_1"""
from __future__ import annotations

import copy
import random

import pytest

from _exlib import load

m = load("ex_3_1_phase_fsm")


def closed():
    return m.close_table(m.FORWARD, m.TERMINALS)


def test_close_adds_every_terminal_to_every_non_terminal():
    t = closed()
    assert t["VERIFY"] == {"VISUAL_VERIFY"} | set(m.TERMINALS)     # the VERIFY -> CANCELLED incident
    assert t["CLASSIFY"] == {"ROUTE", "COMPLETE", "CANCELLED", "EXPIRED", "POSTMORTEM"}
    for p in m.TERMINALS:
        assert t[p] == set()


def test_close_does_not_mutate_and_is_idempotent():
    before = copy.deepcopy(m.FORWARD)
    t = closed()
    assert m.FORWARD == before
    t["CLASSIFY"].add("APPLY")                       # the result must not share sets with the input
    assert m.FORWARD["CLASSIFY"] == {"ROUTE"}
    assert m.close_table(closed(), m.TERMINALS) == closed()


def test_verify_accepts_closed_and_rejects_open_tables():
    m.verify_closed(closed(), m.TERMINALS)
    with pytest.raises(ValueError, match="CLASSIFY"):
        m.verify_closed(m.FORWARD, m.TERMINALS)      # the raw table has no escapes at all
    old_verify = closed()
    old_verify["VERIFY"] = {"VISUAL_VERIFY", "COMPLETE"}   # the hand-maintained bug: no CANCELLED
    with pytest.raises(ValueError, match="VERIFY"):
        m.verify_closed(old_verify, m.TERMINALS)
    bad = closed()
    bad["POSTMORTEM"] = {"CLASSIFY"}                 # a terminal that is not a dead end
    with pytest.raises(ValueError, match="POSTMORTEM"):
        m.verify_closed(bad, m.TERMINALS)
    partial = closed()
    partial["GATE"].discard("EXPIRED")
    with pytest.raises(ValueError, match="GATE"):
        m.verify_closed(partial, m.TERMINALS)


def test_is_legal():
    t = closed()
    assert m.is_legal(t, "ROUTE", "GENERATE")        # legal, although no runner takes it (§8.3 drift 2)
    assert not m.is_legal(t, "ROUTE", "APPLY")
    assert m.is_legal(t, "VISUAL_VERIFY", "VALIDATE_RETRY")
    assert not m.is_legal(t, "COMPLETE", "POSTMORTEM")
    assert not m.is_legal(t, "NOT_A_PHASE", "COMPLETE")


def test_cycles_of_the_real_table():
    comps = m.cyclic_components(closed())
    assert comps == [
        frozenset({"APPLY", "APPROVE", "GATE", "VALIDATE_RETRY", "VERIFY", "VISUAL_VERIFY"}),
        frozenset({"GENERATE_RETRY"}),
    ]
    # Terminal injection adds no cycle: terminals are sinks.
    assert m.cyclic_components(m.FORWARD) == comps


def test_cycles_small_cases():
    assert m.cyclic_components({"a": {"b"}, "b": set()}) == []
    assert m.cyclic_components({"a": {"a"}}) == [frozenset({"a"})]
    assert m.cyclic_components({"a": {"b"}, "b": {"c"}, "c": {"a", "d"}, "d": {"e"}, "e": {"d"}}) == [
        frozenset({"a", "b", "c"}), frozenset({"d", "e"})]


def test_shortest_paths():
    assert m.shortest_path(m.FORWARD, "CLASSIFY", "VERIFY") == [
        "CLASSIFY", "ROUTE", "GENERATE", "VALIDATE", "GATE", "APPLY", "VERIFY"]
    assert m.shortest_path(closed(), "CLASSIFY", "POSTMORTEM") == ["CLASSIFY", "POSTMORTEM"]
    # GENERATE is a cut vertex: no path reaches VALIDATE without it.
    assert m.shortest_path(m.FORWARD, "CLASSIFY", "VALIDATE", avoid={"GENERATE"}) is None
    assert m.shortest_path(m.FORWARD, "VISUAL_VERIFY", "APPLY") == ["VISUAL_VERIFY", "VALIDATE_RETRY", "GATE", "APPLY"]
    assert m.shortest_path(m.FORWARD, "COMPLETE", "CLASSIFY") is None
    assert m.shortest_path(m.FORWARD, "GATE", "GATE") == ["GATE"]
    assert m.shortest_path(m.FORWARD, "CLASSIFY", "GENERATE", avoid={"CLASSIFY"}) == ["CLASSIFY", "ROUTE", "GENERATE"]


def _reach(g, s):
    seen, stack = {s}, [s]
    while stack:
        v = stack.pop()
        for w in g.get(v, ()):
            if w not in seen:
                seen.add(w)
                stack.append(w)
    return seen


def test_random_graphs_against_reachability_model():
    rng = random.Random(31)
    for _ in range(150):
        nodes = [f"n{i}" for i in range(rng.randint(1, 9))]
        g = {v: {w for w in nodes if rng.random() < 0.22} for v in nodes}
        reach = {v: _reach(g, v) for v in nodes}
        # Model: u, v share a component iff each reaches the other.
        want = set()
        for v in nodes:
            comp = frozenset(w for w in nodes if w in reach[v] and v in reach[w])
            if len(comp) > 1 or v in g[v]:
                want.add(comp)
        assert set(m.cyclic_components(g)) == want
        assert m.cyclic_components(g) == sorted(want, key=lambda c: sorted(c))
        s, d = rng.choice(nodes), rng.choice(nodes)
        p = m.shortest_path(g, s, d)
        if d not in reach[s]:
            assert p is None
        else:
            assert p[0] == s and p[-1] == d
            assert all(b in g[a] for a, b in zip(p, p[1:]))
            # BFS distance model
            dist, frontier, k = {s: 0}, [s], 0
            while frontier:
                k += 1
                nxt = [w for v in frontier for w in g[v] if w not in dist]
                for w in nxt:
                    dist.setdefault(w, k)
                frontier = list(dict.fromkeys(nxt))
            assert len(p) - 1 == dist[d]


@pytest.mark.oracle
def test_agrees_with_the_real_phase_table():
    oc = pytest.importorskip("backend.core.ouroboros.governance.op_context")
    assert m.PHASES == tuple(p.name for p in oc.OperationPhase)
    assert m.TERMINALS == frozenset(p.name for p in oc.TERMINAL_PHASES)
    real = {p.name: {q.name for q in s} for p, s in oc.PHASE_TRANSITIONS.items()}
    assert m.close_table(m.FORWARD, m.TERMINALS) == real
    m.verify_closed(real, m.TERMINALS)
    assert {c for c in m.cyclic_components(real)} == {
        frozenset({"APPLY", "APPROVE", "GATE", "VALIDATE_RETRY", "VERIFY", "VISUAL_VERIFY"}),
        frozenset({"GENERATE_RETRY"})}
    # is_legal agrees with advance() on every ordered pair, from a real context per phase.
    import dataclasses
    from datetime import datetime, timezone
    t0 = datetime(2026, 11, 6, tzinfo=timezone.utc)
    base = oc.OperationContext.create(target_files=("a.py",), description="d", op_id="op-ex31", _timestamp=t0)
    for src in oc.OperationPhase:
        ctx = dataclasses.replace(base, phase=src)
        for dst in oc.OperationPhase:
            try:
                ctx.advance(dst, _timestamp=t0)
                ok = True
            except ValueError:
                ok = False
            assert ok == m.is_legal(real, src.name, dst.name), (src.name, dst.name)
