"""An app's words go to the model that plans in it only when they may leave this Mac (rule W2(a))."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace as NS

import pytest

from backend.core import app_hands as h
from backend.core import desktop_open, hands_words, outbound_message, recipient_resolution
from backend.core.egress_verdict import CLEAN, sensitive, unknown
from backend.vision import window_facts
from tests.core.test_app_hands import Actuator, Gate, brain_says

HOME = unknown("page_address_unread")


@pytest.fixture
def judged(monkeypatch):
    """What the sending rule says of the app; no message is being sent."""
    said = {501: HOME}
    monkeypatch.setattr(window_facts, "words_verdicts", lambda pids: {pid: said[pid] for pid in pids})
    monkeypatch.setattr(recipient_resolution, "addresses_contacts", lambda app: app == "Messages")
    return said


@pytest.fixture(autouse=True)
def _opened(monkeypatch):
    async def open_app(name):
        return desktop_open.OpenOutcome(True, "app", name, name.title(), "open -a")
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    monkeypatch.setenv("JARVIS_APP_HANDS_SETTLE_S", "0")


def button(label, id="e1", **more):
    return {"id": id, "kind": "button", "label": label, "can": ["press"], **more}


def page(*controls, **more):
    return {"window": "My Bank - Accounts", "elements": list(controls), **more}


def work(views, *, press="", gate=None, brain=None, replay=None):
    actuator, brain = Actuator(views), brain or brain_says({"op": "done", "summary": "ok"})
    out = asyncio.run(h.operate("chrome", "play the video", actuator=actuator, gate=gate or Gate(), brain=brain,
                                press=press, replay=replay))
    return out, actuator, brain


# ------------------------------------------------------------------ the verdict
@pytest.mark.parametrize("said", [CLEAN, HOME, sensitive("protected_app"), unknown("app_unverified")])
def test_the_sending_rule_decides_app_by_app(judged, said):
    judged[7] = said
    assert asyncio.run(hands_words.verdict("Notes", 7)) == said


@pytest.mark.parametrize("pid", [None, "501"])
def test_a_window_of_no_known_process_stays_home(judged, pid):
    assert asyncio.run(hands_words.verdict("Notes", pid)) == unknown("app_unnamed")


def test_what_cannot_be_judged_stays_home_and_the_log_names_no_window(monkeypatch, caplog):
    def broken(_pids):
        raise RuntimeError("My Bank")
    monkeypatch.setattr(window_facts, "words_verdicts", broken)
    assert asyncio.run(hands_words.verdict("Notes", 501)) == unknown("app_unread")
    assert "RuntimeError" in caplog.text and "Bank" not in caplog.text


@pytest.mark.parametrize("app, sending_in, verdict", [
    ("Messages", ["Messages"], CLEAN), ("Messages", [""], CLEAN), ("Messages", ["Notes", "Messages"], CLEAN),
    ("Messages", [], sensitive("protected_app")), ("Messages", ["Notes"], sensitive("protected_app")),
    ("Mail", ["Mail"], sensitive("protected_app"))])
def test_a_contacts_app_is_read_only_while_an_approved_message_is_being_sent_there(judged, app, sending_in, verdict):
    judged[501] = sensitive("protected_app")
    with outbound_message.allowing([outbound_message.Outbound("on my way", "Sam", where) for where in sending_in]):
        assert asyncio.run(hands_words.verdict(app, 501)) == verdict


# ------------------------------------------------------------------ the control named whole
@pytest.mark.parametrize("name, controls, found", [
    ("Play", [button("Play")], "e1"), (" play ", [button("Play")], "e1"), ("Play  all", [button("play All")], "e1"),
    ("Play", [button("Play all")], None), ("Play all", [button("Play")], None), ("", [button("")], None),
    ("Play", [button("Play"), button("Play", "e2")], None), ("Play", [button("Play", enabled=False)], None),
    ("Play", [button("Play", can=["set"])], None), ("Play", [button("Play", can=None)], None), ("Play", None, None),
    ("none", [button(None)], None), ("playall", [button("Play all")], None)])
def test_only_one_control_named_whole_is_meant(name, controls, found):
    control = hands_words.named({"elements": controls}, name)
    assert (control or {}).get("id") == found


# ------------------------------------------------------------------ the hands
def test_no_model_is_told_what_such_a_window_shows_and_nothing_is_done(judged):
    out, actuator, brain = work([page(button("Pay bill"))])
    assert out.ended == h.REFUSED and brain.shown == [] and actuator.acts() == []
    assert "page_address_unread" in out.summary and "exact name" in out.summary
    assert "Bank" not in str(out.as_result()) and "Pay bill" not in str(out.as_result())


def test_a_known_apps_window_is_shown_to_the_model_judged_once(judged, monkeypatch):
    asked = []
    monkeypatch.setattr(window_facts, "words_verdicts", lambda pids: asked.append(pids) or {501: CLEAN})
    brain = brain_says({"op": "press", "id": "e1"}, {"op": "done", "summary": "ok"})
    out, _, brain = work([page(button("Play")), page(button("Pause"))], brain=brain)
    assert out.ok and len(brain.shown) == 2 and "My Bank - Accounts" in brain.shown[0] and asked.count(frozenset({501})) == 1
    assert out.steps and "press" in out.steps[0]


def test_the_control_named_is_pressed_here_with_no_model(judged):
    out, actuator, brain = work([page(button("Play")), page(button("Pause"))], press="play")
    assert out.ended == h.DONE and out.summary == 'Pressed "play" in Chrome.' and brain.shown == []
    assert [(c["cmd"], c.get("op"), c.get("id")) for c in actuator.acts()] == [("ax_act", "press", "e1")]
    assert "Bank" not in str(out.as_result()) and "Pause" not in str(out.as_result())


@pytest.mark.parametrize("controls", [[button("Play all")], [button("Play"), button("Play", "e2")]])
def test_a_name_that_is_not_one_control_presses_nothing_and_tells_none_of_the_others(judged, controls):
    out, actuator, brain = work([page(*controls)], press="Play")
    assert out.ended == h.REFUSED and actuator.acts() == [] and brain.shown == []
    assert "no single control" in out.summary and "Play all" not in str(out.as_result())


def test_a_press_that_shows_nothing_is_not_called_done(judged):
    out, actuator, _ = work([page(button("Play"))], press="Play")
    assert len(actuator.acts()) == 1 and out.ended == h.FAILED and "nothing that could be seen" in out.summary


def test_a_press_that_the_app_refuses_is_not_called_done(judged, monkeypatch):
    async def refuses(*_a, **_k):
        return {"ok": False, "error": "gone"}
    monkeypatch.setattr(h, "_act", refuses)
    out, _, _ = work([page(button("Play"))], press="Play")
    assert out.ended == h.FAILED


def test_a_press_the_ledger_does_not_admit_is_not_called_done(judged, monkeypatch):
    monkeypatch.setattr(h, "_ledger_admits", lambda *_: (None, "already done for good"))
    out, actuator, _ = work([page(button("Play"))], press="Play")
    assert out.ended == h.FAILED and actuator.acts() == []


def test_the_kill_switch_stops_that_press_too(judged):
    out, actuator, _ = work([page(button("Play"))], press="Play", gate=Gate(killed=True))
    assert not out.ok and actuator.acts() == [] and "I didn't" in out.summary


def test_steps_done_from_memory_are_handed_on_without_their_words(judged):
    before, after = page(button("Play")), page(button("Pause"))
    press = {"op": "press", "control": {"kind": "button", "label": "Play", "context": ""}}
    for ops, ending in (([press], h.REFUSED), ([press, {"op": "done", "summary": "Playing."}], h.DONE)):
        turn = {h.STRUCTURE_FIELD: h.structure_of(before), "ops": ops}
        out, actuator, brain = work([before, after], replay={"turns": [turn]})
        assert len(actuator.acts()) == 1 and brain.shown == [] and out.ended == ending
        assert out.steps == ["(1 step(s) in Chrome: what it showed stays on this Mac)"]


def test_the_turns_message_holds_every_part_in_its_order_and_no_empty_one(monkeypatch):
    run = h._Run(NS(note=lambda app: f"where {app} is"), app="Notes")
    monkeypatch.setattr(h, "_signals", lambda _run: "Signals: one")
    monkeypatch.setattr(h, "history_steps", lambda: 2)
    parts = h._asked("Notes", "write", run, ["a", "b", "c"], ["n1", "n2"], page()).split("\n\n")
    assert parts[:6] == ["App: Notes", "Goal: write", "where Notes is", "Done so far:\n- b\n- c", "n1\nn2", "Signals: one"]
    assert parts[6].startswith(h.WINDOW_HEADING + "\nWindow:") and len(parts) == 7
    monkeypatch.setattr(h, "_signals", lambda _run: "")
    bare = h._asked("Notes", "write", h._Run(NS(note=lambda app: "")), [], [], page()).split("\n\n")
    assert len(bare) == 3 and bare[2].startswith(h.WINDOW_HEADING)


@pytest.mark.parametrize("words, said", [
    (None, 'already done: In Chrome: press the button "Play": done.'),
    (CLEAN, 'already done: In Chrome: press the button "Play": done.'), (HOME, "after 1 step(s) in Chrome.")])
def test_a_stop_says_what_was_done_in_words_that_may_be_handed_on(words, said):
    run = h._Run(None, app="Chrome", words=words)
    assert h._stopped(run, ['In Chrome: press the button "Play": done', "(skipped)"]).endswith(said)
    assert h._stopped(run, ["(skipped)"]) == "Stopped as you asked, before anything was done."
    seen = h._stopped(h._Run(None), ["a: done (the window changed)", "b: failed", "c: done"])
    assert seen == "Stopped as you asked -- already done: a: done (the window changed); c: done."
    nothing: list = []
    h._keep_words(h._Run(None, words=HOME), nothing)
    assert nothing == []


def test_the_planner_can_name_the_control(monkeypatch):
    from backend.core import runtime_task_orchestrator as rto
    asked = []

    async def operate(app, goal, *, press=""):
        asked.append((app, goal, press))
        return NS(as_result=lambda: {"success": True})
    monkeypatch.setattr(h, "operate", operate)
    owner = object.__new__(rto.RuntimeTaskOrchestrator)
    for args in ({"press": " Play "}, {}):
        step = {"args": {"app_name": "Chrome", "goal": "play it", **args}}
        asyncio.run(rto.RuntimeTaskOrchestrator._dispatch_to_operate_app(owner, "", step))
    assert asked == [("Chrome", "play it", "Play"), ("Chrome", "play it", "")]
