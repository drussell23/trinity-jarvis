"""The Ghost Workspace is the one way a window goes to and from JARVIS's display.

2026-11-17 08:19-08:24, live:

* "Notes is on your screen. Shall I move it to my display while I work in
  it?" -- then a turn about something else took the paused slot, and the
  user's "you can just move it to your background display" had no question
  left to answer: it was planned as a new request;
* the planner then moved Notes itself with ``yabai -m window ... --display 2
  --space 7`` through run_command: no lease, so no way back -- "show me" said
  "I don't have Notes on my display", and the raw moves to bring it back failed.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any, List

import pytest

from tests.core.test_ghost_workspace_part4 import _Brain  # noqa: F401
from tests.core.test_voice_two_brain import _pinned_marks  # noqa: F401 -- autouse: the gate's marks

SAID = "yeah it's just wu i gave you the approval of the code and you can just move it to the to your to your " \
       "background display"
YES = {"answer": "yes", "quote": "you can just move it to the to your to your background display"}


@pytest.fixture(autouse=True)
def _fresh():
    from backend.core import ghost_task, intent_audit, voice_two_brain as vtb
    ghost_task.reset_for_tests()
    vtb.reset_turn_memory()
    intent_audit._CLOCK = intent_audit.JudgeClock()
    yield
    ghost_task.reset_for_tests()
    vtb.reset_turn_memory()


def _task(name: str) -> Any:
    from backend.core import voice_deep_brain as vdb
    return vdb.DeepTask(name, decision=vdb.lane.LaneDecision(allowed=True, reason="test"))


def _asked(app: str = "Notes", step: str = "s2") -> Any:
    from backend.core import ghost_task
    record = ghost_task.ConsentRecord(step, app, f"{app} is on your screen. Shall I move it to my display while "
                                                 "I work in it?", ghost_task.AWAITING)
    ghost_task._CONSENTS[ghost_task._consent_key(step, app)] = record
    return record


def _turn(text: str, monkeypatch, answer) -> Any:
    from backend.core import intent_audit, voice_two_brain as vtb

    monkeypatch.setattr(intent_audit, "_default_brain", _Brain(answer))
    the_turn = vtb.VoiceTurn(text)
    the_turn.resumed = []

    async def work(*, resume):
        the_turn.resumed.append((resume, the_turn.deep))
        return {"success": True}
    monkeypatch.setattr(the_turn, "_work", work)
    return the_turn


# -- the question keeps the work that asked it --------------------------------------------------

def test_a_task_that_pauses_on_a_question_is_kept_with_it():
    from backend.core import ghost_task, voice_two_brain as vtb

    record, notes = _asked(), _task("search Notes for the short list")
    vtb.VoiceTurn("x")._pause(notes)
    assert record.task is notes and vtb.turn_memory().paused[0] is notes
    later = _asked("TextEdit", "s9")
    vtb.VoiceTurn("y")._pause(_task("other"))
    assert record.task is notes and later.task is not notes          # each question keeps its own work
    assert ghost_task.waiting_task() is later.task                    # the newest first


def test_a_yes_after_another_turn_still_answers_the_question_and_resumes_its_task(monkeypatch):
    from backend.core import voice_two_brain as vtb

    notes = _task("search Notes for the short list")
    _asked().task = notes
    vtb.turn_memory().paused = None                                  # superseded by the turn in between
    the_turn = _turn(SAID, monkeypatch, YES)
    asyncio.run(the_turn._converse(""))
    assert the_turn.resumed == [(True, notes)]


def test_the_answer_resumes_its_own_task_and_leaves_another_paused_one_alone(monkeypatch):
    from backend.core import voice_two_brain as vtb

    notes, other = _task("search Notes"), _task("an unrelated pause")
    _asked().task = notes
    vtb.turn_memory().paused = (other, time.monotonic())
    the_turn = _turn(SAID, monkeypatch, YES)
    asyncio.run(the_turn._converse(""))
    assert the_turn.resumed == [(True, notes)] and vtb.turn_memory().paused[0] is other


def test_words_that_do_not_answer_it_leave_the_question_and_its_task_waiting(monkeypatch):
    from backend.core import ghost_task

    notes = _task("search Notes")
    record = _asked()
    record.task = notes
    the_turn = _turn("what's the weather", monkeypatch, {"answer": "unclear"})
    assert asyncio.run(the_turn._answer_waiting(notes)) is None and the_turn.resumed == []
    assert record.state == ghost_task.AWAITING and ghost_task.waiting_task() is notes


def test_an_expired_question_takes_its_task_with_it(monkeypatch):
    from backend.core import ghost_task

    monkeypatch.setenv("JARVIS_CONVERSATION_IDLE_S", "5")
    record = _asked()
    record.task = _task("search Notes")
    record.asked_at -= 10
    assert ghost_task.waiting_task() is None and ghost_task.awaiting() == []


# -- yabai is read, never driven, by a command ---------------------------------------------------

@pytest.mark.parametrize("command", [
    "yabai -m window 53652 --toggle sticky ; yabai -m window 53652 --display 2 ; yabai -m window 53652 --space 7",
    "which yabai && yabai -m window 53650 --space 1 && yabai -m window 53650 --toggle float",
    "sudo yabai -m window --display 2",
    "sudo -u root yabai -m window --display 2",
    "nice -n 5 yabai -m window --space 3",
    "env X=1 /opt/homebrew/bin/yabai -m space --focus 2",
    "yabai --restart-service",
    "yabai -m config layout float",
])
def test_a_command_that_changes_the_desktop_through_yabai_is_refused(command):
    from backend.core import headless_command as hc
    from system_control.shell_structure import parse

    assert "it tells yabai to change the desktop" in hc._window_manager_change(parse(command, cwd="/tmp"))


@pytest.mark.parametrize("command", [
    "yabai -m query --windows --space", "yabai --version", "which yabai", "yabai -m query --displays | head",
    "echo yabai -m window --space 2",                      # a word, not the program
])
def test_reading_yabai_is_not_refused(command):
    from backend.core import headless_command as hc
    from system_control.shell_structure import parse

    assert hc._window_manager_change(parse(command, cwd="/tmp")) == ""


def test_the_refusal_is_said_before_anything_runs_and_names_the_way_that_works(monkeypatch):
    from backend.core import headless_command as hc

    spawned: List[Any] = []
    monkeypatch.setattr(hc, "_spawn", lambda *a, **k: spawned.append(a) or (_ for _ in ()).throw(AssertionError))

    class Gate:                                            # never reached
        async def audit_plan(self, *a, **k):
            raise AssertionError("audited")

    out = asyncio.run(hc.run_command("yabai -m window 53652 --display 2", gate=Gate()))
    assert out.ended == hc.REFUSED and spawned == []
    assert "Ghost Workspace" in out.reason and "show_me" in out.reason and "background" in out.reason
