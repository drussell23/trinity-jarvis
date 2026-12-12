"""O+V's first-person voice (ui/op_voice): sentences built from events.

Pins the 2026-10-20 complaint -- the cockpit "doesn't feel alive" because it
reported states (``✓ TestFailure · <goal>``) where Claude Code talks. Every
case below is a goal or outcome shape measured in a real session.
"""
from __future__ import annotations

import json

import pytest

from backend.core.ouroboros.ui import op_voice as V


@pytest.fixture(autouse=True)
def _packaged_book(monkeypatch):
    monkeypatch.delenv(V.PHRASEBOOK_ENV, raising=False)
    monkeypatch.delenv(V.SENTENCE_CHARS_ENV, raising=False)


# ---------------------------------------------------------------------------
# The opening
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("goal,source,targets,want", [
    ("`backend/core/zero_config_mesh.py` has no corresponding test module. CREATE "
     "`tests/test_zero_config_mesh.py` containing focused tests.", "", (),
     "backend/core/zero_config_mesh.py has no tests yet, so I'm writing some."),
    ("[deep_analysis/latent_defect] unreachable code after return on line 57", "",
     ("backend/x.py",), "I found a latent defect in backend/x.py: unreachable code after return on line 57."),
    ("[deep_analysis/latent_defect] unreachable code after return on line 57", "", (),
     "I found a latent defect: unreachable code after return on line 57."),
    ("Make the broad except blocks observable. Target file: `backend/api/sse_contract.py`", "", (),
     "I'll make the broad except blocks observable."),
    ("The port is read straight from the environment. Derive it from the request.", "", (),
     "The port is read straight from the environment, so I'll derive it from the request."),
    ("GitHub Issue #33911 in drussell23/JARVIS: Phase 11 cleanup", "github_issue", (),
     "I'm working on issue #33911: Phase 11 cleanup."),
    ("Something is off in the planner", "test_failure", (),
     "Something is off in the planner, so I'm fixing it."),
])
def test_openings(goal, source, targets, want):
    assert V.opening(goal, source=source, targets=targets) == want


def test_a_sentence_that_opens_with_a_path_keeps_its_spelling():
    """'Backend/core/...' read as a typo of the operator's own repo."""
    said = V.opening("`backend/a.py` has no corresponding test module.")
    assert said.startswith("backend/a.py")


def test_long_goals_clip_their_free_text_not_the_sentence():
    goal = "The handler " + "really " * 60 + "swallows errors. Fix the handler."
    said = V.opening(goal, limit=100)
    assert said.endswith("so I'll fix the handler.") and len(said) <= 110


def test_an_empty_goal_says_nothing():
    assert V.opening("") == "" and V.opening(None) == ""


# ---------------------------------------------------------------------------
# Outcomes
# ---------------------------------------------------------------------------


def test_done_names_the_files_and_the_commit():
    said = V.say("done_landed", what="tests/test_x.py", commit="1a2b3c4", elapsed="41s")
    assert said == "Done. tests/test_x.py is verified and committed as 1a2b3c4 (41s)."


def test_an_empty_what_uses_the_nothing_named_twin():
    assert V.say("done", what="", elapsed="4s") == "Done (4s)."


def test_the_file_list_and_reason_are_never_clipped():
    what = V.name_files(["a/b/one.py", "a/b/two.py", "a/b/three.py"])
    said = V.say("held", what=what, reason=V.reason("self_modification_unsanctioned_source"),
                 limit=40)
    assert "and 2 other files" in said and "part of my own governance" in said


@pytest.mark.parametrize("code,want", [
    ("review_expired", "nobody reviewed it before the review window closed"),
    ("background_accepted:background_dw_blocked_by_topology:Catalog-driven (Phase 12).",
     "no model lane is open for background work"),
    ("semantic_guardian: type_coercion_blindspot", "my semantic guardian flagged type coercion blindspot"),
    ("some_new_code", "some new code"),          # an unknown code is its words
    ("", ""),
])
def test_reasons(code, want):
    assert V.reason(code) == want


def test_files_are_named_as_a_person_would():
    assert V.name_files([]) == ""
    assert V.name_files(["a.py"]) == "a.py"
    assert V.name_files(["a.py", "b.py"]) == "a.py and b.py"
    assert V.name_files(["a.py", "b.py", "c.py"]) == "a.py and 2 other files"
    assert V.name_files(["x/y/z/deep.py"], budget=8) == "z/deep.py"


def test_counts():
    assert V.count(1, "step_summary", "steps") == "1 step"
    assert V.count(4, "step_summary", "steps") == "4 steps"
    assert V.count(2, "more_steps") == "+2 more steps"


# ---------------------------------------------------------------------------
# The phrasebook is data
# ---------------------------------------------------------------------------


def test_an_override_is_read_and_reread_when_it_changes(tmp_path, monkeypatch):
    book = json.loads(V._PACKAGED.read_text(encoding="utf-8"))
    book["say"]["done"] = "Finished {what} ({elapsed})."
    path = tmp_path / "book.json"
    path.write_text(json.dumps(book), encoding="utf-8")
    monkeypatch.setenv(V.PHRASEBOOK_ENV, str(path))
    assert V.say("done", what="a.py", elapsed="1s") == "Finished a.py (1s)."
    book["say"]["done"] = "All set with {what} ({elapsed})."
    path.write_text(json.dumps(book) + " ", encoding="utf-8")     # size changes
    assert V.say("done", what="a.py", elapsed="1s") == "All set with a.py (1s)."


def test_a_broken_override_falls_back_to_the_packaged_book(tmp_path, monkeypatch):
    path = tmp_path / "broken.json"
    path.write_text("{not json", encoding="utf-8")
    monkeypatch.setenv(V.PHRASEBOOK_ENV, str(path))
    assert V.say("done", what="a.py", elapsed="1s") == "Done. I changed a.py (1s)."


def test_every_template_formats_with_every_field_absent():
    for name in V.phrasebook()["say"]:
        V.say(name)          # must not raise, whatever the template names


# ---------------------------------------------------------------------------
# Repeats
# ---------------------------------------------------------------------------


def test_repeats_are_bounded_and_forget_the_oldest():
    seen = V.Repeats(capacity=8)
    assert seen.first("a") and not seen.first("a")
    for i in range(8):
        seen.first(i)
    assert seen.first("a")       # forgotten after 8 newer keys: news again
