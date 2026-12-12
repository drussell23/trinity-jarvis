"""Tests for Exercise 3.2. Run: pytest docs/architecture/paper_assets/exercises/part-iii -k ex_3_2"""
from __future__ import annotations

import hashlib
import json
import random
from datetime import datetime, timezone

import pytest

from _exlib import load

m = load("ex_3_2_hash_chain")

TABLE = {"CLASSIFY": {"ROUTE", "POSTMORTEM"}, "ROUTE": {"PLAN", "POSTMORTEM"},
         "PLAN": {"GENERATE", "POSTMORTEM"}, "GENERATE": {"POSTMORTEM"}, "POSTMORTEM": set()}


def test_compute_hash_is_canonical_sha256():
    d = {"b": 1, "a": [1, 2], "c": None}
    want = hashlib.sha256(json.dumps(d, sort_keys=True).encode()).hexdigest()
    assert m.compute_hash(d) == want
    assert m.compute_hash({"c": None, "a": [1, 2], "b": 1}) == want          # order-free
    t = datetime(2026, 11, 6, 12, 0, tzinfo=timezone.utc)
    assert m.compute_hash({"t": t}) == hashlib.sha256(json.dumps({"t": str(t)}).encode()).hexdigest()
    assert len(m.compute_hash({})) == 64


def test_genesis_and_advance_link_up():
    g = m.genesis(op_id="op-1", phase="CLASSIFY", risk_tier=None)
    assert g["previous_hash"] is None and g["context_hash"] == m.hash_of_state(g)
    r = m.advance(g, "ROUTE", TABLE, risk_tier="SAFE_AUTO")
    assert r["phase"] == "ROUTE" and r["risk_tier"] == "SAFE_AUTO"
    assert r["previous_hash"] == g["context_hash"]
    assert r["context_hash"] == m.hash_of_state(r) != g["context_hash"]
    assert g["phase"] == "CLASSIFY" and g["risk_tier"] is None                # input untouched
    assert m.verify_chain([g, r]) is None
    with pytest.raises(ValueError):
        m.genesis(phase="CLASSIFY", context_hash="x")


def test_illegal_transitions_fail_closed():
    g = m.genesis(phase="CLASSIFY")
    with pytest.raises(ValueError, match="^Illegal phase transition"):
        m.advance(g, "GENERATE", TABLE)
    pm = m.advance(g, "POSTMORTEM", TABLE)
    with pytest.raises(ValueError, match="^Illegal phase transition"):
        m.advance(pm, "CLASSIFY", TABLE)                                       # terminal
    with pytest.raises(ValueError, match="^Illegal phase transition"):
        m.advance(m.genesis(phase="UNKNOWN"), "ROUTE", TABLE)
    with pytest.raises(ValueError):
        m.advance(g, "ROUTE", TABLE, previous_hash="forged")


def test_the_replace_without_rehash_pattern_is_detected():
    # plan_runner.py:299-303 does replace(ctx, implementation_plan=..., previous_hash=ctx.context_hash)
    g = m.genesis(phase="CLASSIFY")
    r = m.advance(g, "ROUTE", TABLE)
    p = m.advance(r, "PLAN", TABLE)
    bad = dict(p, implementation_plan="{...}", previous_hash=p["context_hash"])
    assert bad["context_hash"] == p["context_hash"]            # stored hash is the predecessor's
    assert m.verify_chain([g, r, p, bad]) == (3, "hash_mismatch")
    nxt = m.advance(bad, "GENERATE", TABLE)
    # The link from the bad state onward looks fine, and dropping the bad state hides it.
    assert m.verify_chain([g, r, p, nxt]) is None


def test_verify_reports_first_fault_and_its_kind():
    g = m.genesis(phase="CLASSIFY", n=0)
    r = m.advance(g, "ROUTE", TABLE)
    p = m.advance(r, "PLAN", TABLE)
    assert m.verify_chain([]) is None
    assert m.verify_chain([p]) is None                         # a suffix verifies
    assert m.verify_chain([g, p]) == (1, "broken_link")
    tampered = dict(r, n=1)
    assert m.verify_chain([g, tampered, p]) == (1, "hash_mismatch")
    # A forged state with a correct own hash but the wrong link is a broken link.
    forged = dict(r, previous_hash="0" * 64)
    forged["context_hash"] = m.hash_of_state(forged)
    assert m.verify_chain([g, forged]) == (1, "broken_link")


def test_random_chains_and_single_field_tampering():
    rng = random.Random(32)
    path = ["ROUTE", "PLAN", "GENERATE", "POSTMORTEM"]
    for _ in range(60):
        chain = [m.genesis(phase="CLASSIFY", seed=rng.random())]
        for ph in path[: rng.randint(1, 4)]:
            chain.append(m.advance(chain[-1], ph, TABLE, **{f"f{rng.randint(0, 3)}": rng.randint(0, 9)}))
        assert m.verify_chain(chain) is None
        assert len({s["context_hash"] for s in chain}) == len(chain)
        i = rng.randrange(len(chain))
        t = list(chain)
        t[i] = dict(t[i], seed=-1.0)
        assert m.verify_chain(t) == (i, "hash_mismatch")


@pytest.mark.oracle
def test_agrees_with_real_operation_contexts():
    oc = pytest.importorskip("backend.core.ouroboros.governance.op_context")
    import dataclasses
    rng = random.Random(7)
    for _ in range(20):
        d = {f"k{rng.randint(0, 50)}": rng.choice([1, "x", None, [1, 2], {"z": 1.5}]) for _ in range(6)}
        assert m.compute_hash(d) == oc._compute_hash(d)

    def as_state(c):
        return {**oc._context_to_hash_dict(c), "context_hash": c.context_hash}

    t0 = datetime(2026, 11, 6, tzinfo=timezone.utc)
    P = oc.OperationPhase
    c0 = oc.OperationContext.create(target_files=("a.py",), description="d", op_id="op-ex32", _timestamp=t0)
    c1 = c0.advance(P.ROUTE, _timestamp=t0)
    c2 = c1.advance(P.CONTEXT_EXPANSION, _timestamp=t0)
    c3 = c2.advance(P.PLAN, _timestamp=t0, terminal_reason_code="")
    states = [as_state(c) for c in (c1, c2, c3)]
    assert m.verify_chain(states) is None                     # every link advance() builds verifies
    assert all(s["context_hash"] == m.hash_of_state(s) for s in states)
    bad = dataclasses.replace(c3, implementation_plan="{}", previous_hash=c3.context_hash)
    assert m.verify_chain(states + [as_state(bad)]) == (3, "hash_mismatch")
    with pytest.raises(ValueError, match="^Illegal phase transition"):
        c1.advance(P.APPLY)
