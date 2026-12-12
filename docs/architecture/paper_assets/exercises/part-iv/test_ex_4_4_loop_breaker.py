"""Tests for Exercise 4.4. Run: pytest docs/architecture/paper_assets/exercises/part-iv -k ex_4_4"""
from __future__ import annotations

import random
from difflib import SequenceMatcher

import pytest

from _exlib import load

m = load("ex_4_4_loop_breaker")

P = "backend/core/ouroboros/governance/phase_runners/"


def rf(path):
    return [("read_file", {"path": path})]


def test_signature_is_canonical():
    a = [("search_code", {"pattern": "Foo", "file_glob": "*.py"}), ("read_file", {"path": "A.py"})]
    b = list(reversed(a))
    assert m.call_signature(a) == m.call_signature(b) == \
        "read_file(path=a.py)|search_code(file_glob=*.py,pattern=foo)"
    assert m.call_signature([("bash", {"command": "ls    -la\n\t x "})]) == "bash(command=ls -la x )"
    assert m.call_signature([]) == ""
    assert m.call_signature([("t", {2: "x", 10: "y"})]) == "t(10=y,2=x)"     # keys sorted as strings


def test_three_identical_rounds_trip_and_the_window_is_not_cleared():
    br = m.LoopBreaker()
    assert [br.observe(rf("a.py")) for _ in range(3)] == [False, False, True]
    assert br.observe(rf("a.py")) is True          # one more similar round: an instant eject


def test_empty_rounds_are_ignored_not_recorded():
    br = m.LoopBreaker()
    assert br.observe(rf("a.py")) is False
    assert br.observe([]) is False
    assert br.observe(rf("a.py")) is False         # the empty round did not fill the window
    assert br.observe(rf("a.py")) is True


def test_different_tools_never_trip():
    br = m.LoopBreaker()
    seq = [rf("a.py"), [("list_dir", {"path": "a.py"})], rf("a.py")]
    assert [br.observe(r) for r in seq] == [False, False, False]


def test_distinct_sibling_reads_look_like_repetition():
    # §19.5 Edge cases: three different files, all pairwise above 0.9
    br = m.LoopBreaker()
    out = [br.observe(rf(P + n)) for n in ("generate_runner.py", "validate_runner.py", "apply_runner.py")]
    assert out == [False, False, True]


def test_only_consecutive_pairs_are_compared():
    a, b, c = "src/aaaa.py", "src/aabb.py", "src/bbbb.py"
    sa, sb, sc = (m.call_signature(rf(x)) for x in (a, b, c))
    assert SequenceMatcher(None, sa, sb).ratio() >= 0.9 and SequenceMatcher(None, sb, sc).ratio() >= 0.9
    assert SequenceMatcher(None, sa, sc).ratio() < 0.9
    br = m.LoopBreaker()
    assert [br.observe(rf(x)) for x in (a, b, c)] == [False, False, True]


def test_reset_and_window_parameters():
    br = m.LoopBreaker()
    for _ in range(3):
        br.observe(rf("a.py"))
    br.reset()
    assert [br.observe(rf("a.py")) for _ in range(3)] == [False, False, True]
    br2 = m.LoopBreaker(window=1)                  # clamped to 2
    assert [br2.observe(rf("a.py")) for _ in range(2)] == [False, True]
    br3 = m.LoopBreaker(threshold=1.0)
    assert [br3.observe(rf(x)) for x in ("a.py", "a.py", "b.py")] == [False, False, False]


def _model(rounds, window=3, thr=0.9):
    """A direct reading of the definition, recomputed from scratch each round."""
    hist, out = [], []
    for calls in rounds:
        sig = m.call_signature(calls)
        if not calls or not sig:
            out.append(False)
            continue
        hist.append((frozenset(n for n, _ in calls), sig))
        w = hist[-window:]
        out.append(len(w) == window and all(
            x[0] == y[0] and SequenceMatcher(None, x[1], y[1]).ratio() >= thr for x, y in zip(w, w[1:])))
    return out


def _random_rounds(rng, n):
    rounds = []
    for _ in range(n):
        k = rng.randint(0, 2)
        rounds.append([(rng.choice(["read_file", "list_dir"]), {"path": rng.choice(["a.py", "ab.py", "b.py", "src/a.py"])})
                       for _ in range(k)])
    return rounds


def test_breaker_matches_the_definition_on_random_rounds():
    rng = random.Random(44)
    for _ in range(300):
        rounds = _random_rounds(rng, 12)
        br = m.LoopBreaker()
        assert [br.observe(r) for r in rounds] == _model(rounds)


@pytest.mark.oracle
def test_agrees_with_the_real_breaker(monkeypatch):
    clb = pytest.importorskip("backend.core.ouroboros.governance.cognitive_loop_breaker")
    te = pytest.importorskip("backend.core.ouroboros.governance.tool_executor")
    for var in ("JARVIS_VENOM_LOOP_BREAKER_ENABLED", "JARVIS_VENOM_LOOP_BREAKER_WINDOW",
                "JARVIS_VENOM_LOOP_BREAKER_SIMILARITY"):
        monkeypatch.delenv(var, raising=False)
    rng = random.Random(45)
    for _ in range(300):
        rounds = _random_rounds(rng, 12)
        ours, real = m.LoopBreaker(), clb.SemanticLoopBreaker()
        for r in rounds:
            calls = [te.ToolCall(name=n, arguments=dict(a)) for n, a in r]
            assert m.call_signature(r) == clb.call_signature(calls)
            assert ours.observe(r) == real.observe(calls)
