"""The vision loop keeps each step it closes in the hands' own sense ledger.

Item 2 of the senses directive (2026-11-28): HandsSense reads
``core.hands_ledger``, which only ``app_hands`` wrote -- an app driven by
sight (``backend/vision/loop_step.py``) left no record, so a click that never
lands there was never sensed. Each step is now kept as the operation the
policy says it is (``vision_loop.hands_kinds``), its outcome, the pressed
control's role, the window's app and display, how long the window took to
settle, and where the code is -- never a word typed, said or read.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict

import pytest

from backend.core import hands_ledger as hl
from backend.core import policy_file
from backend.ghost_hands import running_apps
from backend.vision import loop_state as ls
from backend.vision import loop_step
from tests.vision.test_loop_step import Loop, changes, desk, no_black_box_of_the_real_desktop, runner  # noqa: F401

CANARY = "zebrafinch"
KINDS = {"ax_press": "press", "left_click": "click", "type": "type", "key": "keys", "scroll": "scroll"}
DISPATCH = "backend/vision/loop_step.py in _dispatch"


class Kept(list):
    holder: Dict[str, Any]


@pytest.fixture
def kept(monkeypatch):
    """Every step handed to the ledger, as handed (not yet shaped)."""
    real = policy_file.section
    holder: Dict[str, Any] = {"hands_kinds": dict(KINDS)}
    monkeypatch.setattr(policy_file, "section",
                        lambda name: {**(real(name) or {}), **holder} if name == "vision_loop" else real(name))
    given = Kept()
    given.holder = holder
    monkeypatch.setattr(loop_step, "_on_ghost", lambda window: False)
    loop_step._SAID.clear()
    monkeypatch.setattr(hl, "keep_soon", lambda **step: given.append(step))
    return given


def drive(loop: Loop, **step: Any):
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        return await steps.act(turn=1, **step)
    return asyncio.run(go())


# ------------------------------------------------------------------ what counts as which operation
def test_the_policy_names_each_step_and_a_modality_comes_first():
    kinds = {"ax_press": "press", "left_click": "click", "key": "keys"}
    assert loop_step.hands_kind("left_click", ls.AX_PRESS, kinds) == "press"
    assert loop_step.hands_kind("left_click", ls.POINTER, kinds) == "click"
    assert loop_step.hands_kind("key", ls.KEYBOARD, kinds) == "keys"
    assert loop_step.hands_kind("screenshot", ls.POINTER, kinds) is None      # a look is not an operation


def test_the_shipped_policy_names_only_operations_of_the_hands():
    kinds = loop_step.hands_kinds()
    assert kinds and set(kinds.values()) <= set(hl.actions())
    assert kinds["ax_press"] == "press" and kinds["left_click"] == "click" and kinds["type"] == "type"
    assert "screenshot" not in kinds and "wait" not in kinds and "mouse_move" not in kinds


@pytest.mark.parametrize("section,expected", [
    ({"hands_kinds": {"left_click": "click", "type": "dance"}}, {"left_click": "click"}),   # not an operation
    ({"hands_kinds": {"left_click": 3}}, {}),
    ({"hands_kinds": ["left_click"]}, {}),
    ({"hands_kinds": None}, {}),
    ({}, {}),
])
def test_a_policy_that_does_not_hold_keeps_nothing_it_cannot_name(monkeypatch, section, expected):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: section if name == "vision_loop" else real(name))
    loop_step._SAID.clear()
    assert loop_step.hands_kinds() == expected


# ------------------------------------------------------------------ each step closed is kept
def test_a_control_pressed_is_kept_as_a_press_with_its_role(desk, kept):
    views, _ = desk
    views["current"] = {"ok": True, "view": 7,
                        "elements": [{"id": "e3", "label": "Compose", "role": "AXButton", "can": ["press"]}]}
    drive(Loop({"left_click": changes}), action="left_click", params={"coordinate": [5, 5]}, target="Compose")
    (step,) = kept
    assert step["action"] == "press" and step["outcome"] == "done" and step["role"] == "AXButton"
    assert step["pid"] == 812 and step["ghost"] is False and step["judged_in"] == DISPATCH


def test_a_click_that_changed_the_screen_is_kept_verified(desk, kept):
    drive(Loop({"left_click": changes}), action="left_click", params={"coordinate": [5, 5]}, target="here")
    (step,) = kept
    assert step["action"] == "click" and step["outcome"] == "done" and step["verified"] is True
    assert step["role"] is None


def test_a_click_that_changed_nothing_is_kept_unverified(desk, kept):
    drive(Loop(), action="left_click", params={"coordinate": [5, 5]}, target="here")
    (step,) = kept
    assert step["outcome"] == "done" and step["verified"] is False
    assert hl.entry_of(**{**step, "pid": None})["outcome"] == hl.UNVERIFIED


def test_a_failed_step_is_kept_failed(desk, kept):
    drive(Loop({"left_click": lambda loop, p: (False, "nothing there")}), action="left_click",
          params={"coordinate": [5, 5]}, target="here")
    assert [s["outcome"] for s in kept] == ["failed"]


def test_a_step_the_ledger_refused_is_kept_refused(desk, kept):
    loop = Loop({"key": changes})
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        await steps.act(turn=1, action="key", params={"text": "return"}, target="Send")
        await steps.begin_turn()
        return await steps.act(turn=2, action="key", params={"text": "return"}, target="Send")
    second = asyncio.run(go())
    assert second.refused and [s["outcome"] for s in kept] == ["done", "refused"]
    assert all(s["action"] == "keys" for s in kept)


def test_a_step_that_crashed_is_kept_failed_and_a_cancellation_is_not(desk, kept):
    def boom(loop, params):
        raise RuntimeError("actuator gone")
    with pytest.raises(RuntimeError):
        drive(Loop({"left_click": boom}), action="left_click", params={"coordinate": [1, 1]}, target="x")
    assert [s["outcome"] for s in kept] == ["failed"]
    kept.clear()

    def cancelled(loop, params):
        raise asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        drive(Loop({"left_click": cancelled}), action="left_click", params={"coordinate": [1, 1]}, target="x")
    assert kept == []


def test_a_look_is_not_an_operation(desk, kept):
    drive(Loop(), action="screenshot", params={}, target="")
    assert kept == []


def test_with_no_kinds_declared_nothing_is_kept_and_the_step_still_runs(desk, kept):
    kept.holder["hands_kinds"] = None
    acted = drive(Loop({"left_click": changes}), action="left_click", params={"coordinate": [5, 5]}, target="x")
    assert acted.ok and kept == []


def test_a_ledger_that_raises_never_fails_the_step(desk, kept, monkeypatch):
    def broken(**step):
        raise OSError("disk full")
    monkeypatch.setattr(hl, "keep_soon", broken)
    acted = drive(Loop({"left_click": changes}), action="left_click", params={"coordinate": [5, 5]}, target="x")
    assert acted.ok


def test_the_window_settle_time_is_kept_only_when_the_window_moved(desk, kept, monkeypatch):
    from backend.vision import window_settle

    async def settled(self, settler):
        return self.now, window_settle.Settled("settled", moved=True, waited_s=0.25)
    monkeypatch.setattr(loop_step.StepRunner, "_settled", settled)
    monkeypatch.setattr(loop_step.StepRunner, "_source", lambda self: object())

    async def target(self):
        return None
    monkeypatch.setattr(loop_step.StepRunner, "_target", target)
    drive(Loop({"left_click": changes}), action="left_click", params={"coordinate": [5, 5]}, target="Send")
    assert kept[0]["settle_ms"] == pytest.approx(250.0)
    kept.clear()

    async def still(self, settler):
        return self.now, window_settle.Settled("quiet", moved=False, waited_s=0.25)
    monkeypatch.setattr(loop_step.StepRunner, "_settled", still)
    drive(Loop({"left_click": changes}), action="left_click", params={"coordinate": [5, 5]}, target="Save")
    assert kept[0]["settle_ms"] is None


# ------------------------------------------------------------------ whose display
@pytest.mark.parametrize("displays,expected", [
    ([{"name": "JARVIS", "frame": [0, 0, 400, 400]}], True),
    ([{"name": "Built-in Retina Display", "frame": [0, 0, 400, 400]}], False),
    ([], False),
])
def test_a_window_on_jarviss_display_is_kept_as_the_ghosts(monkeypatch, displays, expected):
    from backend.core import desktop_watch, own_hardware
    monkeypatch.setattr(own_hardware, "ghost_display_spellings", lambda: ["JARVIS"])
    state = desktop_watch.DesktopState(displays=tuple(displays))

    class Watch:
        pass
    w = Watch()
    w.state = state
    monkeypatch.setattr(desktop_watch, "get_desktop_watch", lambda: w)
    assert loop_step._on_ghost({"frame": [10, 10, 100, 100]}) is expected
    assert loop_step._on_ghost({"frame": None}) is False and loop_step._on_ghost(None) is False
    w.state = None                                                # not watched yet
    assert loop_step._on_ghost({"frame": [10, 10, 100, 100]}) is False


def test_an_unreadable_desktop_is_the_users_display(monkeypatch):
    from backend.core import desktop_watch

    def gone():
        raise RuntimeError("no watch")
    monkeypatch.setattr(desktop_watch, "get_desktop_watch", gone)
    assert loop_step._on_ghost({"frame": [0, 0, 10, 10]}) is False


# ------------------------------------------------------------------ never a word
def test_what_is_typed_never_reaches_the_ledger(desk, monkeypatch, tmp_path):
    """The real ledger, end to end: a typed canary leaves only structure."""
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name: {**(real(name) or {}), "hands_kinds": dict(KINDS)} if name == "vision_loop"
                        else real(name))
    monkeypatch.setattr(running_apps, "bundle_of", lambda pid: "com.apple.mail")
    monkeypatch.setattr(loop_step, "_on_ghost", lambda window: True)
    monkeypatch.setattr(hl, "keep_soon", lambda **step: hl.keep_now(**step))
    hl.reset_for_tests()
    try:
        drive(Loop({"type": changes}), action="type", params={"text": CANARY}, target=CANARY)
        (record,) = hl.records()
        assert hl.structural(record) and CANARY not in repr(record)
        assert record["action_kind"] == "type" and record["display_scope"] == hl.GHOST
        assert record["app_bundle_id"] == "com.apple.mail" and record["judged_in"] == DISPATCH
    finally:
        hl.reset_for_tests()
