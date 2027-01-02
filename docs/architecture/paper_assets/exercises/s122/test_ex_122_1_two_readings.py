"""Tests for Exercise 122.1: two readings of one list."""
from __future__ import annotations

import copy

import pytest

from _exlib import load

m = load("ex_122_1_two_readings")


def as_tuple(counts):
    return tuple(counts[s] for s in "MBPDNU")


def test_the_moves_give_table_122_1():
    before = copy.deepcopy(m.DEC23)
    new = m.apply_moves(m.DEC23, m.MOVED)
    assert m.DEC23 == before
    assert as_tuple(new["CK"]) == (40, 0, 43, 12, 13, 0)
    assert as_tuple(new["NS"]) == (28, 0, 15, 4, 7, 0)
    assert as_tuple(new["MEM"]) == (29, 0, 26, 6, 16, 0)
    assert as_tuple(m.overall(m.DEC23)) == (70, 6, 78, 35, 49, 1)
    assert as_tuple(m.overall(new)) == (97, 0, 84, 22, 36, 0)


def test_the_kept_rows_are_the_whole_difference():
    ours = m.apply_moves(m.DEC23, m.MOVED)
    theirs = m.apply_moves(ours, m.KEPT)
    assert as_tuple(m.overall(theirs)) == (98, 0, 75, 24, 42, 0)
    assert len(m.MOVED) + len(m.KEPT) == 62
    assert m.disagreement(m.overall(ours), m.overall(theirs)) == 9      # fewer than the eleven rows


def test_bad_rows_are_refused():
    with pytest.raises(ValueError):
        m.apply_moves(m.DEC23, [("CK", 1, "M", "P"), ("CK", 1, "P", "M")])
    with pytest.raises(ValueError):
        m.apply_moves(m.DEC23, [("NS", 1, "U", "M")])


def test_disagreement_is_symmetric_and_checks_size():
    a = dict(M=3, B=0, P=1, D=0, N=0, U=0)
    b = dict(M=1, B=0, P=1, D=1, N=1, U=0)
    assert m.disagreement(a, b) == m.disagreement(b, a) == 2
    assert m.disagreement(a, a) == 0
    with pytest.raises(ValueError):
        m.disagreement(a, dict(b, U=1))
