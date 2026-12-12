"""Tests for Exercise 3.4. Run: pytest docs/architecture/paper_assets/exercises/part-iii -k ex_3_4"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_3_4_differential")
A, M = m.AdapterResult, m.MultiResult


def red(name, *ids, timed_out=False, fc="test"):
    return A(name, False, fc, len(ids), tuple(ids), timed_out)


def multi(*rs):
    rs = tuple(rs)
    return M(all(r.passed for r in rs), rs, next((r for r in rs if not r.passed), None))


def test_budget_slice():
    assert m.baseline_budget_s(100) == 30.0
    assert m.baseline_budget_s(10) == 5.0          # the floor
    assert m.baseline_budget_s(3) == 3.0           # never more than what remains
    assert m.baseline_budget_s(-4) == 0.0
    assert m.baseline_budget_s(100, fraction=2.0) == 90.0    # fraction clamped to 0.9
    assert m.baseline_budget_s(1000, fraction=0.0) == 50.0   # ... and to 0.05


def test_names():
    assert m.test_name("tests/t.py::Cls::test_x[p-1]") == "test_x"
    assert m.test_name("tests/t.py::test_y") == "test_y"
    assert m.test_name("test_z") == "test_z"
    assert m.acceptance_names("fix test_alpha and xtest_no, then test_b2_c.", [" sym ", "", "test_k"]) == \
        frozenset({"test_alpha", "test_b2_c", "sym", "test_k"})
    assert m.acceptance_names("", ()) == frozenset()


def test_baseline_ignores_passed_and_timed_out_adapters():
    b = multi(red("py", "t::a", "t::b", ""), red("js", "j::c", timed_out=True), A("go", True))
    assert m.baseline_from(b) == frozenset({"t::a", "t::b"})
    assert m.baseline_from(multi(A("py", True))) == frozenset()


def test_ambient_only_failure_passes():
    run = multi(red("py", "t.py::test_old[1]", "t.py::test_old[2]"))
    out, ignored = m.apply_differential(run, frozenset({"t.py::test_old[1]", "t.py::test_old[2]", "t.py::other"}))
    assert out.passed and out.dominant_failure is None
    assert ignored == ("t.py::test_old[1]", "t.py::test_old[2]")
    a = out.adapter_results[0]
    assert (a.passed, a.failure_class, a.failed, a.failed_tests) == (True, "none", 0, ())


def test_one_residual_keeps_the_whole_adapter_red():
    run = multi(red("py", "t::amb", "t::new"))
    out, ignored = m.apply_differential(run, frozenset({"t::amb"}))
    assert out is run and ignored == ()


def test_protected_acceptance_test_is_never_ambient():
    run = multi(red("py", "t.py::test_fix_me[a]"))
    out, ignored = m.apply_differential(run, frozenset({"t.py::test_fix_me[a]"}),
                                        protected=m.acceptance_names("make test_fix_me pass"))
    assert out is run and not out.passed and ignored == ()


def test_identity_cases_and_timeouts():
    run = multi(red("py", "t::a", timed_out=True))
    assert m.apply_differential(run, frozenset({"t::a"})) == (run, ())       # a hang is never ambient
    green = multi(A("py", True))
    assert m.apply_differential(green, frozenset({"x"}))[0] is green
    r = multi(red("py", "t::a"))
    assert m.apply_differential(r, frozenset())[0] is r
    assert m.apply_differential(multi(red("py")), frozenset({"t::a"}))[0].passed is False   # no ids: kept


def test_mixed_adapters_recompute_dominant():
    run = multi(red("js", "j::amb", fc="build"), red("py", "p::new"))
    out, ignored = m.apply_differential(run, frozenset({"j::amb"}))
    assert ignored == ("j::amb",)
    assert not out.passed and out.dominant_failure.adapter == "py"
    assert out.adapter_results[0].passed and out.adapter_results[1] == run.adapter_results[1]


def test_random_against_set_model():
    rng = random.Random(34)
    ids = [f"t{i}.py::test_{c}[{k}]" for i in range(3) for c in "abc" for k in range(2)]
    for _ in range(500):
        rs = []
        for name in ("py", "js", "sh")[: rng.randint(1, 3)]:
            if rng.random() < 0.25:
                rs.append(A(name, True))
            else:
                rs.append(red(name, *rng.sample(ids, rng.randint(0, 4)), timed_out=rng.random() < 0.15))
        run = multi(*rs)
        base = frozenset(rng.sample(ids, rng.randint(0, 8)))
        prot = frozenset(rng.sample(["test_a", "test_b", "test_c", "zz"], rng.randint(0, 2)))
        out, ignored = m.apply_differential(run, base, prot)
        # Model: an adapter is cleared iff it is red, not timed out, has ids, and F <= B with no protected name.
        expect_cleared = [not r.passed and not r.timed_out and bool(r.failed_tests)
                          and all(t in base and m.test_name(t) not in prot for t in r.failed_tests)
                          for r in run.adapter_results] if base and not run.passed else [False] * len(rs)
        assert [o.passed and not r.passed for o, r in zip(out.adapter_results, run.adapter_results)] == expect_cleared
        assert set(ignored) <= base
        assert out.passed == all(o.passed for o in out.adapter_results)
        assert run.passed <= out.passed                                      # never turns a pass into a fail
        assert m.apply_differential(out, base, prot)[1] == ()                # idempotent


@pytest.mark.oracle
def test_agrees_with_the_real_gate(monkeypatch):
    dv = pytest.importorskip("backend.core.ouroboros.governance.differential_validation")
    monkeypatch.delenv("JARVIS_DIFFERENTIAL_VALIDATE_BUDGET_FRACTION", raising=False)
    monkeypatch.delenv("JARVIS_DIFFERENTIAL_VALIDATE_MIN_S", raising=False)
    for rem in (-1, 0, 2, 5, 10, 16.7, 100, 1530):
        assert m.baseline_budget_s(rem) == dv.baseline_budget_s(rem)
    rng = random.Random(340)
    ids = [f"tests/t{i}.py::C::test_{c}[{k}]" for i in range(2) for c in "ab" for k in range(2)]
    for nid in ids + ["x::y", "plain", "a::b::test_q [z]"]:
        assert m.test_name(nid) == dv._test_name(nid)
    for d in ("fix test_a and test_b_2", "nothing", "test_x,test_y"):
        assert m.acceptance_names(d, ["s1", " "]) == dv.acceptance_names(d, ["s1", " "])
    for _ in range(400):
        rs = tuple(A(n, True) if rng.random() < 0.2 else red(n, *rng.sample(ids, rng.randint(0, 3)),
                                                              timed_out=rng.random() < 0.1)
                   for n in ("py", "js")[: rng.randint(1, 2)])
        run = multi(*rs)
        base = frozenset(rng.sample(ids, rng.randint(0, 6)))
        prot = rng.sample(["test_a", "test_b"], rng.randint(0, 1))
        assert m.apply_differential(run, base, prot) == dv.apply_differential(run, base, protected=prot)
