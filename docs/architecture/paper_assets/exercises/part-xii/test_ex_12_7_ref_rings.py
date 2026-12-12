"""Tests for Exercise 12.7. Run: pytest docs/architecture/paper_assets/exercises/part-xii -k ex_12_7"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_12_7_ref_rings")


@pytest.mark.parametrize("raw, want", [
    (None, 50), ("", 50), ("   ", 50), ("abc", 50), ("3.5", 50), (" 12 ", 12),
    ("0", 1), ("-5", 1), ("10000", 10_000), ("10001", 10_000), ("7", 7),
])
def test_capacity_from_env(raw, want):
    assert m.capacity_from_env(raw, *m.TOOL_SIZE) == want


def test_refs_are_monotonic_through_eviction_and_clear():
    evicted = []
    r = m.RefRing("t-", 3, on_evict=lambda ref, v: evicted.append(ref))
    refs = [r.add(f"body{i}") for i in range(5)]
    assert refs == ["t-1", "t-2", "t-3", "t-4", "t-5"]
    assert r.refs() == ("t-3", "t-4", "t-5") and evicted == ["t-1", "t-2"]
    assert r.get("t-1") is None and r.get("t-4") == "body3" and r.get(4) is None
    r.clear()
    assert len(r) == 0 and evicted == ["t-1", "t-2"]          # clear is not eviction
    assert r.add("again") == "t-6" and r.get("t-1") is None   # never t-1 again
    assert m.RefRing("x-", 0).add("a") == "x-1" and len(m.RefRing("x-", -3)) == 0


def test_replace_keeps_eviction_order_and_pop_removes():
    r = m.RefRing("d-", 3)
    a, b, c = r.add(1), r.add(2), r.add(3)
    assert r.replace(a, 10) and not r.replace("d-99", 0)
    r.add(4)                                  # evicts a, the oldest, even though it was just replaced
    assert r.get(a) is None and r.refs() == (b, c, "d-4")
    assert r.pop(b) == 2 and r.pop(b) is None and r.next_seq == 5


def test_ref_safety_on_random_traces():
    """A ref, once issued, resolves to its own entry or to nothing — never to another entry."""
    rng = random.Random(925)
    r = m.RefRing("t-", 7)
    owner = {}
    for step in range(5000):
        x = rng.random()
        if x < 0.5:
            tok = ("tok", step)
            owner[r.add((tok, 0))] = tok
        elif x < 0.7 and owner:
            ref = rng.choice(list(owner))
            cur = r.get(ref)
            if cur is not None:
                r.replace(ref, (cur[0], cur[1] + 1))
        elif x < 0.85 and owner:
            r.pop(rng.choice(list(owner)))
        elif x < 0.86:
            r.clear()
        for ref, tok in owner.items():
            v = r.get(ref)
            assert v is None or v[0] == tok
        assert len(r) <= 7 and len(set(owner)) == len(owner)


def test_op_block_lifecycle():
    ob = m.OpBlocks(capacity=10)
    ref = ob.start("op-a")
    assert ref == "o-1" and ob.start("op-a") == "o-1"         # idempotent while buffering
    assert ob.append("op-a", "⏺ Read(x.py)") and ob.append("op-a", None)
    assert not ob.append("op-z", "nope")
    done = ob.commit("op-a", "✅ complete")
    assert done["state"] == "committed" and done["lines"] == ("⏺ Read(x.py)", "") and done["summary"] == "✅ complete"
    assert not ob.append("op-a", "late") and ob.commit("op-a", "x") is None
    assert ob.start("op-a") == "o-2"                          # a retry gets a fresh ref
    assert [b["ref"] for b in ob.find_by_op("op-a")] == ["o-1", "o-2"]
    assert ob.mark_expanded("o-1")["state"] == "expanded"
    assert ob.mark_expanded("o-1")["state"] == "expanded"
    assert ob.mark_expanded("o-2")["state"] == "buffering"    # never BUFFERING -> EXPANDED
    assert ob.mark_expanded("o-77") is None
    assert ob.discard("op-a")["ref"] == "o-2" and ob.lookup("o-2") is None and ob.discard("op-a") is None
    assert ob.start("") is None and ob.start(None) is None and ob.start(7) == "o-3"
    assert ob.active() == ("7",)


def test_eviction_of_an_in_flight_block_prunes_only_its_own_index():
    ob = m.OpBlocks(capacity=2)
    ob.start("long")                       # o-1, still running
    ob.start("b"); ob.commit("b", "ok")    # o-2
    ob.start("c")                          # o-3 evicts o-1 although it is in flight
    assert ob.lookup("o-1") is None and "long" not in ob.active()
    assert not ob.append("long", "lost line") and ob.commit("long", "x") is None
    ob2 = m.OpBlocks(capacity=1)
    ob2.start("a"); ob2.commit("a", "")    # o-1 committed
    ob2.start("a")                         # o-2 evicts committed o-1: the index of a must survive
    assert ob2.active() == ("a",) and ob2.append("a", "fine")


def test_diff_outcomes_freeze_once_terminal():
    d = m.Diffs(capacity=2)
    a = d.add("op-1")
    assert d.outcome(a) == "pending"
    assert d.mark_applied(a, "bogus") == "pending"            # coerced, still open
    assert d.mark_applied(a, "  SUPERSEDED ") == "superseded"
    assert d.mark_applied(a, "applied") == "superseded"       # frozen
    b = d.add("op-2"); d.add("op-3")
    assert d.mark_applied(a, "applied") is None and d.refs() == (b, "d-3")


def test_expand_routes_by_prefix():
    tools, diffs, ops = m.RefRing("t-", 5), m.Diffs(), m.OpBlocks()
    t = tools.add("full body")
    dref = diffs.add("op-1")
    ops.start("op-1"); ops.commit("op-1", "s1")
    ops.start("op-1")                                          # o-2 buffering
    assert m.expand("  ", tools, diffs, ops) == ("summary", None)
    assert m.expand(f" {t} ", tools, diffs, ops) == ("tool", "full body")
    assert m.expand("t-9", tools, diffs, ops) == ("tool", None)
    assert m.expand(dref, tools, diffs, ops) == ("diff", "pending")
    kind, blk = m.expand("o-1", tools, diffs, ops)
    assert kind == "op" and blk["state"] == "expanded"
    assert m.expand("q-3", tools, diffs, ops) == ("other", None)
    kind, blk = m.expand("op-1", tools, diffs, ops)            # newest block of the op id
    assert blk["ref"] == "o-2" and blk["state"] == "buffering"
    assert m.expand("op-", tools, diffs, ops) == ("op", None)  # exact match only, no prefix search


# ---- oracle: the real stores on random traces --------------------------------------------------

@pytest.mark.oracle
def test_oracle_capacity_parsers(monkeypatch):
    trs = pytest.importorskip("backend.core.ouroboros.battle_test.tool_render_store")
    obb = pytest.importorskip("backend.core.ouroboros.battle_test.op_block_buffer")
    da = pytest.importorskip("backend.core.ouroboros.battle_test.diff_archive")
    for mod, env, size in [(trs, trs.STORE_SIZE_ENV_VAR, m.TOOL_SIZE), (obb, obb.BUFFER_SIZE_ENV_VAR, m.OP_SIZE),
                           (da, da.ARCHIVE_SIZE_ENV_VAR, m.DIFF_SIZE)]:
        for raw in [None, "", " ", "x", "2.5", "0", "-1", "3", " 40 ", "999999"]:
            if raw is None:
                monkeypatch.delenv(env, raising=False)
            else:
                monkeypatch.setenv(env, raw)
            assert mod._read_capacity_from_env() == m.capacity_from_env(raw, *size), (env, raw)
    assert (trs.REF_PREFIX, obb.REF_PREFIX, da.REF_PREFIX) == (m.TOOL_PREFIX, m.OP_PREFIX, m.DIFF_PREFIX)
    assert tuple(s.value for s in obb.OpBlockState) == (m.BUFFERING, m.COMMITTED, m.EXPANDED)
    assert tuple(o.value for o in da.DiffOutcome) == m.DIFF_OUTCOMES


@pytest.mark.oracle
def test_oracle_body_store_and_diff_archive():
    trs = pytest.importorskip("backend.core.ouroboros.battle_test.tool_render_store")
    da = pytest.importorskip("backend.core.ouroboros.battle_test.diff_archive")
    rng = random.Random(4)
    real, mine = trs.BoundedBodyStore(capacity=5, spine_kind=None), m.RefRing("t-", 5)
    rdiff, mdiff = da.DiffArchive(capacity=4), m.Diffs(capacity=4)
    for i in range(800):
        x = rng.random()
        if x < 0.45:
            assert real.store(op_id="op", round_index=0, tool_name="bash", body=f"b{i}").ref == mine.add(f"b{i}")
        elif x < 0.5:
            real.clear(); mine.clear()
        elif x < 0.7:
            assert rdiff.add(op_id="op", risk_tier="safe_auto", file_paths=["a.py"], diff_text="").ref == mdiff.add("op")
        else:
            ref = f"d-{rng.randint(1, i + 1)}"
            out = rng.choice(list(m.DIFF_OUTCOMES) + ["APPLIED ", "weird", None])
            r = rdiff.mark_applied(ref, out)
            assert (None if r is None else r.apply_outcome.value) == mdiff.mark_applied(ref, out)
        assert real.all_refs() == mine.refs() and rdiff.all_refs() == mdiff.refs()
        for ref in mine.refs():
            assert real.lookup(ref).body == mine.get(ref)
        for ref in mdiff.refs():
            assert rdiff.lookup(ref).apply_outcome.value == mdiff.outcome(ref)


@pytest.mark.oracle
def test_oracle_op_block_buffer():
    obb = pytest.importorskip("backend.core.ouroboros.battle_test.op_block_buffer")
    rng = random.Random(8)
    for cap in (1, 3, 6):
        real, mine = obb.OpBlockBuffer(capacity=cap), m.OpBlocks(capacity=cap)
        for i in range(1500):
            op = rng.choice(["op-a", "op-b", "op-c", "op-d", ""])
            x = rng.random()
            if x < 0.3:
                r = real.start_op(op)
                assert (None if r is None else r.ref) == mine.start(op)
            elif x < 0.6:
                assert real.append(op, f"line{i}") == mine.append(op, f"line{i}")
            elif x < 0.75:
                r, w = real.commit(op, f"sum{i}"), mine.commit(op, f"sum{i}")
                assert (None if r is None else r.ref) == (None if w is None else w["ref"])
            elif x < 0.85:
                r, w = real.discard_active(op), mine.discard(op)
                assert (None if r is None else r.ref) == (None if w is None else w["ref"])
            else:
                ref = f"o-{rng.randint(1, i + 1)}"
                r, w = real.mark_expanded(ref), mine.mark_expanded(ref)
                assert (None if r is None else r.state.value) == (None if w is None else w["state"])
            assert real.all_refs() == mine.refs()
            assert real.active_op_ids() == mine.active()
            for ref in mine.refs():
                rb, wb = real.lookup(ref), mine.lookup(ref)
                assert (rb.op_id, rb.lines, rb.summary_line, rb.state.value) == \
                       (wb["op_id"], wb["lines"], wb["summary"], wb["state"])
