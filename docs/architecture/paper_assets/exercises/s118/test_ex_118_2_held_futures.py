"""Tests for Exercise 118.2. Run: pytest docs/architecture/paper_assets/exercises/s118 -k ex_118_2"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_118_2_held_futures")

IN = {"/w/a.py": "d1", "/w/b.py": "d2"}


def test_only_classes_a_and_b_are_prepared():
    s = m.FutureStore(4.0)
    assert s.prepare("f1", "c", "A", 0.5, 0, 60, IN) is True
    assert s.prepare("f2", "c", "B", 0.5, 0, 60, IN) is True
    for i, cls in enumerate(["C", "D", "E", "F", "b", "", "unknown"]):
        assert s.prepare(f"x{i}", "c", cls, 0.1, 0, 60, IN) is False
    assert s.held() == {"f1", "f2"} and s.used_gb == pytest.approx(1.0)
    with pytest.raises(ValueError):
        s.prepare("f1", "c", "A", 0.1, 0, 60, IN)            # still held
    for gb, life in ((0, 60), (-1, 60), (0.1, 0)):
        with pytest.raises(ValueError):
            s.prepare("z", "c", "A", gb, 0, life, IN)
    with pytest.raises(ValueError):
        m.FutureStore(0)


def test_memory_is_a_stop_and_never_evicts():
    s = m.FutureStore(4.0)
    assert s.prepare("a", "c1", "B", 3.0, 0, 100, IN)
    assert not s.prepare("b", "c1", "B", 1.5, 1, 100, IN)    # 4.5 > 4: refused
    assert s.held() == {"a"}                                 # a was not evicted for it
    assert s.prepare("c", "c1", "B", 1.0, 2, 100, IN)        # exactly 4.0 fits
    assert not s.prepare("d", "c2", "A", 0.01, 3, 100, IN)
    assert s.prepare("d", "c2", "A", 0.01, 100, 100, IN)     # a has expired at 100: room again
    assert s.held() == {"c", "d"} and s.used_gb == pytest.approx(1.01)


def test_expiry_order_boundary_and_lazy_deletion():
    s = m.FutureStore(10)
    s.prepare("late", "c1", "A", 1, 0, 30, IN)
    s.prepare("early", "c2", "A", 1, 0, 10, IN)
    s.prepare("tie", "c3", "A", 1, 0, 10, IN)
    s.prepare("used", "c4", "A", 1, 0, 5, IN)
    assert s.commit("used", 1, IN).status == m.COMMITTED
    assert s.expire(9.999) == []
    assert s.expire(10) == ["early", "tie"]                  # alive only while now < expires_at
    s.prepare("early", "c2", "A", 1, 11, 100, IN)            # the id is reused
    assert s.expire(40) == ["late"]                          # the old deadline does not touch it
    assert s.held() == {"early"} and s.used_gb == 1
    assert s.commit("early", 111, IN).status == m.GONE       # expired before the signal


def test_commit_checks_every_digest_and_closes_the_card():
    s = m.FutureStore(10)
    for fid in ("o1", "o2", "o3"):
        s.prepare(fid, "card", "B", 1, 0, 60, IN)
    s.prepare("other", "card2", "B", 1, 0, 60, IN)
    out = s.commit("o2", 5, IN)
    assert out == m.Outcome(m.COMMITTED, (), ("o1", "o2", "o3"))
    assert s.held() == {"other"}
    assert s.commit("o2", 6, IN).status == m.GONE            # used once
    assert s.commit("o1", 6, IN).status == m.GONE            # siblings vanished
    s.prepare("p", "card3", "B", 1, 7, 60, {"/w/a.py": "d1", "/w/c.py": "d3", "/w/b.py": "d2"})
    out = s.commit("p", 8, {"/w/a.py": "d1", "/w/b.py": "CHANGED"})
    assert out == m.Outcome(m.STALE, ("/w/b.py", "/w/c.py"), ("p",))   # c.py is missing now
    s.prepare("q", "card4", "B", 1, 9, 60, IN)
    assert s.commit("q", 10, IN, autosave_open=True).status == m.PLACED_BESIDE
    s.prepare("r", "card5", "B", 1, 11, 60, IN)
    stale_beside = s.commit("r", 12, {}, autosave_open=True)
    assert stale_beside.status == m.STALE                    # a stale input wins over autosave
    assert s.held() == {"other"} and s.used_gb == 1


def test_stop_deletes_everything_and_resume_needs_owner_proof():
    s = m.FutureStore(10)
    s.prepare("a", "c1", "A", 1, 0, 60, IN)
    s.prepare("b", "c2", "B", 2, 0, 60, IN)
    assert s.stop() == ["a", "b"]
    assert s.held() == frozenset() and s.used_gb == 0.0
    assert not s.prepare("c", "c3", "A", 1, 1, 60, IN)
    assert s.commit("a", 1, IN).status == m.GONE
    assert s.resume(owner_proof=False) is False
    assert not s.prepare("c", "c3", "A", 1, 2, 60, IN)
    assert s.resume(owner_proof=True) is True
    assert s.prepare("c", "c3", "A", 1, 3, 60, IN)
    assert s.expire(1000) == ["c"]                           # nothing left over from before the stop


def test_discard_test_is_a_symmetric_difference():
    before = {"file:/w/a": "d1", "clipboard": "x", "recent": ("a",), "window:9": None}
    assert m.discard_test(before, dict(before)) == set()
    after = {"file:/w/a": "d1", "clipboard": "y", "recent": ("a",), "conn:443": "open"}
    assert m.discard_test(before, after) == {"clipboard", "window:9", "conn:443"}
    assert m.discard_test({}, {}) == set()


def _random_step(s, model, rng, now):
    """One random prepare or commit on the store and on the model; returns the new model."""
    fid, card = f"f{rng.randrange(12)}", f"c{rng.randrange(4)}"
    if rng.random() < 0.6 and fid not in model:
        cls, gb, life = rng.choice("ABCDEF"), rng.choice([0.25, 0.5, 1.0, 2.0]), rng.choice([1, 4, 9])
        want = cls in "AB" and sum(v[2] for v in model.values()) + gb <= 3.0 + 1e-9
        assert s.prepare(fid, card, cls, gb, now, life, IN) is want
        if want:
            model[fid] = (card, now + life, gb)
        return model
    out = s.commit(fid, now, IN)
    if fid not in model:
        assert out.status == m.GONE
        return model
    c = model[fid][0]
    assert out == m.Outcome(m.COMMITTED, (), tuple(sorted(f for f, v in model.items() if v[0] == c)))
    return {f: v for f, v in model.items() if v[0] != c}


def test_random_operations_against_a_simple_model():
    rng = random.Random(118_2)
    for _ in range(60):
        s, model, now = m.FutureStore(3.0), {}, 0.0
        for _ in range(80):
            now += rng.choice([0, 0.5, 1, 3])
            model = {f: v for f, v in model.items() if now < v[1]}          # expiry
            model = _random_step(s, model, rng, now)
            assert s.held() == set(model)
            assert s.used_gb == pytest.approx(sum(v[2] for v in model.values()))


@pytest.mark.oracle
def test_oracle_lifetime_boundary_matches_the_consent_receipt():
    """The store's 'alive while now < expires_at' is the merged Receipt's 'now < until'
    (consent_lattice.py:139-148), and both are used once (:150-155)."""
    cl = pytest.importorskip("backend.core.consent_lattice")
    rng = random.Random(1182)
    for _ in range(200):
        life = rng.choice([1.0, 2.5, 10.0])
        now = rng.choice([0.0, life / 2, life - 1e-6, life, life + 1e-6, 2 * life])
        rec = cl.Receipt({"dg": {cl.RISK_APPROVAL}}, "verified_owner", life)
        s = m.FutureStore(1.0)
        s.prepare("f", "card", "A", 0.5, 0.0, life, {"p": "dg"})
        first = s.commit("f", now, {"p": "dg"}).status != m.GONE
        assert first is rec.consume(cl.RISK_APPROVAL, "dg", "verified_owner", now=now)
        again = s.commit("f", now, {"p": "dg"}).status != m.GONE
        assert again is rec.consume(cl.RISK_APPROVAL, "dg", "verified_owner", now=now) is False
