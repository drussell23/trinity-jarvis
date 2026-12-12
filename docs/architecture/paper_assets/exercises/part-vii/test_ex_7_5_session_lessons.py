"""Tests for Exercise 7.5. Run: pytest docs/architecture/paper_assets/exercises/part-vii -k ex_7_5"""
from __future__ import annotations

import ast
import inspect
import random
import textwrap
import threading
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from _exlib import load

m = load("ex_7_5_session_lessons")


@pytest.mark.parametrize("code, kind", [
    ("verify_regression", "code"), ("change_engine_error", "infra"), ("change_engine_failed", "code"),
    ("generation_TIMEOUT", "infra"), (None, "code"), ("", "code"), ("over_budget_x", "infra"),
    ("human_active_on_target", "code"), ("rate_limited_429", "infra"), ("blast_radius_breach", "code"),
    ("infrastructure_failed", "infra"),
])
def test_lesson_type(code, kind):
    assert m.lesson_type(code) == kind


def test_outcome_text():
    assert m.outcome_text(True, "Fix thing 1", ["backend/x/providers.py"], None) == \
        "[OK] Fix thing 1 (providers.py)"
    long = "D" * 100
    assert m.outcome_text(True, long, ["a/b/c.py", "d.py", "e.py"], None) == f"[OK] {'D' * 80} (c.py, d.py)"
    assert m.outcome_text(False, long, ["x.py"], "Verify_Regression", "Post-apply tests regressed.") == \
        f"[FAIL:Verify_Regression] {'D' * 60} (x.py) — Post-apply tests regressed."
    assert m.outcome_text(False, "d", [], None, "Unknown failure.") == "[FAIL:unknown] d () — Unknown failure."


def test_cap_is_fifo_and_has_a_floor():
    s = m.SessionLessons()
    assert s.cap == 20
    for i in range(25):
        s.add("code", f"L{i}")
    assert [t for _, t in s.lessons] == [f"L{i}" for i in range(5, 25)]
    small = m.SessionLessons(max_lessons=2)
    assert small.cap == 5
    for i in range(7):
        small.add("infra", f"x{i}")
    assert [t for _, t in small.lessons] == [f"x{i}" for i in range(2, 7)]
    snap = small.lessons
    snap.append(("code", "mutated"))
    assert len(small.lessons) == 5                                     # a copy, not the buffer


def test_prompt_section_filters_infra_and_renders_headings():
    s = m.SessionLessons()
    assert s.prompt_section() == "" and s.prompt_section(lean=False) == ""
    s.add("infra", "[FAIL:change_engine_error] a (a.py) — Patch application failed.")
    assert s.prompt_section() == ""                                    # only infra: no heading
    s.add("code", "[OK] b (b.py)")
    s.add("code", "[REJECTED] c")
    body = "- [OK] b (b.py)\n- [REJECTED] c"
    assert s.prompt_section() == "## Session Lessons\n\n" + body
    assert s.prompt_section(lean=False) == (
        "## Session Lessons (from prior operations this session)\n\n"
        "Use these to avoid repeating mistakes and build on successes:\n\n" + body)


def test_seven_outcomes_from_the_probe():
    s = m.SessionLessons()
    for i, (ok, code) in enumerate([(True, None), (False, "verify_regression"),
                                    (False, "change_engine_error"), (False, "change_engine_failed"),
                                    (False, "infrastructure_failed"), (False, "human_active_on_target"),
                                    (False, "blast_radius_breach")], start=1):
        s.record_outcome(ok, f"Fix thing {i}", ["providers.py"], code, "c")
    assert [k for k, _ in s.lessons] == ["code", "code", "infra", "code", "infra", "code", "code"]
    assert s.prompt_section().count("\n- ") == 5                       # five code lines
    assert s.counters == (1, 1, 6, 0)


def test_fresh_session_never_clears():
    s = m.SessionLessons()
    assert s.record_outcome(True, "ok", ["a.py"]) is False
    cleared = [s.record_outcome(False, f"f{i}", ["a.py"], "verify_regression") for i in range(40)]
    assert not any(cleared)
    assert s.counters == (1, 1, 40, 0) and len(s.lessons) == 20       # pre 100 %, post 0 %, kept


def test_forced_counters_clear_and_roll_the_window():
    s = m.SessionLessons()
    s.add("code", "x")
    s.add("code", "y")
    s.force_counters(before=4, before_ok=3, after=9, after_ok=5)
    assert s.record_outcome(False, "f", ["a.py"], "verify_regression") is True   # 5/10 < 3/4
    assert s.lessons == [] and s.counters == (10, 5, 0, 0)
    s.record_outcome(True, "ok", ["a.py"])                             # buffer len 1: pre window
    assert s.counters == (11, 6, 0, 0)


def test_guard_and_interval():
    s = m.SessionLessons()
    s.add("code", "x")
    s.force_counters(before=2, before_ok=2, after=9, after_ok=0)
    assert s.record_outcome(False, "f", ["a.py"], "x") is False        # post < pre but before < 3
    assert len(s.lessons) == 2 and s.counters == (2, 2, 10, 0)
    s.force_counters(before=5, before_ok=5, after=7, after_ok=0)
    assert s.record_outcome(False, "f", ["a.py"], "x") is False        # 8 is not a multiple of 10
    t = m.SessionLessons(check_interval=4)
    t.add("code", "x")
    t.force_counters(before=3, before_ok=3, after=3, after_ok=3)
    # after becomes 4, a multiple of 4: post 3/4 < pre 3/3 and before >= 3, so it clears
    assert t.record_outcome(False, "f", ["a.py"], "x") is True
    assert t.lessons == [] and t.counters == (4, 3, 0, 0)


def test_direct_writer_first_leaves_before_at_zero():
    s = m.SessionLessons()
    s.add("code", "[REJECTED] human said no")
    s.record_outcome(True, "ok", ["a.py"])
    assert s.counters == (0, 0, 1, 1)


def test_random_sessions_keep_the_invariants():
    rng = random.Random(49)
    codes = [None, "verify_regression", "change_engine_error", "budget_exceeded", "x"]
    for _ in range(200):
        s = m.SessionLessons(max_lessons=rng.randint(1, 12), check_interval=rng.randint(1, 5))
        appended = []
        for _ in range(rng.randint(0, 80)):
            if rng.random() < 0.2:
                text = f"[REJECTED] {len(appended)}"
                s.add("code", text)
            else:
                ok = rng.random() < 0.5
                assert s.record_outcome(ok, f"op{len(appended)}", ["p/a.py"], rng.choice(codes)) is False
                text = s.lessons[-1][1]
            appended.append(text)
            assert s.counters[0] <= 1                                  # Exercise 7.7: before <= 1
            assert [t for _, t in s.lessons] == appended[-s.cap:]      # never cleared, FIFO cap


# ---- oracle -------------------------------------------------------------------------------

@pytest.fixture
def orch_mod(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    return pytest.importorskip("backend.core.ouroboros.governance.orchestrator")


@pytest.mark.oracle
def test_oracle_constants_from_the_source(orch_mod):
    src = textwrap.dedent(inspect.getsource(orch_mod.GovernedOrchestrator._publish_outcome))
    found = None
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "_INFRA_PATTERNS" for t in node.targets):
            found = frozenset(ast.literal_eval(node.value.args[0]))
    assert found == m.INFRA_PATTERNS
    assert "len(self._session_lessons) > 1" in src
    assert "self._ops_before_lesson >= 3" in src and m.MIN_PRE_OPS == 3
    init = inspect.getsource(orch_mod.GovernedOrchestrator.__init__)
    assert 'os.environ.get("JARVIS_SESSION_LESSONS_MAX", "20")' in init and "max(5, _max)" in init
    assert 'os.environ.get("JARVIS_LESSON_CONVERGENCE_CHECK_INTERVAL", "10")' in init
    prov = Path(inspect.getsourcefile(orch_mod)).with_name("providers.py").read_text(encoding="utf-8")
    assert '"## Session Lessons\\n\\n" + _session_lessons.strip()' in prov
    assert ('"## Session Lessons (from prior operations this session)\\n\\n"\n'
            '                "Use these to avoid repeating mistakes and build on successes:\\n\\n"') in prov


@pytest.mark.oracle
@pytest.mark.parametrize("cap", [5, 7, 20])
def test_oracle_add_session_lesson_matches(orch_mod, cap):
    o = object.__new__(orch_mod.GovernedOrchestrator)                 # no __init__, no stack
    o._state = NS(session_lessons=[], counters=NS())
    o._session_lessons_lock = threading.RLock()
    o._session_lessons_max = cap
    o._stack = NS(comm=NS(_transports=[]))
    mine = m.SessionLessons(max_lessons=cap)
    rng = random.Random(cap)
    for i in range(3 * cap):
        kind = rng.choice(["code", "infra"])
        o._add_session_lesson(kind, f"t{i}")
        mine.add(kind, f"t{i}")
        assert mine.lessons == list(o._session_lessons)
