"""Each operation of the hands is verified by its own effect, for as long as that has taken before.

2026-11-23 12:33, live, "after the line live test one write i love dogs":
the hands chose four operations in 1.37 s (focus, keys, keys, type) and then
spent 6.09 s doing them -- after each one the window was read for up to 1.5 s
for a change in what it shows, and giving a text area the cursor, or moving
the cursor with a key press, changed nothing that was looked at. A second
model call (2.48 s) then only said "done".

The worker here is the scripted stand-in of tests/core/test_app_hands.py:
nothing touches an app.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List

import pytest

from backend.core import app_hands as h
from backend.core import desktop_open, ghost_mode
from backend.ghost_hands import cgevent_worker as worker
from tests.core.test_app_hands import Actuator, Gate, brain_says, run
from tests.core.test_ax_view_fields import _FakeAX, _Node
from tests.support.words_may_leave import words_may_leave  # noqa: F401 -- a fixture


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    async def open_app(name):                                    # the app is "open": no real launcher
        return desktop_open.OpenOutcome(True, "app", name, name.title(), "open -a")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    monkeypatch.delenv("JARVIS_APP_HANDS_SETTLE_MIN_S", raising=False)
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "2")          # a ceiling long enough to notice a full wait
    h.reset_for_tests()
    yield
    h.reset_for_tests()


def doc(value="live test one", *, focused=False, caret=None, chars=None, extra=(), **window) -> Dict[str, Any]:
    """TextEdit's window: its text area, and whatever else."""
    area = {"id": "e1", "kind": "text entry area", "label": "", "value": value, "can": ["press", "set"],
            "role": "AXTextArea"}
    if focused:
        area["focused"] = True
    if caret is not None:
        area["caret"], area["selected"] = caret, 0
    if chars is not None:
        area["chars"] = chars
    return {"elements": [area, *extra], **window}


def timed(act, brain, **kw):
    began = time.monotonic()
    out = run(act, Gate(), brain, app="textedit", goal="write i love dogs on a new line", **kw)
    return out, time.monotonic() - began


# ------------------------------------------------------------------ evidence of each kind
def test_giving_a_field_the_cursor_is_verified_by_the_cursor_being_there():
    """Already there: true at the first reading, nothing waited for."""
    act = Actuator([doc(focused=True)])
    out, took = timed(act, brain_says({"ops": [{"op": "focus", "id": "e1"}], "finish_if_verified": True,
                                       "summary": "The document has the cursor."}))
    assert out.ok and out.summary == "The document has the cursor." and took < 0.5
    assert "(the control has the cursor)" in out.steps[0]


def test_pressing_a_text_area_is_verified_the_same_way():
    act = Actuator([doc(), doc(focused=True)])                   # the press gave it the cursor
    out, took = timed(act, brain_says({"ops": [{"op": "press", "id": "e1"}], "finish_if_verified": True,
                                       "summary": "ok"}))
    assert out.ok and took < 0.5 and "(the control has the cursor)" in out.steps[0]


def test_a_key_press_that_moves_the_cursor_is_seen_to():
    """Cmd+Down in a text: nothing a reader sees changes -- the cursor does."""
    act = Actuator([doc(focused=True, caret=0, chars=13), doc(focused=True, caret=13, chars=13)])
    out, took = timed(act, brain_says({"ops": [{"op": "keys", "keys": "cmd+down"}], "finish_if_verified": True,
                                       "summary": "ok"}))
    assert out.ok and took < 0.5 and "(the window changed)" in out.steps[0]


def test_the_cursor_is_part_of_what_a_window_shows():
    assert h.view_digest(doc(focused=True, caret=0, chars=13)) != h.view_digest(doc(focused=True, caret=13, chars=13))
    assert h.view_digest(doc(focused=True, caret=13, chars=13)) != h.view_digest(doc(focused=True, caret=13, chars=14))
    assert h.view_digest(doc()) != h.view_digest(doc(dialog=True))
    assert h.view_digest(doc(focused=True, caret=3, chars=13)) == h.view_digest(doc(focused=True, caret=3, chars=13))


def test_text_written_deep_into_a_long_document_is_verified_by_its_length():
    """Its value as shown is its first 200 characters: they do not change."""
    long = "x" * 200
    act = Actuator([doc(long, focused=True, caret=900, chars=900), doc(long, focused=True, caret=911, chars=911)])
    out, took = timed(act, brain_says({"ops": [{"op": "type", "id": "e1", "text": "i love dogs",
                                                "mode": "insert_at_cursor"}],
                                       "finish_if_verified": True, "summary": "ok"}))
    assert out.ok and took < 0.5 and "(the field holds the text)" in out.steps[0]


def test_text_that_is_already_there_is_verified_by_being_there():
    act = Actuator([doc("i love dogs", focused=True)], reflect=True)
    out, took = timed(act, brain_says({"ops": [{"op": "type", "id": "e1", "text": "i love dogs",
                                                "mode": "replace_all"}],
                                       "finish_if_verified": True, "summary": "ok"}))
    assert out.ok and took < 0.5


# ------------------------------------------------------------------ nothing fires on an unverified window
def test_the_operations_stop_at_the_first_one_that_is_not_verified(monkeypatch):
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0.1")
    act = Actuator([doc(focused=True, caret=13, chars=13)])      # the key press shows nothing at all
    brain = brain_says({"ops": [{"op": "keys", "keys": "cmd+down"}, {"op": "keys", "keys": "cmd+right"},
                                {"op": "type", "id": "focused", "text": "i love dogs", "mode": "append",
                                 "expect_kind": "text_area"}],
                        "finish_if_verified": True, "summary": "Wrote it."},
                       {"ops": [{"op": "fail", "summary": "the cursor would not move"}], "finish_if_verified": False})
    out, _ = timed(act, brain)
    assert out.ended == h.FAILED
    assert len(act.acts()) == 1                                  # one key press, and nothing after it
    assert "no change seen in the window: the window changed was looked for" in brain.shown[1]
    assert "cmd+right" not in brain.shown[1] and "i love dogs" not in brain.shown[1].split("Done so far")[-1]


def test_a_dialog_that_appears_stops_the_rest(monkeypatch):
    """Cmd+O worked -- a sheet came down. What the brain chose next was for
    the window it had seen: it is shown the sheet instead."""
    sheet = doc(focused=False, dialog=True, window="Save",
                extra=[{"id": "e2", "kind": "text field", "label": "Save As", "can": ["set"], "focused": True}])
    act = Actuator([doc(focused=True), sheet])
    brain = brain_says({"ops": [{"op": "keys", "keys": "cmd+o"},
                                {"op": "type", "id": "focused", "text": "Notes", "mode": "replace_all",
                                 "expect_kind": "text_field"}],
                        "finish_if_verified": True, "summary": "Opened."},
                       {"ops": [{"op": "fail", "summary": "stopped at the sheet"}], "finish_if_verified": False})
    out, _ = timed(act, brain)
    assert out.ended == h.FAILED and len(act.acts()) == 1         # the shortcut; nothing was typed into the sheet
    assert "(the window changed); then stopped: a dialog appeared" in brain.shown[1]


def test_another_app_coming_to_the_front_stops_the_rest():
    act = Actuator([doc(focused=True, front=True), doc(focused=True, caret=5, front=False)])
    brain = brain_says({"ops": [{"op": "keys", "keys": "right"}, {"op": "keys", "keys": "left"}],
                        "finish_if_verified": True, "summary": "x"},
                       {"ops": [{"op": "fail", "summary": "lost the front"}], "finish_if_verified": False})
    out, _ = timed(act, brain)
    assert out.ended == h.FAILED and len(act.acts()) == 1
    assert "then stopped: Textedit is no longer in front" in brain.shown[1]


def test_a_dialog_that_was_already_there_is_not_a_surprise():
    run_ = h._Run(type("W", (), {"ghost": False})())
    assert h._surprise({"dialog": True}, {"dialog": True}, run_, "Notes") == ""
    assert h._surprise({}, {"dialog": True, "window": "Save"}, run_, "Notes") == "a dialog appeared (Save)"
    assert h._surprise({"front": True}, {"front": False}, run_, "Notes") == "Notes is no longer in front"
    assert h._surprise({"front": False}, {"front": False}, run_, "Notes") == ""          # it never was: not drift
    assert h._surprise({}, {}, run_, "Notes") == ""                                       # a worker that does not say
    ghost = h._Run(type("W", (), {"ghost": True})())
    assert h._surprise({"front": True}, {"front": False}, ghost, "Notes") == ""           # on JARVIS's own display


# ------------------------------------------------------------------ as long as it has taken before
def test_with_nothing_learned_the_window_is_read_for_the_most_allowed(monkeypatch):
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0.4")
    assert h.settle_bound_s("TextEdit", "keys") == 0.4
    act = Actuator([doc(focused=True, caret=13, chars=13)])
    _, took = timed(act, brain_says({"ops": [{"op": "keys", "keys": "cmd+down"}], "finish_if_verified": False},
                                    {"ops": [{"op": "fail", "summary": "x"}], "finish_if_verified": False}))
    assert 0.35 <= took < 1.5


def test_the_wait_becomes_what_this_operation_has_taken_in_this_app():
    for _ in range(6):
        h._learn_shown("TextEdit", "keys", 0.04)                 # key presses show in 40 ms here
    assert h.settle_bound_s("textedit", "keys") == pytest.approx(h.settle_floor_s())      # never under the floor
    assert h.settle_bound_s("TextEdit", "menu") == h.settle_bound_s("TextEdit", "keys")   # any operation in the app
    assert h.settle_bound_s("Notes", "keys") == h.settle_s()                               # another app: not known
    h._learn_shown("TextEdit", "menu", 0.9)                                               # menus are slower here
    assert h.settle_bound_s("TextEdit", "menu") > 0.9 and h.settle_bound_s("TextEdit", "keys") < 0.5
    for _ in range(4):
        h._learn_shown("Slow App", "press", 30.0)
    assert h.settle_bound_s("Slow App", "press") == h.settle_s()                           # never over the ceiling


def test_an_operation_that_shows_nothing_costs_what_one_usually_takes_not_the_ceiling():
    for _ in range(6):
        h._learn_shown("Textedit", "keys", 0.04)
    act = Actuator([doc(focused=True, caret=13, chars=13)])      # cursor already at the end: cmd+down shows nothing
    _, took = timed(act, brain_says({"ops": [{"op": "keys", "keys": "cmd+down"}], "finish_if_verified": False},
                                    {"ops": [{"op": "fail", "summary": "x"}], "finish_if_verified": False}))
    assert took < 0.8                                            # the ceiling here is 2 s


def test_what_is_seen_is_learned():
    act = Actuator([doc(focused=True, caret=0, chars=13), doc(focused=True, caret=13, chars=13)])
    timed(act, brain_says({"ops": [{"op": "keys", "keys": "cmd+down"}], "finish_if_verified": True, "summary": "ok"}))
    assert h._SHOWN[("textedit", "keys")].count == 1 and h._SHOWN[("textedit", "")].count == 1
    assert h.settle_bound_s("Textedit", "keys") < h.settle_s()


# ------------------------------------------------------------------ finishing in the same turn
def test_the_live_turn_is_one_brain_call_and_no_waiting():
    """"After the line live test one, write i love dogs": what is there is
    kept and the new line goes after it -- one operation that says so,
    verified by the text being there."""
    views = [doc("live test one", focused=True, caret=13, chars=13),
             doc("live test one\ni love dogs", focused=True, caret=25, chars=25)]
    act = Actuator(views)
    brain = brain_says({"ops": [{"op": "type", "id": "e1", "text": "\ni love dogs", "mode": "append"}],
                        "finish_if_verified": True, "summary": "Wrote i love dogs on a new line."})
    out, took = timed(act, brain)
    assert out.ok and out.summary == "Wrote i love dogs on a new line."
    assert len(brain.shown) == 1 and took < 1.0                  # it was 2 calls and 10.4 s
    assert act.acts() == [{"cmd": "ax_act", "view": 1, "id": "e1", "op": "set", "text": "\ni love dogs",
                           "mode": "append"}]
    assert "(the field holds the text)" in out.steps[0]


def test_several_operations_that_change_nothing_for_good_are_one_turn():
    """focus, move the cursor, move it again: each verified, none of them
    something that cannot be undone."""
    views = [doc(focused=False), doc(focused=True, caret=0, chars=13), doc(focused=True, caret=13, chars=13),
             doc(focused=True, caret=0, chars=13)]
    act = Actuator(views)
    brain = brain_says({"ops": [{"op": "focus", "id": "e1"}, {"op": "keys", "keys": "cmd+down"},
                                {"op": "keys", "keys": "cmd+up"}],
                        "finish_if_verified": True, "summary": "The cursor is at the start."})
    out, took = timed(act, brain)
    assert out.ok and len(brain.shown) == 1 and took < 1.0 and len(out.steps) == 3
    assert all("no change seen" not in s for s in out.steps)


def test_without_finish_if_verified_the_brain_sees_the_window_again():
    act = Actuator([doc(focused=True, caret=0, chars=13), doc(focused=True, caret=13, chars=13)])
    brain = brain_says({"ops": [{"op": "keys", "keys": "cmd+down"}], "finish_if_verified": False},
                       {"ops": [{"op": "done", "summary": "The cursor is at the end."}], "finish_if_verified": False})
    out, _ = timed(act, brain)
    assert out.ok and len(brain.shown) == 2


def test_finish_if_verified_is_a_done_that_stands_only_on_verified_operations():
    assert h._ops_of({"ops": [{"op": "press", "id": "e1"}], "finish_if_verified": True, "summary": "Pressed."}) == [
        {"op": "press", "id": "e1"}, {"op": "done", "summary": "Pressed."}]
    assert h._ops_of({"ops": [{"op": "press", "id": "e1"}], "finish_if_verified": False}) == [{"op": "press", "id": "e1"}]
    assert h._ops_of({"ops": [{"op": "press", "id": "e1"}], "finish_if_verified": "yes"}) == [{"op": "press", "id": "e1"}]
    # An ending the brain wrote itself is not doubled.
    assert h._ops_of({"ops": [{"op": "done", "summary": "x"}], "finish_if_verified": True, "summary": "y"}) == [
        {"op": "done", "summary": "x"}]
    assert h._ops_of({"ops": [{"op": "fail", "summary": "x"}], "finish_if_verified": True}) == [{"op": "fail", "summary": "x"}]


def test_the_brain_must_say_whether_its_operations_finish_the_goal():
    params = h.step_tool()["function"]["parameters"]
    assert params["required"] == ["ops", "finish_if_verified"]
    assert params["properties"]["finish_if_verified"]["type"] == "boolean" and "summary" in params["properties"]
    assert "finish_if_verified" in h._SYSTEM and "first one that is not verified" in h._SYSTEM


# ------------------------------------------------------------------ what the worker reads
class _WithCursor(_FakeAX):
    kAXValueCFRangeType = "range"

    def AXUIElementCopyAttributeValue(self, node, name, _):
        if name == "AXURL":
            return 1, None
        value = node.attrs.get(name)
        return (0, value) if value is not None else (1, None)

    def AXValueGetValue(self, value, kind, _):
        return True, value


def _range(location, length):
    return type("Range", (), {"location": location, "length": length})()


def _read(monkeypatch, window: _Node) -> Dict[str, Any]:
    monkeypatch.setattr(worker, "_ax", lambda: _WithCursor(window))
    monkeypatch.setattr(worker, "_window", lambda app: window)
    out = worker._do_ax_view({"pid": 1, "app": "TextEdit"})
    assert out["ok"]
    return out


def test_the_focused_text_control_says_where_its_cursor_is(monkeypatch):
    area = _Node("AXTextArea", AXRoleDescription="text entry area", AXFocused=True, AXValue="live test one",
                 AXSelectedTextRange=_range(13, 0), AXNumberOfCharacters=13, settable={"AXValue"})
    other = _Node("AXTextField", AXRoleDescription="text field", AXValue="find", AXSelectedTextRange=_range(2, 0),
                  AXNumberOfCharacters=4, settable={"AXValue"})
    out = _read(monkeypatch, _Node("AXWindow", AXTitle="Untitled", children=[area, other]))
    focused, unfocused = out["elements"]
    assert (focused["caret"], focused["selected"], focused["chars"]) == (13, 0, 13)
    assert "caret" not in unfocused and "chars" not in unfocused       # only the one a key press would move
    assert out["dialog"] is False and "front" in out


def test_a_password_fields_length_is_never_read_out(monkeypatch):
    secret = _Node("AXTextField", AXSubrole="AXSecureTextField", AXRoleDescription="secure text field",
                   AXTitle="Password", AXFocused=True, AXValue="hunter2", AXSelectedTextRange=_range(7, 0),
                   AXNumberOfCharacters=7, settable={"AXValue"})
    [entry] = _read(monkeypatch, _Node("AXWindow", AXTitle="Sign in", children=[secret]))["elements"]
    assert entry["secure"] is True and not {"value", "caret", "selected", "chars"} & set(entry)


def test_a_dialog_and_a_window_with_a_sheet_say_so(monkeypatch):
    button = _Node("AXButton", AXRoleDescription="button", AXTitle="Save", actions=["AXPress"])
    assert _read(monkeypatch, _Node("AXWindow", AXTitle="Open", AXSubrole="AXDialog", children=[button]))["dialog"] is True
    sheet = _Node("AXSheet", children=[button])
    assert _read(monkeypatch, _Node("AXWindow", AXTitle="Untitled", AXSubrole="AXStandardWindow",
                                    children=[sheet]))["dialog"] is True
    assert _read(monkeypatch, _Node("AXWindow", AXTitle="Untitled", AXSubrole="AXStandardWindow",
                                    children=[button]))["dialog"] is False


def test_a_control_that_does_not_say_where_its_cursor_is_adds_nothing(monkeypatch):
    area = _Node("AXTextArea", AXRoleDescription="text entry area", AXFocused=True, AXValue="x", settable={"AXValue"})
    [entry] = _read(monkeypatch, _Node("AXWindow", AXTitle="Untitled", children=[area]))["elements"]
    assert entry["focused"] is True and "caret" not in entry


# ------------------------------------------------------------------ the goal's ledger
@pytest.fixture
def ledgers(monkeypatch):
    """Every causal ledger a goal opens, as the test can read it afterwards."""
    from backend.vision import causal_ledger

    opened: List[Any] = []
    real = causal_ledger.CausalLedger.begin

    def begin(self, **kw):
        if self not in opened:
            opened.append(self)
        return real(self, **kw)
    monkeypatch.setattr(causal_ledger.CausalLedger, "begin", begin)
    return opened


def mail(sent: bool = False, **window) -> Dict[str, Any]:
    send = {"id": "e1", "kind": "button", "label": "Send", "can": ["press"]}
    body = {"id": "e2", "kind": "text entry area", "label": "", "value": "" if sent else "running late", "can": ["set"]}
    return {"elements": [send, body], **window}


def test_every_operation_is_in_the_ledger_with_the_window_before_and_after(ledgers):
    views = [doc("live test one", focused=True, caret=0, chars=13),
             doc("live test one", focused=True, caret=13, chars=13),
             doc("live test one\ni love dogs", focused=True, caret=25, chars=25)]
    act = Actuator(views)
    out, _ = timed(act, brain_says({"ops": [{"op": "keys", "keys": "cmd+down"},
                                            {"op": "type", "id": "focused", "text": "\ni love dogs",
                                             "mode": "insert_at_cursor", "expect_kind": "text_area"}],
                                    "finish_if_verified": True, "summary": "Wrote it."}))
    assert out.ok
    [book] = ledgers
    first, second = book.steps
    assert (first.intent, first.modality, first.outcome, first.said) == ("key", "keyboard", "done", "the window changed")
    assert first.pre.ax == h.view_digest({"ok": True, "view": 1, "window": "W", **views[0]})
    assert first.post.ax != first.pre.ax and first.changed(0.0) is True
    assert (second.intent, second.typed, second.outcome) == ("type", 12, "done") and second.pre == first.post
    # What was typed is never in it: only how much.
    assert "i love dogs" not in book.summary() and "12 characters" in book.summary()


def test_a_send_that_took_effect_is_not_done_again_on_the_same_window(ledgers):
    """The brain, shown the window after its press, asks for the press again:
    a message is sent once."""
    act = Actuator([mail(), mail(sent=True)])
    brain = brain_says({"ops": [{"op": "press", "id": "e1"}], "finish_if_verified": False},
                       {"ops": [{"op": "press", "id": "e1"}], "finish_if_verified": True, "summary": "Sent."},
                       {"ops": [{"op": "done", "summary": "It was sent."}], "finish_if_verified": False})
    out, _ = timed(act, brain)
    assert out.ok and out.summary == "It was sent."
    assert [c for c in act.acts() if c["cmd"] == "ax_act"] == [{"cmd": "ax_act", "view": 1, "id": "e1", "op": "press"}]
    assert "not done twice" in brain.shown[2]
    assert [s.effect for s in ledgers[0].steps] == ["side_effecting"]


def test_an_operation_that_showed_nothing_is_not_retried_the_same_way(monkeypatch, ledgers):
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0.05")
    act = Actuator([mail()])                                     # Send is pressed and nothing shows
    brain = brain_says({"ops": [{"op": "press", "id": "e1"}], "finish_if_verified": True, "summary": "Sent."},
                       {"ops": [{"op": "press", "id": "e1"}], "finish_if_verified": True, "summary": "Sent."},
                       {"ops": [{"op": "fail", "summary": "Send does nothing."}], "finish_if_verified": False})
    out, _ = timed(act, brain)
    assert out.ended == h.FAILED and len([c for c in act.acts() if c["cmd"] == "ax_act"]) == 1
    assert "not retried the same way" in brain.shown[2]
    # In the ledger it is a step that was done and NOT seen to take effect -- never one that was.
    [pressed] = ledgers[0].steps
    assert pressed.outcome == "done" and pressed.said == "not seen: the window changed"
    assert pressed.changed(0.0) is False


def test_a_repeat_the_brain_wrote_in_one_turn_is_allowed_once_it_has_seen_the_first(ledgers):
    """Return twice for a blank line. Return can send: nothing is done after
    one until the window has been seen -- and then the second, which the
    brain wrote in the same decision, is not refused as a blind repeat."""
    views = [doc("a", focused=True, caret=1, chars=1), doc("a\n", focused=True, caret=2, chars=2),
             doc("a\n\n", focused=True, caret=3, chars=3)]
    act = Actuator(views)
    twice = {"ops": [{"op": "keys", "keys": "return"}, {"op": "keys", "keys": "return"}],
             "finish_if_verified": True, "summary": "A blank line."}
    brain = brain_says(twice, {"ops": [{"op": "keys", "keys": "return"}], "finish_if_verified": True,
                               "summary": "A blank line."})
    out, _ = timed(act, brain)
    assert out.ok and len(act.acts()) == 2 and len(brain.shown) == 2
    assert "then stopped: that cannot be undone" in brain.shown[1]
    assert [s.outcome for s in ledgers[0].steps] == ["done", "done"]


def test_with_no_ledger_the_hands_work_as_before(monkeypatch, caplog):
    """The policy that says which operations change the world cannot be
    read: said once, and the goal is still carried out."""
    from backend.vision import causal_ledger

    class Unreadable:
        def __init__(self, *a, **k):
            raise ValueError("vision_loop.effects is not in the policy")
    monkeypatch.setattr(causal_ledger, "CausalLedger", Unreadable)
    act = Actuator([doc(focused=True, caret=0, chars=13), doc(focused=True, caret=13, chars=13),
                    doc(focused=True, caret=0, chars=13)])
    two = {"ops": [{"op": "keys", "keys": "cmd+down"}, {"op": "keys", "keys": "cmd+up"}],
           "finish_if_verified": True, "summary": "ok"}
    brain = brain_says(two, {"ops": [{"op": "keys", "keys": "cmd+up"}], "finish_if_verified": True, "summary": "ok"})
    brain_calls = brain.shown
    with caplog.at_level("WARNING"):
        out, _ = timed(act, brain)
    # With nothing to say which operations cannot be undone, each is taken
    # to be one: they go one at a time, the window seen between them.
    assert out.ok and len(act.acts()) == 2 and len(brain_calls) == 2
    said = [r.getMessage() for r in caplog.records if "no causal ledger" in r.getMessage()]
    assert len(said) == 1 and "repeats are not checked" in said[0]


def test_each_operation_is_a_named_stage_of_the_turn(tmp_path, monkeypatch):
    """The six seconds between the brain's calls had no name in the trace."""
    import asyncio
    import json

    from backend.core import turn_trace

    written = tmp_path / "turn-traces.jsonl"
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(written))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0.05")
    turn_trace.reset_for_tests()
    act = Actuator([doc(focused=True, caret=0, chars=13), doc(focused=True, caret=13, chars=13)])
    brain = brain_says({"ops": [{"op": "keys", "keys": "cmd+down"}, {"op": "keys", "keys": "cmd+up"}],
                        "finish_if_verified": True, "summary": "x"},
                       {"ops": [{"op": "fail", "summary": "x"}], "finish_if_verified": False})

    async def go():
        async with turn_trace.turn("hands-1", text="move the cursor"):
            await h.operate("textedit", "move the cursor", actuator=act, gate=Gate(), brain=brain)
        for _ in range(100):
            if written.exists():
                return json.loads(written.read_text().splitlines()[0])
            await asyncio.sleep(0.02)
    record = asyncio.run(go())
    turn_trace.reset_for_tests()
    ops = [s for s in record["spans"] if s["name"] == "hands.op"]
    assert [(s["attrs"]["op"], s["attrs"]["verified"]) for s in ops] == [("keys", "True"), ("keys", "False")]
    assert ops[0]["attrs"]["evidence"] == "the window changed" and float(ops[1]["attrs"]["waited_ms"]) >= 40


# ------------------------------------------------------------------ each operation says what it meant (L7)
# Live 2026-11-27: a Notes edit ended "Notes did not change after my last 3
# operations" after six operations, and the trace said only their kinds: not
# which control each was aimed at, nor what the failed ones answered.

def _traced(monkeypatch, tmp_path, act, brain, app="notes"):
    import asyncio
    import json

    from backend.core import turn_trace

    written = tmp_path / "turn-traces.jsonl"
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(written))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0.05")
    turn_trace.reset_for_tests()

    async def go():
        async with turn_trace.turn("hands-l7", text="replace the note"):
            await h.operate(app, "replace the note", actuator=act, gate=Gate(), brain=brain)
        for _ in range(250):
            if written.exists():
                return json.loads(written.read_text().splitlines()[0])
            await asyncio.sleep(0.02)
    try:
        record = asyncio.run(go())
    finally:
        turn_trace.reset_for_tests()
    return [s["attrs"] for s in record["spans"] if s["name"] == "hands.op"]


class Refusing(Actuator):
    """A worker whose press of the note's body fails, as Notes' did."""

    async def request(self, cmd, *, timeout=None):
        if cmd["cmd"] == "ax_act" and cmd.get("op") == "press":
            self.sent.append(dict(cmd))
            return {"ok": False, "error": "it cannot be pressed"}
        return await super().request(cmd, timeout=timeout)


def test_a_failed_operation_says_the_control_it_meant_and_what_it_answered_never_its_text(monkeypatch, tmp_path):
    act = Refusing([doc("Sam Jack Sydney Darius")])
    brain = brain_says({"ops": [{"op": "press", "id": "e1"}], "finish_if_verified": False},
                       {"ops": [{"op": "fail", "summary": "x"}], "finish_if_verified": False})
    [op] = _traced(monkeypatch, tmp_path, act, brain)
    assert (op["op"], op["verified"], op["outcome"]) == ("press", "False", "failed")
    assert (op["target"], op["target_kind"], op["target_can"]) == ("e1", "text entry area", "press,set")
    assert op["error"] == "it cannot be pressed"
    assert "Sam Jack" not in str(op) and "target_label" not in op            # the note's text is not in the trace


def test_a_done_operation_says_its_control_and_label_too(monkeypatch, tmp_path):
    button = {"id": "e2", "kind": "button", "label": "New Note", "can": ["press"]}
    act = Actuator([doc(extra=[button]), doc("", extra=[button])])
    brain = brain_says({"ops": [{"op": "press", "id": "e2"}], "finish_if_verified": True, "summary": "ok"})
    [op] = _traced(monkeypatch, tmp_path, act, brain)
    assert (op["target"], op["target_label"], op["target_kind"], op["outcome"] if "outcome" in op else "") == (
        "e2", "New Note", "button", "")
    assert "error" not in op


def test_a_click_on_the_users_screen_is_the_hands_own_refusal_and_nothing_is_dispatched(monkeypatch, tmp_path):
    area = {"id": "e1", "kind": "text entry area", "label": "", "value": "x", "can": ["set"], "role": "AXTextArea"}
    act = Actuator([{"elements": [area]}])
    brain = brain_says({"ops": [{"op": "click", "id": "e1"}], "finish_if_verified": False},
                       {"ops": [{"op": "fail", "summary": "x"}], "finish_if_verified": False})
    [op] = _traced(monkeypatch, tmp_path, act, brain)
    assert (op["op"], op["outcome"]) == ("click", "refused")
    assert op["error"] == "a click is only for JARVIS's own display: press the control instead"
    assert not [c for c in act.sent if c["cmd"] in ("pid_click", "ax_act", "click")]


def test_the_trace_names_no_value_for_a_control_without_one():
    assert h._target_facts(None) == {}
    assert h._target_facts({"id": "e3", "kind": "x" * 90, "can": []}) == {
        "target": "e3", "target_kind": "x" * 40, "target_can": ""}
    assert h._target_facts({"id": "e4", "label": "L" * 90, "value": "secret"})["target_label"] == "L" * 60


# ------------------------------------------------------------------ an operation that opens a menu (L7)
# Live 2026-11-27 (d3, from the operator's video 01:38-02:32): the row's
# context menu stayed open over Notes and every operation after it landed in
# it -- one item from Delete.
MENU = {"role": "AXMenu", "title": "", "items": ["Open Note in New Window", "Pin Note", "Delete"]}


class MenuOpener(Actuator):
    """Notes, whose row opens its context menu when acted on; *closes*:
    whether ax_menu_close closes it."""

    def __init__(self, views, *, closes=True):
        super().__init__(views)
        self.open, self.closes = False, closes

    async def request(self, cmd, *, timeout=None):
        if cmd["cmd"] == "ax_act" and cmd.get("id") == "e2":
            self.sent.append(dict(cmd))
            self.open = True
            return {"ok": True}
        if cmd["cmd"] == "ax_menu_close":
            self.sent.append(dict(cmd))
            if self.closes:
                self.open = False
                return {"ok": True, "closed": True}
            return {"ok": False, "closed": False, "reason": "still_open",
                    "error": "the menu was still open after it was told to close"}
        out = await super().request(cmd, timeout=timeout)
        if cmd["cmd"] == "ax_view" and self.open:
            out = {**out, "menu": MENU}
        return out


ROW = {"id": "e2", "kind": "row", "label": "Sam", "can": ["press"], "role": "AXRow"}


def test_an_operation_that_opens_a_menu_closes_it_fails_and_stops_the_turn(monkeypatch, tmp_path):
    act = MenuOpener([doc(extra=[ROW])])
    brain = brain_says({"ops": [{"op": "press", "id": "e2"}, {"op": "keys", "keys": "return"}],
                        "finish_if_verified": True, "summary": "Opened it."},
                       {"ops": [{"op": "fail", "summary": "x"}], "finish_if_verified": False})
    [op] = _traced(monkeypatch, tmp_path, act, brain)
    closes = [c for c in act.sent if c["cmd"] == "ax_menu_close"]
    assert closes == [{"cmd": "ax_menu_close", "app": "Notes", "pid": Actuator.PID}] and act.open is False
    assert not [c for c in act.sent if c["cmd"] == "key"]                    # nothing went into the menu
    assert (op["op"], op["verified"], op["outcome"]) == ("press", "False", "opened_menu")
    assert op["error"] == "it opened a menu (Open Note in New Window, Pin Note, Delete) instead; I closed it again"
    shown = brain.shown[1]
    assert "it opened a menu (Open Note in New Window, Pin Note, Delete) instead; I closed it again" in shown
    assert "A menu is open" not in shown                                     # it is closed: the window is shown


def test_a_menu_that_will_not_close_is_said_and_shown_to_the_brain(monkeypatch, tmp_path):
    act = MenuOpener([doc(extra=[ROW])], closes=False)
    brain = brain_says({"ops": [{"op": "press", "id": "e2"}], "finish_if_verified": True, "summary": "x"},
                       {"ops": [{"op": "fail", "summary": "x"}], "finish_if_verified": False})
    [op] = _traced(monkeypatch, tmp_path, act, brain)
    assert op["outcome"] == "opened_menu" and "did not close (the menu was still open" in op["error"]
    assert "A menu is open in the app (Open Note in New Window, Pin Note, Delete): keys go to it" in brain.shown[1]


def test_a_menu_open_before_the_operation_is_not_its_to_close():
    async def go():
        act = MenuOpener([doc()])
        act.open = True
        before = await act.request({"cmd": "ax_view", "app": "notes"})
        assert await h._menu_it_opened(act, "notes", before, before, h._Run(ghost_mode.USER)) is None
        quiet = await act.request({"cmd": "ax_view", "app": "notes"})
        act.open = False
        assert await h._menu_it_opened(act, "notes", quiet, await act.request({"cmd": "ax_view", "app": "notes"}),
                                       h._Run(ghost_mode.USER)) is None
        assert not [c for c in act.sent if c["cmd"] == "ax_menu_close"]
    import asyncio
    asyncio.run(go())


def test_the_brain_is_told_of_a_menu_open_over_the_window():
    shown = h.describe_view({**doc(), "window": "Notes", "menu": {"items": []}})
    assert shown.splitlines()[1] == "A menu is open in the app (its items unnamed): keys go to it, not to the window"
    assert "A menu is open" not in h.describe_view({**doc(), "window": "Notes"})
