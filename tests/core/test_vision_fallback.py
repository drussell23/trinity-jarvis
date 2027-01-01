"""Working by sight is the hands' fallback: interact_with_app is planned only
where operate_app could not do the work -- an app the hands found unreadable,
or one they already failed in for this task. 2026-11-14: a WhatsApp message
and a YouTube search went by sight (55 s; over two minutes, a vision-model
call per step) in apps the hands read (35 controls; 300 on a Chrome page)."""
from __future__ import annotations

import asyncio

import pytest

from backend.core import agent_bindings as ab
from backend.core import app_readability as ar
from backend.core.voice_deep_brain import FAILED, DONE, DeepTask, StepRecord
from tests.support.words_may_leave import words_may_leave  # noqa: F401 -- a fixture


@pytest.fixture(autouse=True)
def _fresh():
    ar.reset_for_tests()
    yield
    ar.reset_for_tests()


def _step(cap, app="WhatsApp"):
    return [{"id": "s1", "capability": cap, "goal": "message Zach", "args": {"app_name": app, "goal": "message Zach"}}]


def _task():
    return DeepTask("send zach a message", decision=None)


def test_by_sight_is_declared_as_the_hands_fallback():
    assert ab.fallback_of("interact_with_app") == "operate_app"
    assert ab.fallback_of("operate_app") == "" and ab.fallback_of("open_for_user") == ""


def test_by_sight_is_not_planned_before_the_hands_tried():
    ok, why = _task()._fits_contracts(_step("interact_with_app"))
    assert not ok and "use operate_app" in why and "not_run" in why
    assert _task()._fits_contracts(_step("operate_app")) == (True, "")


def test_an_app_the_hands_found_unreadable_may_be_worked_by_sight():
    ar.note("‎WhatsApp", False)                       # as a person names it, marks and case aside
    assert _task()._fits_contracts(_step("interact_with_app", app="whatsapp"))[0]
    ar.note("WhatsApp", True)                              # readable again, as last seen
    assert not _task()._fits_contracts(_step("interact_with_app"))[0]


def test_after_the_hands_failed_in_that_app_in_this_task_sight_may_try():
    task = _task()
    task.report.add(StepRecord(sid="s0", goal="x", capability="operate_app", status=FAILED,
                               args={"app_name": "Figma"}))
    task.report.add(StepRecord(sid="s9", goal="x", capability="operate_app", status=DONE,
                               args={"app_name": "WhatsApp"}))
    assert task._fits_contracts(_step("interact_with_app", app="figma"))[0]
    assert not task._fits_contracts(_step("interact_with_app", app="WhatsApp"))[0]   # it worked there


def test_the_hands_note_what_they_see():
    from backend.core import app_hands as h
    from backend.core import desktop_open

    class Act:
        def __init__(self, elements):
            self.elements = elements

        async def request(self, cmd, timeout=None):
            if cmd["cmd"] == "ax_view":
                return {"ok": True, "view": 1, "window": "W", "elements": self.elements}
            return {"ok": True}

    class Gate:
        def kill_switch_active(self):
            return False

    async def opened(name):
        return desktop_open.OpenOutcome(True, "app", name, name, "open -a")

    async def done(messages, tools, caller_id):
        import types
        call = types.SimpleNamespace(name=h.STEP_TOOL, parsed_arguments=lambda: {"op": "done", "summary": "ok"})
        return "", types.SimpleNamespace(tool_calls=[call])
    orig = desktop_open.open_app
    desktop_open.open_app = opened
    try:
        asyncio.run(h.operate("Canvas", "x", actuator=Act([]), gate=Gate(), brain=done))
        asyncio.run(h.operate("Notes", "x", actuator=Act([{"id": "e1", "kind": "button", "label": "New",
                                                           "can": ["press"]}]), gate=Gate(), brain=done))
    finally:
        desktop_open.open_app = orig
    assert ar.readable("Canvas") is False and ar.readable("Notes") is True and ar.readable("Mail") is None
