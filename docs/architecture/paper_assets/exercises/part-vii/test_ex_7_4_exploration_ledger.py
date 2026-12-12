"""Tests for Exercise 7.4. Run: pytest docs/architecture/paper_assets/exercises/part-vii -k ex_7_4"""
from __future__ import annotations

import os
import random
from types import SimpleNamespace as NS

import pytest

from _exlib import load

m = load("ex_7_4_exploration_ledger")


def seq(*tools):
    return [m.Call(t, f"h{i}", True) for i, t in enumerate(tools)]


@pytest.mark.parametrize("tools, score", [
    (("read_file",) * 4, 4.0),                                           # §47.6 sequence 1
    (("read_file", "search_code"), 3.75),                                # sequence 2
    (("read_file", "list_dir"), 2.25),
    (("read_file", "search_code", "list_symbols"), 8.0),                 # sequence 3
    (("get_callers", "git_log", "read_file", "list_dir"), 13.75),        # sequence 4
    (("read_file", "read_file", "git_blame", "list_symbols"), 11.0),     # Session O
    (("read_file", "search_code", "get_callers", "git_blame", "list_symbols"), 25.5),  # Session G
    ((), 0.0),
])
def test_worked_scores(tools, score):
    assert m.diversity_score(seq(*tools)) == score


def test_worked_verdicts_against_floors():
    f = {c: m.floors_for(c) for c in ("simple", "moderate", "complex", "architectural")}
    table = {
        ("read_file",) * 4: (False, False, False, False),
        ("read_file", "search_code"): (True, False, False, False),
        ("read_file", "search_code", "list_symbols"): (True, True, False, False),
        ("get_callers", "git_log", "read_file", "list_dir"): (True, True, True, True),
    }
    for tools, want in table.items():
        got = tuple(m.evaluate(seq(*tools), f[c]).sufficient
                    for c in ("simple", "moderate", "complex", "architectural"))
        assert got == want, tools


def test_duplicates_and_hash_identity():
    ten = [m.Call("read_file", "same", True)] * 10
    assert m.diversity_score(ten) == 1.0
    assert m.diversity_score([m.Call("read_file", f"off{i}") for i in range(15)]) == 15.0
    # failed then the same call succeeding: weight once, category once
    pair = [m.Call("get_callers", "k", False), m.Call("get_callers", "k", True)]
    assert m.diversity_score(pair) == m.diversity_score([m.Call("get_callers", "k", True)]) == 2.5
    assert m.categories_covered(pair) == {m.CALL_GRAPH}


def test_failed_calls_score_but_never_cover():
    assert m.diversity_score([m.Call("get_callers", f"f{i}", False) for i in range(6)]) == 0.0
    cheap = seq("read_file", "list_dir", "list_symbols")
    assert m.diversity_score(cheap) == 6.0
    attacked = cheap + [m.Call("get_callers", "x", False)]
    assert m.diversity_score(attacked) == 11.0                       # past moderate and complex
    assert m.categories_covered(attacked) == {m.COMPREHENSION, m.DISCOVERY, m.STRUCTURE}
    assert m.evaluate(attacked, m.floors_for("complex")).sufficient
    # the proposed fix closes it
    assert m.diversity_score(attacked, score_failed_calls=False) == 6.0
    assert not m.evaluate(attacked, m.floors_for("moderate"), score_failed_calls=False).sufficient
    two = seq("read_file", "list_dir") + [m.Call("get_callers", "y", False)]
    assert m.evaluate(two, m.floors_for("simple")).sufficient
    assert not m.evaluate(two, m.floors_for("simple"), score_failed_calls=False).sufficient


def test_cap_applies_before_multiplier():
    calls = [m.Call("read_file", f"r{i}") for i in range(40)] + seq(
        "search_code", "get_callers", "list_symbols", "git_log")
    assert m.diversity_score(calls) == 45.0


def test_records_duck_typing():
    recs = [
        NS(tool_name="read_file", arguments_hash="a", status=None),
        NS(tool_name="read_file", arguments_hash="b", status="SUCCESS"),
        NS(tool_name="search_code", arguments_hash="c", status=NS(value="success")),
        NS(tool_name="get_callers", arguments_hash="d", status=NS(value="policy_denied")),
        NS(tool_name="git_log", arguments_hash=None, status="timeout"),
        NS(tool_name="Read_File", arguments_hash="e", status=None),
        NS(tool_name="read_file ", arguments_hash="f", status=None),
        NS(tool_name="bash", arguments_hash="g", status=None),
        NS(tool_name=None),
        NS(arguments_hash="h"),
        NS(tool_name="list_symbols"),                                 # no hash, no status
    ]
    calls = m.calls_from_records(recs)
    assert calls == [
        m.Call("read_file", "a", True), m.Call("read_file", "b", True),
        m.Call("search_code", "c", True), m.Call("get_callers", "d", False),
        m.Call("git_log", "", False), m.Call("list_symbols", "", True),
    ]
    assert m.calls_from_records(None) == []


def test_floors_normalisation_and_env():
    assert m.floors_for("light") == m.Floors("moderate", 8.0, 3, frozenset())
    assert m.floors_for(None).complexity == m.floors_for("").complexity == "moderate"
    assert m.floors_for(" Simple ") == m.Floors("simple", 3.5, 2, frozenset())
    arch = m.floors_for("ARCHITECTURAL")
    assert arch.required == {m.CALL_GRAPH, m.HISTORY} and arch.min_score == 11.0
    env = {"JARVIS_EXPLORATION_MIN_SCORE_COMPLEX": "abc",
           "JARVIS_EXPLORATION_MIN_CATEGORIES_COMPLEX": "1.5"}
    assert m.floors_for("complex", env) == m.Floors("complex", 10.0, 3, frozenset())
    env = {"JARVIS_EXPLORATION_MIN_SCORE_SIMPLE": "-2", "JARVIS_EXPLORATION_MIN_CATEGORIES_SIMPLE": "",
           "JARVIS_EXPLORATION_MIN_SCORE_MODERATE": "1"}
    f = m.floors_for("simple", env)
    assert f.min_score == -2.0 and f.min_categories == 2
    v = m.evaluate([], f)
    assert v.score_deficit == 0.0 and v.category_deficit == 2 and not v.sufficient


def test_verdict_reports_every_deficit():
    v = m.evaluate(seq("read_file", "read_file"), m.floors_for("architectural"))
    assert not v.sufficient
    assert v.score == 2.0 and v.score_deficit == 9.0 and v.category_deficit == 3
    assert v.covered == {m.COMPREHENSION} and v.missing == {m.CALL_GRAPH, m.HISTORY}
    ok = m.evaluate(seq("read_file", "search_code", "list_symbols"), m.floors_for("moderate"))
    assert ok.sufficient and ok.score_deficit == 0.0 and ok.category_deficit == 0 and not ok.missing


def _random_calls(rng, n):
    tools = list(m.TOOL_CATEGORY) + ["bash"]
    return [m.Call(rng.choice(tools), rng.choice("abcdef"), rng.random() < 0.7) for _ in range(n)]


def test_properties_on_random_ledgers():
    rng = random.Random(47)
    for _ in range(400):
        calls = _random_calls(rng, rng.randint(0, 25))
        s = m.diversity_score(calls)
        assert 0.0 <= s <= 45.0
        shuffled = calls[:]
        rng.shuffle(shuffled)
        assert m.diversity_score(shuffled) == s                     # order never matters
        assert m.categories_covered(shuffled) == m.categories_covered(calls)
        more = calls + _random_calls(rng, 1)
        assert m.diversity_score(more) >= s                         # adding a call never lowers it
        assert m.diversity_score(calls, score_failed_calls=False) <= s
        if not any(c.succeeded for c in calls):
            assert s == 0.0


# ---- oracle: the real module on the same records --------------------------------------------

@pytest.mark.oracle
def test_oracle_matches_exploration_engine(monkeypatch):
    ee = pytest.importorskip("backend.core.ouroboros.governance.exploration_engine")
    monkeypatch.delenv("JARVIS_EXPLORATION_LEDGER_LOAD_ADAPTED_CATEGORY_WEIGHTS", raising=False)
    monkeypatch.delenv("JARVIS_EXPLORATION_LEDGER_LOAD_ADAPTED_FLOORS", raising=False)
    assert {k: v.value for k, v in ee._TOOL_CATEGORY.items()} == m.TOOL_CATEGORY
    assert dict(ee._TOOL_WEIGHT) == m.TOOL_WEIGHT
    assert ee._BASE_SCORE_CAP == m.BASE_SCORE_CAP and ee._DUPLICATE_WEIGHT_FACTOR == m.DUPLICATE_WEIGHT_FACTOR
    for c, (s, n, req) in m.DEFAULT_FLOORS.items():
        d = ee._DEFAULT_FLOORS[c]
        assert (d["min_score"], d["min_categories"], {x.value for x in d["required_categories"]}) == (s, n, req)
    rng = random.Random(11)
    statuses = [None, "success", "SUCCESS", NS(value="success"), NS(value="timeout"), "exec_error"]
    tools = list(m.TOOL_CATEGORY) + ["bash", "Read_File", "edit_file"]
    envs = [{}, {"JARVIS_EXPLORATION_MIN_SCORE_SIMPLE": "1.0"},
            {"JARVIS_EXPLORATION_MIN_CATEGORIES_MODERATE": "x"},
            {"JARVIS_EXPLORATION_MIN_SCORE_COMPLEX": "12", "JARVIS_EXPLORATION_MIN_CATEGORIES_COMPLEX": "2"}]
    for i in range(300):
        recs = [NS(tool_name=rng.choice(tools), arguments_hash=rng.choice(["a", "b", "c", None]),
                   status=rng.choice(statuses)) for _ in range(rng.randint(0, 20))]
        env = envs[i % len(envs)]
        for k in [k for k in os.environ if k.startswith("JARVIS_EXPLORATION_MIN_")]:
            monkeypatch.delenv(k)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        cx = rng.choice(["simple", "moderate", "complex", "architectural", "trivial", "light", ""])
        real_l = ee.ExplorationLedger.from_records(recs)
        real_f = ee.ExplorationFloors.from_env(cx)
        real_v = ee.evaluate_exploration(real_l, real_f)
        mine_c = m.calls_from_records(recs)
        mine_v = m.evaluate(mine_c, m.floors_for(cx, env))
        assert [(c.tool_name, c.arguments_hash, c.succeeded) for c in real_l.calls] == \
               [(c.tool_name, c.arguments_hash, c.succeeded) for c in mine_c]
        assert (mine_v.sufficient, mine_v.score, mine_v.score_deficit, mine_v.category_deficit) == \
               (real_v.sufficient, real_v.score, real_v.score_deficit, real_v.category_deficit)
        assert mine_v.covered == {c.value for c in real_v.categories_covered}
        assert mine_v.missing == {c.value for c in real_v.missing_categories}
