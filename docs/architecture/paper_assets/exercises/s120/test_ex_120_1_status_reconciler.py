"""Tests for Exercise 120.1. Run: pytest docs/architecture/paper_assets/exercises/s120 -k ex_120_1"""
from __future__ import annotations

import random
import re
from pathlib import Path

import pytest

from _exlib import load

m = load("ex_120_1_status_reconciler")
S = m.STATUSES


def as_tuple(d):
    return tuple(d[s] for s in S)


def paper_rows():
    rows = []
    for key in ("cockpit", "north_star", "memory_sovereign"):
        rows += m.rows_from_tables(m.DEC9[key], m.CHANGES[key], prefix=f"{key}-")
    return rows


def test_all_212_reach_the_verified_totals():
    rows = paper_rows()
    assert len(rows) == 212
    assert as_tuple(m.tally(rows, "old")) == (33, 30, 48, 27, 73, 1)
    assert as_tuple(m.tally(rows, "new")) == (64, 6, 69, 23, 49, 1)


def test_each_set_matches_table_120_20_and_its_move_count():
    for key, moved in (("cockpit", 32), ("north_star", 12), ("memory_sovereign", 16)):
        rows = m.rows_from_tables(m.DEC9[key], m.CHANGES[key], prefix=key)
        assert m.tally(rows, "new") == m.DEC23[key]
        assert sum(m.transitions(rows).values()) == moved
    with pytest.raises(ValueError):
        m.tally(paper_rows(), "both")


def test_transitions_reproduce_table_120_22():
    t = m.transitions(paper_rows())
    assert t == {(m.BUILT, m.MERGED): 21, (m.NOT_STARTED, m.PARTLY): 15, (m.BUILT, m.PARTLY): 7,
                 (m.NOT_STARTED, m.MERGED): 6, (m.PARTLY, m.MERGED): 4, (m.DESIGN, m.PARTLY): 3,
                 (m.NOT_STARTED, m.BUILT): 3, (m.DESIGN, m.BUILT): 1}
    assert sum(t.values()) == 60


def test_matrix_margins_and_diagonal():
    rows = paper_rows()
    mat = m.matrix(rows)
    assert [sum(r) for r in mat] == list(as_tuple(m.tally(rows, "old")))
    assert [sum(c) for c in zip(*mat)] == list(as_tuple(m.tally(rows, "new")))
    assert sum(mat[i][i] for i in range(len(S))) == 152
    with pytest.raises(ValueError):
        m.matrix(rows, order=S[:-1])                     # the unverified item has no column


def test_backward_depends_on_the_declared_order():
    rows = paper_rows()
    got = m.moves_against(rows)
    assert got["backward"] == [] and got["unranked"] == []
    assert len(got["sideways"]) == 7                     # built, not merged -> partly done
    strict = dict(m.RANK, **{m.BUILT: 3, m.MERGED: 4})   # a total order: built above partly
    got = m.moves_against(rows, strict)
    assert len(got["backward"]) == 7 and got["sideways"] == []
    assert all(r.old == m.BUILT and r.new == m.PARTLY for r in rows if r.item in set(got["backward"]))


def test_unranked_and_unmoved_rows():
    rows = [m.Row("a", m.UNVERIFIED, m.MERGED), m.Row("b", m.UNVERIFIED, m.UNVERIFIED),
            m.Row("c", m.MERGED, m.PARTLY)]
    assert m.moves_against(rows) == {"backward": ["c"], "sideways": [], "unranked": ["a"]}


def test_apply_changes_and_the_stricter_reading():
    all_dec9 = m.tally(paper_rows(), "old")
    moves = m.transitions(paper_rows())
    verified = m.apply_changes(all_dec9, moves)
    assert as_tuple(verified) == (64, 6, 69, 23, 49, 1)
    assert as_tuple(m.apply_changes(verified, m.STRICTER)) == (64, 6, 62, 24, 55, 1)
    with pytest.raises(ValueError):
        m.apply_changes({m.MERGED: 1}, {(m.MERGED, m.PARTLY): 2})
    with pytest.raises(ValueError):
        m.apply_changes({"done": 1}, {})


def test_rows_from_tables_rejects_impossible_tables():
    with pytest.raises(ValueError):
        m.rows_from_tables({m.BUILT: 2}, {(m.BUILT, m.MERGED): 3})
    with pytest.raises(ValueError):
        m.rows_from_tables({m.BUILT: 2}, {(m.BUILT, m.BUILT): 1})
    with pytest.raises(ValueError):
        m.rows_from_tables({"finished": 2}, {})
    rows = m.rows_from_tables({m.BUILT: 2, m.MERGED: 1}, {(m.BUILT, m.MERGED): 1}, prefix="x")
    assert [r.item for r in rows] == ["x1", "x2", "x3"]
    assert len({r.item for r in paper_rows()}) == 212


def test_random_rows_agree_with_a_simple_model():
    rng = random.Random(120_1)
    for _ in range(200):
        rows = [m.Row(f"r{i}", rng.choice(S), rng.choice(S)) for i in range(rng.randint(0, 40))]
        old, new = m.tally(rows, "old"), m.tally(rows, "new")
        assert m.apply_changes(old, m.transitions(rows)) == new
        mat = m.matrix(rows)
        assert [sum(r) for r in mat] == list(as_tuple(old))
        assert [sum(c) for c in zip(*mat)] == list(as_tuple(new))
        rank = {s: rng.randint(0, 3) for s in S if rng.random() < 0.85}
        got = m.moves_against(rows, rank)
        back = sorted(r.item for r in rows if r.old != r.new and r.old in rank and r.new in rank
                      and rank[r.new] < rank[r.old])
        assert got["backward"] == back
        moved = sum(1 for r in rows if r.old != r.new)
        assert moved >= len(got["backward"]) + len(got["sideways"]) + len(got["unranked"])


PAPER = Path(__file__).resolve().parents[3] / "OV_RESEARCH_PAPER_2026-04-16.md"


def table(name):
    text = PAPER.read_text(encoding="utf-8")
    body = text.split(f"<!-- table {name} -->", 1)[1].split("</div>", 1)[0]
    return [[c.strip().strip("*") for c in line.strip().strip("|").split("|")]
            for line in body.splitlines() if line.startswith("| ") and not line.startswith("|---")]


@pytest.mark.oracle
def test_constants_match_the_paper_tables():
    if not PAPER.is_file():
        pytest.skip("the paper is not beside the exercises")
    words = {w.lower(): w for w in S}
    for old, new, *counts in table("120-22")[1:-1]:
        for key, n in zip(("cockpit", "north_star", "memory_sovereign"), counts[:3]):
            assert m.CHANGES[key].get((words[old], words[new]), 0) == int(n)
    names = {"Cockpit": "cockpit", "North Star": "north_star", "Memory Sovereign": "memory_sovereign"}
    for row in table("120-21"):
        hit = re.match(r"(Cockpit|North Star|Memory Sovereign), \d+: (9 December|verified 23 December)", row[0])
        if hit:
            want = m.DEC9 if hit.group(2) == "9 December" else m.DEC23
            assert as_tuple(want[names[hit.group(1)]]) == tuple(int(c) for c in row[1:7])
