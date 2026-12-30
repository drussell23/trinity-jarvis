"""A message in Messages: the person's conversation opened by its address,
and the message written whole into the message field (PR 6).

2026-11-17 08:28: the hands spent all 15 operations pressing and keying
through Messages and sent nothing. Measured in Messages on 2026-11-18:

* ``open -g imessage://<handle>`` switches the open conversation in 0.39 s,
  the user's front app and Space unchanged;
* the message field (``messageBodyField``) takes an AXValue set as a real
  draft (the Record audio button gives way, as when typing), a second set
  replaces the first, and an empty set clears it;
* every sent and received bubble is a text area whose AXValue can be set,
  and whose AXFocused cannot: text the app shows, not where a message goes.
"""
from __future__ import annotations

import asyncio
import subprocess
import types
from typing import Any, Dict, List

import pytest

from backend.core import app_hands as h
from backend.core import desktop_open
from backend.core import outbound_message as om
from backend.core import recipient_resolution as rr
from tests.support.words_may_leave import words_may_leave  # noqa: F401 -- a fixture

PERSON = "Brenden Sprague"
OTHER = "Brandon Chavira"


def _message(**over: Any) -> om.Outbound:
    base = dict(text="thank you", recipient=PERSON, app="Messages", contact_id="c-brenden",
                handles=("(555) 000-0002", "brenden@example.com"))
    base.update(over)
    return om.Outbound(**base)


FIELD = {"id": "e1", "kind": "text field", "label": "iMessage", "can": ["press", "set"]}
BUBBLE = {"id": "e2", "kind": "text entry area", "label": "", "value": "see you at 6", "can": ["press", "set"],
          "no_cursor": True}


def _window(title: str, field: Dict[str, Any] = FIELD, *extra: Dict[str, Any]) -> Dict[str, Any]:
    return {"window": title, "elements": [dict(field), *[dict(e) for e in extra]]}


class Actuator:
    """The CGEvent worker over a Messages window that changes as it is driven:
    *windows* in order (the last one stays)."""

    def __init__(self, windows: List[Dict[str, Any]], *, front: bool = True) -> None:
        self.windows = list(windows)
        self.front = front
        self.sent: List[Dict[str, Any]] = []
        self.view_no = 0

    def now(self) -> Dict[str, Any]:
        return self.windows[0]

    def advance(self) -> None:
        if len(self.windows) > 1:
            self.windows.pop(0)

    async def request(self, cmd: Dict[str, Any], *, timeout: Any = None) -> Dict[str, Any]:
        self.sent.append(dict(cmd))
        if cmd["cmd"] == "ax_view":
            self.view_no += 1
            return {"ok": True, "view": self.view_no, "pid": 501, "window_id": 7000, **self.now()}
        if cmd["cmd"] == "ax_front":
            return {"ok": True, "front": self.front}
        if cmd["cmd"] == "input_state":
            return {"ok": True, "typing_is_safe": True, "why_not": "", "screen_locked": False,
                    "secure_input": False, "idle_s": 60.0, "front_pid": 501}
        if cmd["cmd"] in ("ax_act", "key", "type_unicode", "enter_text"):
            self.advance()                                   # the window shows what was done
        return {"ok": True}

    def acts(self) -> List[Dict[str, Any]]:
        return [c for c in self.sent if c["cmd"] not in ("ax_view", "ax_front", "ax_window", "input_state",
                                                          "ax_surfaces")]


class Gate:
    def kill_switch_active(self) -> bool:
        return False


def brain_says(*turns: Any):
    queue = list(turns)
    shown: List[str] = []

    async def brain(messages, tools, caller_id):
        shown.append(messages[1]["content"])
        ops = queue.pop(0)
        call = types.SimpleNamespace(name=h.STEP_TOOL, parsed_arguments=lambda: dict(ops))
        return "", types.SimpleNamespace(tool_calls=[call])
    brain.shown = shown
    return brain


def turn(*ops: Dict[str, Any]) -> Dict[str, Any]:
    return {"ops": list(ops)}


@pytest.fixture(autouse=True)
def _world(monkeypatch):
    async def open_app(name, **_: Any):
        return desktop_open.OpenOutcome(True, "app", name, name, "open -a")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0.2")
    monkeypatch.setenv(om.SIGNATURE_ENV, "~ sig")
    monkeypatch.delenv("JARVIS_CONTACT_ADDRESSED_APPS", raising=False)
    monkeypatch.delenv("JARVIS_CONVERSATION_URLS", raising=False)
    om.reset_for_tests()


@pytest.fixture
def opens(monkeypatch):
    """`open -g <address>`, recorded; *switch* (set by a test) is what the
    window becomes when an address is opened."""
    from backend.core import bounded_subprocess
    seen: Dict[str, Any] = {"argv": [], "switch": {}}

    async def run_bounded_async(cmd, *, timeout, text=False, key=None, breaker=True):
        seen["argv"].append(list(cmd))
        becomes = seen["switch"].get(cmd[-1])
        if becomes is not None:
            seen["actuator"].windows[:] = becomes
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(bounded_subprocess, "run_bounded_async", run_bounded_async)
    return seen


def _operate(act: Actuator, brain: Any, messages: List[om.Outbound], app: str = "Messages") -> h.HandsOutcome:
    async def go() -> h.HandsOutcome:
        with om.allowing(messages):
            return await h.operate(app, f"send thank you to {PERSON}", actuator=act, gate=Gate(), brain=brain)
    return asyncio.run(go())


SENT = "thank you ~ sig"


# -- the address --------------------------------------------------------------------------------

def test_a_conversation_is_addressed_by_the_handle_as_messages_reads_it(monkeypatch):
    assert rr.conversation_url("Messages", "(555) 000-0002") == "imessage://5550000002"
    assert rr.conversation_url("Messages", "+1 (202) 555-0147") == "imessage://+12025550147"
    assert rr.conversation_url("Messages", "Brenden@Example.com") == "imessage://Brenden@Example.com"
    assert rr.conversation_url("Messages", "Brenden") == ""                # not a handle
    assert rr.conversation_url("Notes", "(555) 000-0002") == ""            # no conversations there
    monkeypatch.setenv("JARVIS_CONVERSATION_URLS", '{"Signal": "sgnl://chat?p={handle}"}')
    assert rr.conversation_url("Signal", "+1 555 000 0002") == "sgnl://chat?p=+15550000002"
    assert rr.conversation_url("Messages", "(555) 000-0002") == ""         # the operator's table replaces it
    monkeypatch.setenv("JARVIS_CONVERSATION_URLS", "not json")
    assert rr.conversation_url("Messages", "(555) 000-0002") == "imessage://5550000002"


def test_what_is_pending_is_what_is_not_typed_yet():
    from backend.core.command_identity import command_scope

    a, b = _message(), _message(text="see you", contact_id="c-other", recipient=OTHER)
    with command_scope("cmd-p"), om.allowing([a, b]):
        assert om.pending() == (a, b)
        om.mark_typed(a)
        assert om.pending() == (b,)


# -- the conversation is opened, not searched for -----------------------------------------------

def test_their_conversation_is_opened_by_its_address_before_the_brain_looks(opens):
    theirs = _window(PERSON)
    act = Actuator([_window(OTHER)])
    opens["actuator"] = act
    # Return sends it: the field is empty again.
    opens["switch"] = {"imessage://5550000002": [theirs, _window(PERSON, dict(FIELD, value=SENT)), _window(PERSON)]}
    brain = brain_says(turn({"op": "type", "id": "e1", "text": "thank you", "mode": "replace_all"}, {"op": "keys", "keys": "return"},
                            {"op": "done", "summary": "Sent."}))
    out = _operate(act, brain, [_message()])
    assert opens["argv"] == [["open", "-g", "imessage://5550000002"]]
    assert f'Window: "{PERSON}"' in brain.shown[0]                         # the brain starts in their conversation
    assert out.steps[0] == f"opened the conversation with {PERSON}"
    assert [(c["id"], c["text"]) for c in act.acts() if c.get("op") == "set"] == [("e1", SENT)]
    assert out.ok


def test_a_conversation_already_theirs_is_not_opened_again(opens):
    act = Actuator([_window(PERSON)])
    opens["actuator"] = act
    _operate(act, brain_says(turn({"op": "fail", "summary": "stop here"})), [_message()])
    assert opens["argv"] == []


def test_each_handle_is_tried_until_the_window_is_theirs(opens):
    act = Actuator([_window(OTHER)])
    opens["actuator"] = act
    opens["switch"] = {"imessage://brenden@example.com": [_window(PERSON)]}      # the number opens nothing of theirs
    brain = brain_says(turn({"op": "fail", "summary": "stop here"}))
    out = _operate(act, brain, [_message()])
    assert opens["argv"] == [["open", "-g", "imessage://5550000002"], ["open", "-g", "imessage://brenden@example.com"]]
    assert out.steps[0] == f"opened the conversation with {PERSON}"


def test_a_conversation_that_will_not_open_is_left_to_the_window_and_still_bound(opens):
    act = Actuator([_window(OTHER)])
    opens["actuator"] = act
    brain = brain_says(turn({"op": "type", "id": "e1", "text": "thank you", "mode": "replace_all"}), turn({"op": "fail", "summary": "x"}))
    out = _operate(act, brain, [_message()])
    assert len(opens["argv"]) == 2
    assert "could not be opened by its address" in out.steps[0]
    assert not [c for c in act.acts() if c.get("op") == "set"]              # never into another's conversation
    assert any("approved for Brenden Sprague only" in s for s in out.steps)


def test_messages_to_several_people_are_not_opened_for_one_of_them(opens):
    act = Actuator([_window(OTHER)])
    opens["actuator"] = act
    two = [_message(), _message(text="see you", recipient=OTHER, contact_id="c-other", handles=("555 000 0003",))]
    _operate(act, brain_says(turn({"op": "fail", "summary": "x"})), two)
    assert opens["argv"] == []


def test_an_app_without_conversations_is_never_opened_by_address(opens):
    act = Actuator([_window("Notes")])
    opens["actuator"] = act
    _operate(act, brain_says(turn({"op": "fail", "summary": "x"})), [_message(app="Notes")], app="Notes")
    assert opens["argv"] == []


def test_an_app_the_operator_does_not_address_by_contact_is_never_opened_by_address(opens, monkeypatch):
    monkeypatch.setenv("JARVIS_CONTACT_ADDRESSED_APPS", "Slack")       # Messages is not one, by the operator's word
    act = Actuator([_window(OTHER)])
    opens["actuator"] = act
    _operate(act, brain_says(turn({"op": "fail", "summary": "x"})), [_message()])
    assert opens["argv"] == []
    assert [c["cmd"] for c in act.sent].count("ax_view") == 1           # not even read for a conversation


# -- the message is written whole, into the message field -------------------------------------

def test_a_leftover_draft_is_replaced_in_one_write_never_cut_back(opens):
    draft = _window(PERSON, dict(FIELD, value="thank yo"))
    act = Actuator([draft, _window(PERSON, dict(FIELD, value=SENT)), _window(PERSON)])
    opens["actuator"] = act
    brain = brain_says(turn({"op": "type", "id": "e1", "text": "thank you", "mode": "replace_all"}, {"op": "keys", "keys": "return"},
                            {"op": "done", "summary": "Sent."}))
    out = _operate(act, brain, [_message()])
    assert out.ok
    assert [(c["cmd"], c.get("op"), c.get("text"), c.get("name")) for c in act.acts()] == [
        ("ax_act", "set", SENT, None), ("key", None, None, "return")]          # no delete, no backspace


def test_a_draft_in_a_field_that_takes_only_keystrokes_is_selected_and_typed_over(opens):
    keyed = dict(FIELD, can=["press"], value="thank yo")
    act = Actuator([_window(PERSON, keyed), _window(PERSON, keyed),
                    _window(PERSON, dict(keyed, value=SENT))])
    opens["actuator"] = act
    brain = brain_says(turn({"op": "type", "id": "e1", "text": "thank you", "mode": "replace_all"}, {"op": "done", "summary": "Typed."}))
    out = _operate(act, brain, [_message()])
    acts = [(c["cmd"], c.get("mode"), c.get("text")) for c in act.acts()]
    # Replaced as a whole by the one way text is entered at the cursor: the
    # worker puts its selection over all of the draft (and reads that back)
    # before a key is typed, or refuses -- never a shortcut, never cut back.
    assert acts[-1] == ("enter_text", "replace_all", SENT)
    assert not [c for c in act.acts() if c["cmd"] in ("key", "type_unicode")]
    assert out.ok


def test_a_message_is_never_written_into_text_the_app_only_shows(opens):
    act = Actuator([_window(PERSON, FIELD, BUBBLE)])
    opens["actuator"] = act
    brain = brain_says(turn({"op": "type", "id": "e2", "text": "thank you", "mode": "replace_all"}), turn({"op": "fail", "summary": "x"}))
    out = _operate(act, brain, [_message()])
    assert not [c for c in act.acts() if c.get("op") == "set"]
    assert any("text the app shows, not where a message is entered" in s for s in out.steps)
    assert '(shown text, not an input)' in brain.shown[0]


def test_a_message_with_no_field_seen_is_not_typed_blind(opens):
    act = Actuator([{"window": PERSON, "elements": [{"id": "e1", "kind": "button", "label": "add", "can": ["press"]}]}])
    opens["actuator"] = act
    brain = brain_says(turn({"op": "type", "id": h.FOCUSED, "text": "thank you", "mode": "replace_all", "expect_kind": "text_field"}), turn({"op": "fail", "summary": "x"}))
    out = _operate(act, brain, [_message()])
    assert not [c for c in act.acts() if c["cmd"] in ("type_unicode", "enter_text", "ax_act")]
    assert any("no control with the cursor can be read in the window" in s for s in out.steps)


def test_a_field_that_does_not_hold_exactly_the_message_is_emptied_and_it_is_not_counted_typed(opens):
    from backend.core.command_identity import command_scope

    wrong = _window(PERSON, dict(FIELD, value="thank you ~ sigthank yo"))
    act = Actuator([_window(PERSON), wrong, _window(PERSON), _window(PERSON, dict(FIELD, value=SENT))])
    opens["actuator"] = act
    brain = brain_says(turn({"op": "type", "id": "e1", "text": "thank you", "mode": "replace_all"}, {"op": "keys", "keys": "return"}),
                       turn({"op": "type", "id": "e1", "text": "thank you", "mode": "replace_all"}, {"op": "done", "summary": "Typed."}))

    async def go() -> h.HandsOutcome:
        with command_scope("cmd-m"), om.allowing([_message()]):
            return await h.operate("Messages", "send it", actuator=act, gate=Gate(), brain=brain)
    out = asyncio.run(go())
    sets = [c.get("text") for c in act.acts() if c.get("op") == "set"]
    assert sets == [SENT, "", SENT]                                         # written, emptied, written again
    assert not [c for c in act.acts() if c["cmd"] == "key"]                 # the wrong text was never sent
    assert any("not exactly the message, and was emptied" in s for s in out.steps)
    assert out.ok


def test_the_brain_is_told_what_each_way_of_writing_does_to_what_the_field_holds():
    """It used to be told every write replaced the field's whole text; that
    is now one of three ways, each said, and each what the code does."""
    assert "replace_all (in place of everything it holds" in h._SYSTEM
    assert "append (after everything the control holds)" in h._SYSTEM
    assert "insert_at_cursor (at the cursor, the rest kept)" in h._SYSTEM


# -- the worker tells shown text from an input --------------------------------------------------

def test_the_worker_marks_settable_text_that_cannot_take_the_cursor(monkeypatch):
    from tests.core.test_ax_view_fields import _Node, _view

    compose = _Node("AXTextField", AXRoleDescription="text field", AXPlaceholderValue="iMessage",
                    actions=["AXPress"], settable={"AXValue", "AXFocused"})
    bubble = _Node("AXTextArea", AXRoleDescription="text entry area", AXValue="see you at 6",
                   actions=["AXPress"], settable={"AXValue"})
    empty_editor = _Node("AXTextArea", AXRoleDescription="text entry area", actions=["AXShowMenu"],
                         settable={"AXValue"})
    window = _Node("AXWindow", AXTitle=PERSON, children=[_Node("AXGroup", children=[bubble]), compose, empty_editor])
    elements = _view(monkeypatch, window)
    by_label = {(e["label"], e.get("value")): e for e in elements}
    assert by_label[("", "see you at 6")].get("no_cursor") is True
    assert "no_cursor" not in by_label[("iMessage", None)]
    assert all("no_cursor" not in e for e in elements if not e.get("value"))   # an empty editor is a place to write
