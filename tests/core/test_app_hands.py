"""Work inside a macOS app goes through the app's own controls (Accessibility),
one gated operation at a time -- not by sight (2026-11-13: tens of seconds a
step, and a click went where a vision model guessed)."""
from __future__ import annotations

import asyncio
import sys
import textwrap
import types
from typing import Any, Dict, List

import pytest

from backend.core import app_hands as h
from backend.core import desktop_open
from tests.support.words_may_leave import words_may_leave  # noqa: F401 -- a fixture


# ---------------------------------------------------------------- the world
class Actuator:
    """The CGEvent worker, scripted: views in order; every request recorded."""

    #: The user's input state as the worker reads it (``input_state``): safe to type by default.
    SAFE = {"ok": True, "typing_is_safe": True, "why_not": "", "screen_locked": False, "secure_input": False,
            "idle_s": 60.0, "front_pid": 501}

    def __init__(self, views: List[Dict[str, Any]], *, front: bool = True,
                 state: Any = None, reflect: bool = False) -> None:
        self.views = list(views)
        self.front = front
        self.state = state or dict(self.SAFE)
        self.sent: List[Dict[str, Any]] = []
        self.view_no = 0
        #: A field set shows its new value from then on, as the real worker
        #: reads it (the hands read a written message back).
        self.reflect = reflect

    async def request(self, cmd: Dict[str, Any], *, timeout: Any = None) -> Dict[str, Any]:
        self.sent.append(dict(cmd))
        if self.reflect and cmd["cmd"] == "ax_act" and cmd.get("op") == "set":
            def written(held: Any) -> str:
                # As the real worker writes by mode: over everything, or after what is there.
                return cmd["text"] if cmd.get("mode", "replace_all") == "replace_all" else f"{held or ''}{cmd['text']}"
            self.views = [{**v, "elements": [dict(e, value=written(e.get("value"))) if e.get("id") == cmd["id"] else e
                                             for e in v.get("elements") or []]} for v in self.views]
        if cmd["cmd"] == "ax_view":
            self.view_no += 1
            view = self.views.pop(0) if len(self.views) > 1 else self.views[0]
            # As the real worker's view: the app's process and the window read.
            return {"ok": True, "view": self.view_no, "window": "W", "pid": self.PID, "window_id": self.WINDOW_ID,
                    **view}
        if cmd["cmd"] == "ax_front":
            return {"ok": True, "front": self.front}
        if cmd["cmd"] == "input_state":
            return dict(self.state() if callable(self.state) else self.state)
        if cmd["cmd"] == "ax_menu" and cmd.get("list"):
            return {"ok": True, "items": ["New Note", "Close"]}
        return {"ok": True}

    #: Readings, not acts.
    READS = ("ax_view", "ax_front", "ax_window", "input_state", "ax_surfaces")
    #: The app's process and the window every view is read from.
    PID, WINDOW_ID = 501, 7000

    def acts(self) -> List[Dict[str, Any]]:
        return [c for c in self.sent if c["cmd"] not in self.READS]


class Gate:
    """The action gate as the hands use it: the kill switch. What a goal does
    is judged, and approved, by the task's plan audit before the hands get it
    -- the hands never audit or ask per turn (an audit per turn was a model
    call per turn, and asked about "press Return" with no message to show)."""

    def __init__(self, *, killed: bool = False, unreadable: bool = False) -> None:
        self.killed, self.unreadable = killed, unreadable
        self.audited: List[str] = []
        self.confirmed = 0

    def kill_switch_active(self):
        if self.unreadable:
            raise OSError("state file gone")
        return self.killed

    async def audit_plan(self, plan, goal=""):            # pragma: no cover -- never called
        self.audited.extend(step["description"] for step in plan)
        raise AssertionError("the hands audited a turn")

    async def confirm(self, audit, goal=""):               # pragma: no cover -- never called
        self.confirmed += 1
        raise AssertionError("the hands asked for approval")


def brain_says(*ops: Dict[str, Any]):
    """A brain that answers each turn with the next op; records what it was shown."""
    queue = list(ops)
    shown: List[str] = []

    async def brain(messages, tools, caller_id):
        shown.append(messages[1]["content"])
        assert tools[0]["function"]["name"] == h.STEP_TOOL
        op = queue.pop(0)
        call = types.SimpleNamespace(name=h.STEP_TOOL, parsed_arguments=lambda: dict(op))
        return "", types.SimpleNamespace(tool_calls=[call])
    brain.shown = shown
    return brain


@pytest.fixture(autouse=True)
def _opened(monkeypatch):
    async def open_app(name):
        return desktop_open.OpenOutcome(True, "app", name, name.title(), "open -a")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0")


NOTES = {"elements": [
    {"id": "e1", "kind": "button", "label": "New Note", "can": ["press"]},
    {"id": "e2", "kind": "text area", "label": "Body", "can": ["set"]},
]}
WRITTEN = {"elements": [
    {"id": "e1", "kind": "button", "label": "New Note", "can": ["press"]},
    {"id": "e2", "kind": "text area", "label": "Body", "value": "milk", "can": ["set"]},
]}


def run(actuator, gate, brain, app="notes", goal="write milk in a new note"):
    return asyncio.run(h.operate(app, goal, actuator=actuator, gate=gate, brain=brain))


# ---------------------------------------------------------------- carrying out a goal
def test_a_goal_is_done_through_the_apps_controls_each_operation_gated():
    act, gate = Actuator([NOTES, NOTES, WRITTEN]), Gate()
    brain = brain_says({"op": "press", "id": "e1"}, {"op": "type", "id": "e2", "text": "milk", "mode": "replace_all"},
                       {"op": "done", "summary": "Wrote milk in a new note."})
    out = run(act, gate, brain)
    assert out.ended == h.DONE and out.ok and out.summary == "Wrote milk in a new note."
    assert out.app == "Notes"                                   # the name the open resolved
    assert act.acts() == [{"cmd": "ax_act", "view": 1, "id": "e1", "op": "press"},
                          {"cmd": "ax_act", "view": 2, "id": "e2", "op": "set", "text": "milk", "mode": "replace_all"}]
    assert gate.audited == [] and gate.confirmed == 0         # judged before: by the plan audit
    assert 'e1 button "New Note" [press]' in brain.shown[0]
    assert "Done so far:" in brain.shown[1] and 'press the button "New Note": done' in brain.shown[1]
    result = out.as_result()
    assert result["success"] is True and result["app"] == "Notes" and result["steps_taken"] == 2


def test_typing_into_a_field_that_cannot_be_written_focuses_it_and_types_only_in_front():
    field = {"elements": [{"id": "e1", "kind": "text field", "label": "To", "can": ["press"]}]}
    act = Actuator([field, {"elements": [{"id": "e1", "kind": "text field", "label": "To", "value": "Sam"}]}])
    out = run(act, Gate(), brain_says({"op": "type", "id": "e1", "text": "Sam", "mode": "replace_all"}, {"op": "done", "summary": "ok"}))
    assert out.ok
    assert [c["cmd"] for c in act.acts()] == ["ax_act", "enter_text"]
    assert act.acts()[0]["op"] == "focus"
    # Into the control with the cursor, by the mode asked for -- the one way text is entered without AX.
    assert (act.acts()[1]["text"], act.acts()[1]["mode"]) == ("Sam", "replace_all")


def test_nothing_is_typed_or_pressed_while_another_app_is_in_front():
    act = Actuator([NOTES], front=False)
    brain = brain_says({"op": "keys", "keys": "cmd+n"}, {"op": "fail", "summary": "it stayed behind"})
    out = run(act, Gate(), brain)
    assert out.ended == h.FAILED
    assert not [c for c in act.acts() if c["cmd"] in ("key", "type_unicode")]
    assert "would not come to the front" in brain.shown[1]


def test_keys_are_sent_as_a_combination():
    act = Actuator([NOTES, WRITTEN])
    run(act, Gate(), brain_says({"op": "keys", "keys": "cmd+shift+N"}, {"op": "done", "summary": "ok"}))
    assert act.acts() == [{"cmd": "key", "name": "n", "modifiers": ["cmd", "shift"],    # for the window read
                           "pid": Actuator.PID, "window_id": Actuator.WINDOW_ID}]


def test_a_menu_is_listed_without_the_gate_and_chosen_through_it():
    act, gate = Actuator([NOTES, NOTES, WRITTEN]), Gate()
    brain = brain_says({"op": "list_menu", "path": ["File"]}, {"op": "menu", "path": ["File", "New Note"]},
                       {"op": "done", "summary": "ok"})
    run(act, gate, brain)
    assert gate.audited == []
    assert "File holds: New Note, Close" in brain.shown[1]
    assert act.acts()[-1] == {"cmd": "ax_menu", "app": "Notes", "path": ["File", "New Note"]}


# ---------------------------------------------------------------- several operations in one turn
EDITOR = {"id": "e2", "kind": "text entry area", "label": "", "can": ["press", "set"], "focused": True,
          "role": "AXTextArea"}
OPEN_NOTE = {"elements": [{"id": "e1", "kind": "button", "label": "New Note", "can": ["press"]}, EDITOR]}
#: After New Note: a row for the new note comes first, so the editor's id moves.
NEW_NOTE = {"elements": [{"id": "e1", "kind": "button", "label": "New Note", "can": ["press"]},
                         {"id": "e2", "kind": "cell", "label": "New Note", "can": ["select"]},
                         dict(EDITOR, id="e3")]}
CALL_MOM = {"elements": [*NEW_NOTE["elements"][:2], dict(EDITOR, id="e3", value="call mom")]}
#: The note's field after the message was written into it, signed: what the
#: hands read back before a message counts as typed.
SIGNED = {"elements": [OPEN_NOTE["elements"][0], dict(EDITOR, value="call mom ~ sig")]}


def turn(*ops):
    return {"ops": list(ops)}


def test_a_note_is_written_in_one_brain_call_its_controls_found_again_as_the_window_changes():
    act, gate = Actuator([OPEN_NOTE, NEW_NOTE, CALL_MOM]), Gate()
    brain = brain_says(turn({"op": "press", "id": "e1"}, {"op": "type", "id": "e2", "text": "call mom", "mode": "replace_all"},
                            {"op": "done", "summary": "Wrote call mom in a new note."}))
    out = run(act, gate, brain, goal="make a note saying call mom")
    assert out.ok and out.summary == "Wrote call mom in a new note."
    assert len(brain.shown) == 1                                  # ONE call to the brain
    # The editor was e2 when the brain looked and e3 once New Note made a row:
    # it is written as the control it is now, in the reading it is now in.
    assert act.acts() == [{"cmd": "ax_act", "view": 1, "id": "e1", "op": "press"},
                          {"cmd": "ax_act", "view": 2, "id": "e3", "op": "set", "text": "call mom", "mode": "replace_all"}]
    assert gate.audited == []


def test_a_turns_done_stands_only_when_every_operation_was_seen_to_work():
    # New Note does nothing (Notes makes no second empty note). Nothing after
    # an operation that was not verified is done: the brain sees the window.
    typed = {"elements": [OPEN_NOTE["elements"][0], dict(EDITOR, value="call mom")]}
    act = Actuator([OPEN_NOTE, OPEN_NOTE, typed])
    brain = brain_says(turn({"op": "press", "id": "e1"}, {"op": "type", "id": "e2", "text": "call mom", "mode": "replace_all"},
                            {"op": "done", "summary": "done"}),
                       turn({"op": "type", "id": "e2", "text": "call mom", "mode": "replace_all"}, {"op": "done", "summary": "Wrote call mom."}))
    out = run(act, Gate(), brain)
    assert out.ok and out.summary == "Wrote call mom."
    assert len(brain.shown) == 2                                  # the brain judged the window
    assert "no change seen in the window: the window changed was looked for" in brain.shown[1]
    # The text was typed once -- by the second turn, on a window the brain had seen.
    assert [c for c in act.acts() if c.get("op") == "set"] == [{"cmd": "ax_act", "view": 2, "id": "e2", "op": "set",
                                                                 "text": "call mom", "mode": "replace_all"}]


def test_a_control_that_can_no_longer_be_told_apart_is_never_acted_on():
    rows = {"elements": [{"id": "e1", "kind": "button", "label": "Sort", "can": ["press"]},
                         {"id": "e2", "kind": "cell", "label": "Row", "can": ["select"]}]}
    sorted_rows = {"elements": [rows["elements"][0], dict(rows["elements"][1], id="e2"),
                                dict(rows["elements"][1], id="e3")]}
    act = Actuator([rows, sorted_rows])
    brain = brain_says(turn({"op": "press", "id": "e1"}, {"op": "select", "id": "e2"}, {"op": "done", "summary": "x"}),
                       {"op": "fail", "summary": "two rows alike"})
    out = run(act, Gate(), brain)
    assert out.ended == h.FAILED
    assert act.acts() == [{"cmd": "ax_act", "view": 1, "id": "e1", "op": "press"}]
    assert "no longer in it to tell apart" in brain.shown[1]


def test_a_field_the_turn_makes_is_written_as_the_one_with_the_cursor():
    before = {"elements": [{"id": "e1", "kind": "button", "label": "Compose", "can": ["press"]}]}
    after = {"elements": [before["elements"][0],
                          {"id": "e2", "kind": "text field", "label": "", "can": ["set"], "focused": True,
                           "role": "AXTextField"}]}
    typed = {"elements": [before["elements"][0], dict(after["elements"][1], value="hi")]}
    act = Actuator([before, after, typed])
    out = run(act, Gate(), brain_says(turn({"op": "press", "id": "e1"}, {"op": "type", "id": "focused", "text": "hi", "mode": "replace_all", "expect_kind": "text_field"},
                                           {"op": "done", "summary": "ok"})))
    assert out.ok
    assert act.acts()[1] == {"cmd": "ax_act", "view": 2, "id": "e2", "op": "set", "text": "hi", "mode": "replace_all"}


def test_a_turn_holds_at_most_the_operations_allowed(monkeypatch):
    monkeypatch.setenv("JARVIS_APP_HANDS_MAX_OPS_PER_TURN", "1")
    act = Actuator([OPEN_NOTE, NEW_NOTE, CALL_MOM])
    brain = brain_says(turn({"op": "press", "id": "e1"}, {"op": "type", "id": "e2", "text": "call mom", "mode": "replace_all"},
                            {"op": "done", "summary": "early"}),
                       {"op": "type", "id": "e3", "text": "call mom", "mode": "replace_all"}, {"op": "done", "summary": "late"})
    out = run(act, Gate(), brain)
    assert out.summary == "late" and len(brain.shown) == 3        # the cut turn's done never stood
    assert h.step_tool()["function"]["parameters"]["properties"]["ops"]["maxItems"] == 1


def test_the_window_is_read_until_it_shows_the_operation_not_for_a_fixed_time(monkeypatch):
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "5")
    act = Actuator([OPEN_NOTE, OPEN_NOTE, OPEN_NOTE, NEW_NOTE])   # the row shows on the third reading
    brain = brain_says(turn({"op": "press", "id": "e1"}), {"op": "done", "summary": "ok"})
    started = __import__("time").monotonic()
    out = run(act, Gate(), brain)
    assert out.ok and __import__("time").monotonic() - started < 2
    assert [c["cmd"] for c in act.sent].count("ax_view") == 4      # read at once, then with backoff


def test_a_window_gone_after_an_operation_is_shown_to_the_brain_not_a_failure():
    """2026-11-14 00:06, "close Notes": Window > Close closed it, and the
    next read ("it has no window to work in") ended the goal as FAILED."""
    class Closing(Actuator):
        async def request(self, cmd, *, timeout=None):
            if cmd["cmd"] == "ax_view" and self.acts():
                self.sent.append(dict(cmd))
                return {"ok": False, "error": "it has no window to work in"}
            return await super().request(cmd, timeout=timeout)
    act = Closing([NOTES])
    brain = brain_says(turn({"op": "menu", "path": ["Window", "Close"]}), {"op": "done", "summary": "Closed Notes."})
    out = run(act, Gate(), brain, goal="close notes")
    assert out.ok and out.summary == "Closed Notes."
    assert "Window: none -- it has no window to work in" in brain.shown[1]


def test_a_window_that_cannot_be_read_before_anything_is_done_still_fails():
    class Unreadable(Actuator):
        async def request(self, cmd, *, timeout=None):
            if cmd["cmd"] == "ax_view":
                return {"ok": False, "error": "WhatsApp is not running"}
            return await super().request(cmd, timeout=timeout)
    out = run(Unreadable([NOTES]), Gate(), brain_says())
    assert out.ended == h.FAILED and "is not running" in out.summary


def test_operations_are_read_as_a_list_one_bare_or_json_text():
    assert h._ops_of({"ops": [{"op": "done"}]}) == [{"op": "done"}]
    assert h._ops_of({"op": "press", "id": "e1"}) == [{"op": "press", "id": "e1"}]
    assert h._ops_of({"ops": '[{"op": "keys", "keys": "cmd+n"}]'}) == [{"op": "keys", "keys": "cmd+n"}]
    for bad in ({}, {"ops": []}, {"ops": "not json"}, "x"):
        with pytest.raises(ValueError):
            h._ops_of(bad)


def test_the_shared_poll_answers_at_once_backs_off_and_is_bounded():
    from backend.core.adaptive_poll import until

    async def scenario():
        asked = []

        async def third():
            asked.append(1)
            return "yes" if len(asked) == 3 else None
        assert await until(third, budget_s=5, first_pause_s=0.01) == "yes" and len(asked) == 3
        never = []

        async def no():
            never.append(1)
            return None
        assert await until(no, budget_s=0, first_pause_s=0.01) is None and len(never) == 1   # asked once
        started = asyncio.get_running_loop().time()
        assert await until(no, budget_s=0.2, first_pause_s=0.01) is None
        assert asyncio.get_running_loop().time() - started < 0.5
    asyncio.run(scenario())


# ---------------------------------------------------------------- the gate
def test_nothing_is_done_while_the_kill_switch_is_on():
    act = Actuator([NOTES])
    out = run(act, Gate(killed=True), brain_says({"op": "press", "id": "e1"}))
    assert out.ended == h.REFUSED and "kill switch" in out.summary and not act.acts()


def test_a_kill_switch_that_cannot_be_read_is_on():
    act = Actuator([NOTES])
    out = run(act, Gate(unreadable=True), brain_says({"op": "press", "id": "e1"}))
    assert out.ended == h.REFUSED and not act.acts()


# ---------------------------------------------------------------- the user's stop
def test_a_stop_ends_the_goal_at_the_next_safe_point_with_what_was_done():
    """2026-11-14 00:58: "jarvis cancel it" -- and the hands chose their next
    operations a second later and sent the message."""
    from backend.core import command_cancel as cc

    cc.reset_cancellation_registry()
    act = Actuator([OPEN_NOTE, NEW_NOTE, CALL_MOM])

    async def scenario():
        with cc.cancel_scope("req-stop"):
            async def brain(messages, tools, caller_id):
                if caller_id == "hands-1":                      # the user speaks over the second turn
                    cc.cancel_command("req-stop", "the user said stop")
                    await asyncio.sleep(10)                     # cut off at once: it changes nothing
                op = {"op": "press", "id": "e1"} if caller_id == "hands-0" else {"op": "done"}
                call = types.SimpleNamespace(name=h.STEP_TOOL, parsed_arguments=lambda: dict(op))
                return "", types.SimpleNamespace(tool_calls=[call])
            return await asyncio.wait_for(h.operate("notes", "x", actuator=act, gate=Gate(), brain=brain), 5)
    out = asyncio.run(scenario())
    assert out.ended == h.STOPPED and not out.ok
    assert "Stopped as you asked" in out.summary and 'press the button "New Note"' in out.summary
    assert len(act.acts()) == 1                                 # nothing after the stop


def test_a_stop_between_a_turns_operations_starts_none_of_the_rest():
    from backend.core import command_cancel as cc

    cc.reset_cancellation_registry()

    class Stopping(Actuator):
        async def request(self, cmd, *, timeout=None):
            answer = await super().request(cmd, timeout=timeout)
            if cmd["cmd"] == "ax_act" and cmd.get("op") == "press":
                cc.cancel_command("req-stop2", "stop")          # heard while the press ran
            return answer
    act = Stopping([OPEN_NOTE, NEW_NOTE, CALL_MOM])

    async def scenario():
        with cc.cancel_scope("req-stop2"):
            return await h.operate("notes", "x", actuator=act, gate=Gate(), brain=brain_says(
                turn({"op": "press", "id": "e1"}, {"op": "type", "id": "e2", "text": "call mom", "mode": "replace_all"},
                     {"op": "done", "summary": "x"})))
    out = asyncio.run(scenario())
    assert out.ended == h.STOPPED
    assert [c.get("op") for c in act.acts()] == ["press"]         # the typing never started


# ---------------------------------------------------------------- a message goes out signed
def test_a_message_the_command_may_send_is_typed_signed(monkeypatch):
    from backend.core import outbound_message as om

    monkeypatch.setenv(om.SIGNATURE_ENV, "~ sig")
    act = Actuator([OPEN_NOTE, SIGNED])

    async def scenario():
        with om.allowing([om.Outbound("call mom", "Mom", "Messages")]):
            return await h.operate("notes", "x", actuator=act, gate=Gate(), brain=brain_says(
                turn({"op": "type", "id": "e2", "text": "Call mom.", "mode": "replace_all"}), {"op": "done", "summary": "ok"}))
    out = asyncio.run(scenario())
    assert act.acts() == [{"cmd": "ax_act", "view": 1, "id": "e2", "op": "set", "text": "call mom ~ sig", "mode": "replace_all"}]
    assert 'type "call mom ~ sig"' in out.steps[0]


def test_a_message_already_sent_is_never_typed_again(monkeypatch):
    """The window read after a send did not show it yet, and the brain sent
    again -- three times. The second attempt is refused before any keystroke,
    and the turn's Return is never pressed."""
    from backend.core import outbound_message as om
    from backend.core.command_identity import command_scope

    monkeypatch.setenv(om.SIGNATURE_ENV, "~ sig")
    om.reset_for_tests()
    act = Actuator([OPEN_NOTE, SIGNED])
    send = turn({"op": "type", "id": "e2", "text": "call mom", "mode": "replace_all"}, {"op": "keys", "keys": "return"})

    async def scenario():
        with command_scope("cmd-x"), om.allowing([om.Outbound("call mom", "Mom", "Messages")]):
            return await h.operate("notes", "x", actuator=act, gate=Gate(), brain=brain_says(
                send, send, {"op": "done", "summary": "Sent once."}))
    out = asyncio.run(scenario())
    assert out.ok
    assert [c.get("text") for c in act.acts() if c.get("op") == "set"] == ["call mom ~ sig"]   # typed once
    assert [c for c in act.acts() if c["cmd"] == "key"] == [{"cmd": "key", "name": "return", "modifiers": [],
                                                             "pid": Actuator.PID, "window_id": Actuator.WINDOW_ID}]
    assert any("already typed and sent to Mom" in s for s in out.steps)


def test_other_text_is_typed_as_written(monkeypatch):
    from backend.core import outbound_message as om

    monkeypatch.setenv(om.SIGNATURE_ENV, "~ sig")
    act = Actuator([OPEN_NOTE, CALL_MOM])

    async def scenario():
        with om.allowing([om.Outbound("call mom", "Mom", "Messages")]):
            return await h.operate("notes", "x", actuator=act, gate=Gate(), brain=brain_says(
                turn({"op": "type", "id": "e2", "text": "Mom", "mode": "replace_all"}), {"op": "done", "summary": "ok"}))
    asyncio.run(scenario())
    assert act.acts()[0]["text"] == "Mom"                        # a search for the recipient is not signed


# ---------------------------------------------------------------- how it ends otherwise
def test_a_failed_launch_ends_it_at_once(monkeypatch):
    async def open_app(name):
        return desktop_open.OpenOutcome(False, "app", name, error="Unable to find application named 'Nope'")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    act = Actuator([NOTES])
    out = run(act, Gate(), brain_says(), app="Nope")
    assert out.ended == h.REFUSED and "Unable to find application" in out.summary and not act.sent


def test_an_app_with_no_readable_controls_says_so():
    out = run(Actuator([{"elements": []}]), Gate(), brain_says())
    assert out.ended == h.NO_CONTROLS


def test_a_control_not_in_the_window_is_never_acted_on():
    act = Actuator([NOTES])
    out = run(act, Gate(), brain_says({"op": "press", "id": "e9"}, {"op": "fail", "summary": "x"}))
    assert not act.acts() and "there is no such control" in out.steps[0]


def test_operations_that_change_nothing_end_it(monkeypatch):
    monkeypatch.setenv("JARVIS_APP_HANDS_STUCK_STEPS", "2")
    act = Actuator([NOTES])
    out = run(act, Gate(), brain_says(*[{"op": "press", "id": "e1"}] * 5))
    assert out.ended == h.FAILED and "did not change" in out.summary
    # A press that changed nothing is not pressed again blind on the same
    # window (tests/core/test_hands_failure_breaker.py): asked again, refused.
    assert len(act.acts()) == 1
    assert any("not retried the same way" in s for s in out.steps), out.steps


def test_the_step_limit_ends_it(monkeypatch):
    monkeypatch.setenv("JARVIS_APP_HANDS_MAX_STEPS", "2")
    monkeypatch.setenv("JARVIS_APP_HANDS_STUCK_STEPS", "50")
    out = run(Actuator([NOTES, WRITTEN, NOTES]), Gate(),
              brain_says({"op": "press", "id": "e1"}, {"op": "press", "id": "e1"}))
    assert out.ended == h.LIMIT


def test_a_brain_that_cannot_answer_ends_it_honestly():
    async def brain(messages, tools, caller_id):
        raise RuntimeError("lane off")
    out = run(Actuator([NOTES]), Gate(), brain)
    assert out.ended == h.FAILED and not out.ok and out.as_result()["error"]


def test_the_window_is_described_within_its_budget():
    many = {"elements": [{"id": f"e{i}", "kind": "button", "label": f"Button {i}", "can": ["press"]}
                         for i in range(200)], "window": "Big"}
    text = h.describe_view(many, limit=400)
    assert len(text) <= 460 and "more controls not shown" in text and text.startswith('Window: "Big"')
    assert h.view_digest(NOTES) != h.view_digest(WRITTEN) and h.view_digest(NOTES) == h.view_digest(dict(NOTES))


# ---------------------------------------------------------------- planned as an action
def test_operate_app_is_planned_and_working_by_sight_points_to_it():
    from backend.core import agent_bindings as ab
    allowed = ab.plannable_actions()
    if sys.platform != "darwin":
        assert "operate_app" not in allowed
        return
    assert allowed.get("operate_app") == "app_hands"
    contract = ab.resolve_action("operate_app").contract
    assert set(contract.requires) == {"app_name", "goal"} and contract.confirms == {"app_name": "app"}
    sight = ab.resolve_action("interact_with_app").contract
    assert "operate_app" in sight.summary


# ---------------------------------------------------------------- the worker's transport
_FAKE_WORKER = textwrap.dedent('''
    import json, sys, time
    print(json.dumps({"ok": True, "status": "ready", "pid": 1}), flush=True)
    for line in sys.stdin:
        cmd = json.loads(line)
        if cmd.get("cmd") == "slow":
            time.sleep(0.5)
        if cmd.get("cmd") == "stale":
            print(json.dumps({"ok": True, "_rid": -1, "answer": "not yours"}), flush=True)
        print(json.dumps({"ok": True, "_rid": cmd.get("_rid"), "echo": cmd.get("cmd"),
                          "element": cmd.get("id")}), flush=True)
''')


def test_the_worker_transport_matches_answers_to_requests_and_ends_a_wedged_worker(tmp_path, monkeypatch):
    import subprocess

    from backend.ghost_hands import silent_actuator as sa

    script = tmp_path / "worker.py"
    script.write_text(_FAKE_WORKER)

    def spawn(_path):
        return subprocess.Popen([sys.executable, str(script)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=True, bufsize=0)
    monkeypatch.setattr(sa.SilentActuator, "_spawn", staticmethod(spawn))

    async def scenario():
        actuator = sa.SilentActuator()
        try:
            assert (await actuator.request({"cmd": "stale"})) == {"ok": True, "echo": "stale", "element": None}
            # An element's id reaches the worker as it was sent: the request id
            # travels under its own key (it used to overwrite "id").
            pressed = await actuator.request({"cmd": "ax_act", "view": 1, "id": "e8", "op": "press"})
            assert pressed == {"ok": True, "echo": "ax_act", "element": "e8"}
            first = actuator._proc
            assert (await actuator.request({"cmd": "slow"}, timeout=0.1)) == {"ok": False, "error": "timeout"}
            assert first.poll() is not None or not actuator._alive()   # the wedged worker is ended
            assert (await actuator.request({"cmd": "ping"})) == {"ok": True, "echo": "ping", "element": None}
            assert actuator._proc is not first                          # a fresh one answers
        finally:
            await actuator.stop()
    asyncio.run(scenario())


# ---------------------------------------------------------------- nothing readable AFTER an operation
# 2026-12-27 13:48 ("make VS Code full screen"): the press worked, the window was on its way to its own
# Space, and the next reading had no controls. That was reported as "shows no controls I can read"
# -- the step failed, a sight step was planned for a thing already done, and the app was
# remembered as unreadable. Before anything is done that reading means the app cannot be worked
# through its controls; after an operation it is what the operation did, and the brain judges it.

def test_nothing_readable_after_an_operation_is_shown_to_the_brain_not_called_a_failure():
    from backend.core import app_readability
    app_readability.reset_for_tests()
    act = Actuator([NOTES, {"elements": []}])
    brain = brain_says({"op": "press", "id": "e1"}, {"op": "done", "summary": "It is full screen."})
    out = run(act, Gate(), brain)
    assert out.ended == h.DONE and out.ok and out.summary == "It is full screen."
    assert "Window: none --" in brain.shown[1] and "after the last operation" in brain.shown[1]
    # The app was read through its controls a moment ago: it is not remembered as unreadable.
    assert app_readability.readable("notes") is True


def test_nothing_readable_that_never_changes_still_ends():
    act = Actuator([NOTES, {"elements": []}])
    again = [{"op": "menu", "path": ["Window", "Zoom"]}] * 8        # the brain keeps trying: the window never comes back
    out = run(act, Gate(), brain_says({"op": "press", "id": "e1"}, *again))
    assert out.ended == h.FAILED and "did not change" in out.summary


def test_before_anything_is_done_no_controls_is_still_no_controls_and_is_remembered():
    from backend.core import app_readability
    app_readability.reset_for_tests()
    out = run(Actuator([{"elements": []}]), Gate(), brain_says())
    assert out.ended == h.NO_CONTROLS and app_readability.readable("notes") is False
