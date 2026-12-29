"""A task the user changes mid-way is judged against what they NOW ask, and each of its
steps is reported once.

2026-12-27 13:48: "bring up VS Code and make it full screen", then "take VS Code out of full
screen" while it ran. The task went on with the right new step -- judged against the goal
as first spoken ("the recorded plan says exit full screen, the opposite"), so the audit
answered `unknown` and a spoken 4-digit approval was asked for: 27 s. And the first turn's
failed step was printed again at the second turn's end.
"""
from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest

from backend.core import voice_deep_brain as vdb

ROOT = Path(__file__).resolve().parents[2]


def _task(request="bring up VS Code and make it full screen"):
    return vdb.DeepTask(request, decision=vdb.lane.LaneDecision(True, "test"))


# -- the goal as it stands -------------------------------------------------------------------------------------

def test_a_goal_starts_as_the_request_at_revision_zero():
    goal = vdb.Goal("open my notes")
    assert (goal.text, goal.revision, goal.request) == ("open my notes", 0, "open my notes")


def test_each_change_makes_a_new_goal_one_revision_on_and_keeps_every_earlier_word():
    first = vdb.Goal("make it full screen")
    second = first.changed("take it out of full screen")
    third = second.changed("and make the window small")
    assert [g.revision for g in (first, second, third)] == [0, 1, 2]
    assert third.text == ("make it full screen -- changed by the user to: take it out of full screen"
                          " -- changed by the user to: and make the window small")
    assert first.text == "make it full screen"                     # the earlier goal is not edited
    with pytest.raises(dataclasses.FrozenInstanceError):
        third.request = "something else"


@pytest.mark.parametrize("nothing", ["", "   ", None])
def test_no_change_is_the_same_goal(nothing):
    goal = vdb.Goal("make it full screen")
    assert goal.changed(nothing) is goal


def test_a_redirect_with_new_words_changes_the_tasks_goal_and_an_acknowledgement_does_not():
    task = _task()
    assert task.goal.revision == 0 and task.goal.text == task.task
    task.redirect("take  VS Code out of\nfull screen")
    assert task.goal.revision == 1
    assert task.goal.text.endswith("-- changed by the user to: take VS Code out of full screen")
    assert task.task == "bring up VS Code and make it full screen"   # their first words stay their first words
    standing = task.goal
    task.redirect("")                                               # "okay": no change asked
    assert task.goal is standing


def test_the_steps_are_run_and_judged_under_the_goal_as_it_stands():
    """What the safety gate's audit is given as the goal, and the step decider's task."""
    source = (ROOT / "backend/core/voice_deep_brain.py").read_text()
    assert re.search(r"rto\.execute\(self\.goal\.text, context=\{[^}]*\"goal_revision\": self\.goal\.revision", source, re.S)
    assert "rto.execute(self.task" not in source
    assert 'f"Task: {self.goal.text}\\nStep:' in source
    two = (ROOT / "backend/core/voice_two_brain.py").read_text()
    assert '{"task": deep.goal.text}' in two and "changed by the user to: {change}" not in two


# -- each step reported once -----------------------------------------------------------------------------------

def _report():
    report = vdb.ChainReport()
    report.add(vdb.StepRecord("s1", "bring Code forward", "open_for_user", status=vdb.DONE))
    report.add(vdb.StepRecord("s2", "make it full screen", "interact_with_app", status=vdb.FAILED, detail="no controls"))
    report.add(vdb.StepRecord("s3", "confirm it", "look", status=vdb.NOT_STARTED))
    return report


def test_a_turns_end_reports_every_step_the_first_time():
    report = _report()
    assert report.turn_facts() == report.facts() and len(report.facts()) == 3


def test_the_next_turn_reports_only_what_is_new_or_changed():
    report = _report()
    report.turn_facts()
    report.steps["s3"].status = vdb.DONE                             # it ran in the turn that went on
    report.add(vdb.StepRecord("s4", "take it out of full screen", "interact_with_app", status=vdb.DONE))
    assert report.turn_facts() == ["Done: confirm it.", "Done: take it out of full screen."]
    assert report.turn_facts() == []                                # nothing new: nothing said
    assert len(report.facts()) == 4                                 # the whole record is still there to read


def test_a_bound_is_said_with_the_turn_it_stopped():
    report = _report()
    report.turn_facts()
    report.bound = "the step limit"
    assert report.turn_facts() == ["Stopped early: the step limit."]


def test_the_turns_result_carries_the_turns_facts():
    source = (ROOT / "backend/core/voice_two_brain.py").read_text()
    body = source[source.index("def _result(self, *, success"):][:500]
    assert "self.deep.report.turn_facts()" in body and "report.facts()" not in body


def test_the_log_says_which_revision_of_the_goal_the_steps_ran_under(caplog):
    """A judgement read later is read against the goal it was made under."""
    import asyncio
    import logging

    from backend.core import runtime_task_orchestrator as rto_mod

    rto = rto_mod.RuntimeTaskOrchestrator.__new__(rto_mod.RuntimeTaskOrchestrator)
    with caplog.at_level(logging.INFO, logger=rto_mod.logger.name):
        try:
            asyncio.run(rto.execute("take it out of full screen", context={"plan": [], "goal_revision": 2}))
        except Exception:  # noqa: BLE001 -- a bare orchestrator goes no further than its first line
            pass
    assert any("(goal r2): take it out of full screen" in r.getMessage() for r in caplog.records)
