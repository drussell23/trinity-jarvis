"""One step of the vision loop (backend/vision/loop_step.py): Accessibility
first, nothing side-effecting twice, settled on evidence, judged, and
recorded for forensics.

The loop is a stand-in whose "screen" is a state the scenario changes; the
pictures are drawn from that state; cursor_free's view and press are
stand-ins. Nothing reaches the desktop or a provider.
"""
from __future__ import annotations

import asyncio
import base64
import io
import time

import pytest

from backend.core import cursor_free
from backend.vision import causal_ledger as cl
from backend.vision import loop_state as ls
from backend.vision import loop_step

SETTINGS = {"stall_repeats": 3, "cycle_repeats": 2, "frame_grid": [33, 32], "same_frame_max_fraction": 0.005,
            "menu_bar_fallback_pt": 0, "busy_settle_max_s": 0.4, "busy_poll_first_s": 0.01,
            "settle_max_s": 0.3}
EFFECTS = {"read_only_actions": ["screenshot", "wait", "scroll"], "side_effect_keys": ["return"],
           "side_effect_words": ["send", "delete"], "max_failed_attempts": 5, "max_failures": 50}
WINDOW = [{"pid": 812, "window_id": 1, "layer": 0, "alpha": 1.0, "frame": [0, 0, 320, 200]}]


def picture(state: int) -> str:
    from PIL import Image, ImageDraw
    image = Image.new("RGB", (320, 200), (240, 240, 240))
    draw = ImageDraw.Draw(image)
    for i in range(state):                                     # each state draws one more block
        draw.rectangle((10 + 30 * i, 20 + 15 * (i % 4), 35 + 30 * i, 60 + 15 * (i % 4)), fill=(20, 40, 200))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(buffer.getvalue()).decode()


class Loop:
    """The loop's capture, scale and actuators, over a screen state."""

    cu_display = (320, 200)
    _cu_scale = (1.0, 1.0)

    def __init__(self, effects=None):
        self.state = 0
        self.effects = effects or {}               # action -> callable(loop, params) changing the state
        self.done = []
        self._seen = None
        self.captures = 0

    async def _capture_cu_screenshot(self):
        self.captures += 1
        self._seen = WINDOW
        return picture(self.state)

    async def _execute_cu_action(self, action, params):
        self.done.append((action, dict(params)))
        effect = self.effects.get(action)
        if effect is not None:
            return effect(self, params)
        return True, None


@pytest.fixture(autouse=True)
def no_black_box_of_the_real_desktop(monkeypatch):
    """The black box reads the real front app; a test of it says so itself."""
    from backend.vision import black_box
    monkeypatch.setattr(black_box, "enabled", lambda: False)


@pytest.fixture
def desk(monkeypatch):
    views = {"current": {"ok": True, "view": 1, "window": "Mail", "elements": []}}
    pressed = []

    async def view(*, pid=None, app="", actuator=None):
        return dict(views["current"])

    async def press(seen_view, element_id, *, actuator=None):
        pressed.append((seen_view.get("view"), element_id))
        return views.get("press_answer", {"ok": True, "how": "press"})
    monkeypatch.setattr(cursor_free, "view", view)
    monkeypatch.setattr(cursor_free, "press", press)
    return views, pressed


def runner(loop):
    return loop_step.StepRunner(loop, settings=SETTINGS, effects=EFFECTS)


def changes(loop, params):
    loop.state += 1
    return True, None


# ------------------------------------------------------------------ Accessibility first
@pytest.mark.parametrize("target,labels,expected", [
    ("Send", ["Send", "Save"], "e1"),
    ("the Send button", ["Send", "Save"], "e1"),
    ("Send", ["Send", "Send"], None),                          # two of them: ambiguous
    ("Send", ["Sender"], None),                                # a different word
    ("the Send later button", ["Send", "Send later"], "e2"),   # the one covering most of the name
    ("Send and Save", ["Send", "Save"], None),                 # two equally good: ambiguous
    ("", ["Send"], None),
])
def test_the_one_control_a_target_names(target, labels, expected):
    view = {"elements": [{"id": f"e{i + 1}", "label": label, "can": ["press"]} for i, label in enumerate(labels)]}
    found = loop_step.control_named(view, target)
    assert (found or {}).get("id") == expected


def test_a_disabled_or_unpressable_control_is_never_pressed():
    view = {"elements": [{"id": "e1", "label": "Send", "can": ["press"], "enabled": False},
                         {"id": "e2", "label": "Send", "can": ["set"]}]}
    assert loop_step.control_named(view, "Send") is None


def test_a_named_control_is_pressed_through_accessibility_and_no_pointer_is_used(desk):
    views, pressed = desk
    views["current"] = {"ok": True, "view": 7, "elements": [{"id": "e3", "label": "Compose", "can": ["press"]}]}
    loop = Loop()
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        return await steps.act(turn=1, action="left_click", params={"coordinate": [5, 5]}, target="Compose")
    acted = asyncio.run(go())
    assert pressed == [(7, "e3")] and loop.done == []
    assert acted.modality == ls.AX_PRESS and acted.step.target_ax_id == "7:e3"


def test_a_press_from_a_view_gone_stale_is_the_click_at_the_point_instead(desk):
    views, pressed = desk
    views["current"] = {"ok": True, "view": 7, "elements": [{"id": "e3", "label": "Compose", "can": ["press"]}]}
    views["press_answer"] = {"ok": False, "error": "that view is out of date: look again"}
    loop = Loop({"left_click": changes})
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        return await steps.act(turn=1, action="left_click", params={"coordinate": [5, 5]}, target="Compose")
    acted = asyncio.run(go())
    assert pressed and loop.done == [("left_click", {"coordinate": [5, 5]})]
    assert acted.ok and acted.modality == ls.POINTER and acted.step.target_ax_id == ""


def test_a_press_that_got_nowhere_is_not_tried_again_on_that_target(desk):
    views, pressed = desk
    views["current"] = {"ok": True, "view": 7, "elements": [{"id": "e3", "label": "Compose", "can": ["press"]}]}
    loop = Loop()
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        first = await steps.act(turn=1, action="left_click", params={"coordinate": [5, 5]}, target="Compose")
        await steps.begin_turn()
        second = await steps.act(turn=2, action="left_click", params={"coordinate": [5, 5]}, target="Compose")
        return first, second
    first, second = asyncio.run(go())
    assert first.modality == ls.AX_PRESS and first.changed is False
    assert second.modality == ls.POINTER and len(pressed) == 1 and len(loop.done) == 1


def test_keys_and_typing_are_the_keyboard_and_anything_unnamed_is_the_pointer(desk):
    steps = runner(Loop())
    assert steps.modality("key", {"text": "Return"}, "")[0] == ls.KEYBOARD
    assert steps.modality("type", {"text": "hi"}, "To")[0] == ls.KEYBOARD
    assert steps.modality("left_click", {}, "Compose")[0] == ls.POINTER        # no look taken yet


# ------------------------------------------------------------------ nothing side-effecting twice
def test_a_send_that_took_effect_is_not_dispatched_again_and_the_next_prompt_says_why(desk):
    loop = Loop({"left_click": changes})
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        first = await steps.act(turn=1, action="left_click", params={"coordinate": [9, 9]}, target="Send")
        await steps.begin_turn()
        again = await steps.act(turn=2, action="left_click", params={"coordinate": [9, 9]}, target="Send")
        return first, again
    first, again = asyncio.run(go())
    assert first.ok and first.changed is True
    assert again.refused and again.verification == "skipped" and "not done twice: s1" in again.said
    assert len(loop.done) == 1
    history = steps.history()
    assert "DONE FOR GOOD" in history and "s2 (turn 2) left_click 'Send'" in history and "nothing was done" in history


# ------------------------------------------------------------------ settled on evidence
# The window settles on the capture stream's own changes (window_settle): the
# stream is a ring whose frames say which regions changed, its commits told
# through ring_commits. The screen is 320 x 200 points captured as 640 x 400
# pixels; the target window (WINDOW) is all of it.
SETTLE = {"first_change_initial_s": 0.15, "quiet_initial_s": 0.05, "learned_min_samples": 50,
          "flicker_max_window_fraction": 0.001, "flicker_overlap": 0.5, "flicker_repeats": 2,
          "flicker_max_per_window": 8}
RING = b"/jarvis_frame_bridge.test_loop_step"
WHOLE = (0.0, 0.0, 640.0, 400.0)


class Stream:
    """A capture stream's ring, as far as a settle reads it."""

    def __init__(self):
        from backend.vision import ring_commits
        self.frames = []
        ring_commits.opened(RING)

    def counter(self):
        return len(self.frames)

    def changes_since(self, after):
        from backend.vision.shm_frame_reader import FrameChanges
        return FrameChanges(len(self.frames), False, tuple(self.frames[after:]))

    def commit(self, rect=WHOLE):
        from backend.vision import ring_commits
        from backend.vision.shm_frame_reader import FrameChange
        self.frames.append(FrameChange(len(self.frames) + 1, True, True, False, (rect,), (640, 400), (640, 400), 2.0))
        ring_commits.woke(RING)


class SeenLoop(Loop):
    """The loop, with the stream its windows are seen settling through."""

    def __init__(self, effects=None):
        super().__init__(effects)
        from backend.vision import window_settle
        self.stream = Stream()
        self.source = window_settle.Source(ring=RING, display_id=1, origin=(0.0, 0.0),
                                           size_points=lambda: (320.0, 200.0), reader=self.stream)

    def settle_source(self):
        return self.source


@pytest.fixture
def seen(tmp_path, monkeypatch):
    from backend.ghost_hands import running_apps
    from backend.vision import ring_commits, window_settle
    monkeypatch.setenv("JARVIS_WINDOW_SETTLE_STATE_DIR", str(tmp_path))
    monkeypatch.setattr(running_apps, "bundle_of", lambda pid: "com.test.mail")
    ring_commits.reset_for_tests()
    window_settle.reset_for_tests()
    yield
    ring_commits.reset_for_tests()
    window_settle.reset_for_tests()


def settled_runner(loop):
    return loop_step.StepRunner(loop, settings=SETTINGS, effects=EFFECTS, settle=SETTLE)


def test_the_window_is_looked_at_once_when_it_has_settled_and_the_ledger_records_that_look(desk, seen):
    """The click changes the window while it is made; the stream says so;
    the window holds still: ONE look, and the step's record is that look."""
    def clicked(loop, params):
        loop.state = 1
        loop.stream.commit()
        return True, None
    loop = SeenLoop({"left_click": clicked})
    steps = settled_runner(loop)

    async def go():
        await steps.begin_turn()
        started = time.monotonic()
        acted = await steps.act(turn=1, action="left_click", params={"coordinate": [1, 1]}, target="a thing")
        return acted, time.monotonic() - started
    acted, took = asyncio.run(go())
    assert acted.settle == "settled" and acted.changed is True and loop.captures == 2
    assert took < SETTINGS["settle_max_s"]
    assert acted.step.post == acted.after.sig == steps.now.sig            # the ledger's signature: the look


def test_a_window_still_animating_is_looked_at_when_it_holds_still_not_mid_animation(desk, seen):
    def clicked(loop, params):
        aloop = asyncio.get_running_loop()
        for i in range(3):
            def frame():
                loop.state += 1
                loop.stream.commit()
            aloop.call_later(0.02 * (i + 1), frame)
        return True, None
    loop = SeenLoop({"left_click": clicked})
    steps = settled_runner(loop)

    async def go():
        await steps.begin_turn()
        return await steps.act(turn=1, action="left_click", params={"coordinate": [1, 1]}, target="Open")
    acted = asyncio.run(go())
    assert acted.settle == "settled" and loop.state == 3 and loop.captures == 2
    assert acted.changed is True and acted.after.png == picture(3)


def test_a_window_that_never_changes_is_called_unchanged_in_what_it_needs_not_the_ceiling(desk, seen):
    loop = SeenLoop()
    steps = settled_runner(loop)

    async def go():
        await steps.begin_turn()
        started = time.monotonic()
        acted = await steps.act(turn=1, action="left_click", params={"coordinate": [1, 1]}, target="x")
        return acted, time.monotonic() - started
    acted, took = asyncio.run(go())
    assert acted.settle == "unchanged" and acted.changed is False and acted.verification == "fail"
    assert SETTLE["first_change_initial_s"] * 0.9 <= took < SETTINGS["settle_max_s"]
    assert loop.captures == 2                      # one look before, one after: never a look to find out


def test_a_window_closed_mid_settle_ends_the_wait_with_that_state(desk, seen, monkeypatch):
    import types
    from backend.vision import window_settle

    async def closed(target):
        return types.SimpleNamespace(state="closed", why="the window was closed", frame=None)
    monkeypatch.setattr(window_settle, "_presence_now", closed)
    desks = []

    class Desk:
        def __init__(self, pids):
            self.changed = asyncio.Event()
            desks.append(self)

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return None

        def take(self):
            self.changed.clear()
            return ["window_closed"]
    from backend.core import window_presence
    monkeypatch.setattr(window_presence, "DeskEvents", Desk)

    def clicked(loop, params):
        loop.stream.commit()
        asyncio.get_running_loop().call_later(0.01, desks[0].changed.set)
        return True, None
    loop = SeenLoop({"left_click": clicked})
    steps = settled_runner(loop)

    async def go():
        await steps.begin_turn()
        started = time.monotonic()
        acted = await steps.act(turn=1, action="left_click", params={"coordinate": [1, 1]}, target="Close")
        return acted, time.monotonic() - started
    acted, took = asyncio.run(go())
    assert acted.settle == "window_closed" and took < SETTINGS["settle_max_s"] / 2 and loop.captures == 2


def test_with_no_stream_to_wait_on_the_step_looks_once_at_once(desk, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="backend.vision.loop_step")
    loop = Loop()                                  # no settle_source: nothing reports the window settling
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        started = time.monotonic()
        acted = await steps.act(turn=1, action="left_click", params={"coordinate": [1, 1]}, target="x")
        return acted, time.monotonic() - started
    acted, took = asyncio.run(go())
    assert acted.settle == "unwatchable" and loop.captures == 2 and took < SETTINGS["settle_max_s"] / 2
    said = [r.getMessage() for r in caplog.records]
    assert any(m.endswith("(the window unwatchable: no capture stream or no target window to watch)") for m in said)


def test_a_side_effecting_step_that_failed_is_never_done_for_good(desk, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="backend.vision.loop_step")
    loop = Loop({"key": lambda lp, params: (False, "the key was not posted")})
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        return await steps.act(turn=1, action="key", params={"text": "return"}, target="Send")
    acted = asyncio.run(go())
    assert acted.step.effect == "side_effecting" and not acted.ok
    assert not any("DONE FOR GOOD" in r.getMessage() for r in caplog.records)


def test_the_step_never_sleeps_to_find_out_whether_the_window_settled():
    import inspect
    source = inspect.getsource(loop_step.StepRunner)
    assert "asyncio.sleep" not in source and "settle_first_s" not in source


def test_the_window_the_action_is_made_in_is_the_settles_target(desk, seen):
    loop = SeenLoop()
    steps = settled_runner(loop)

    async def go():
        await steps.begin_turn()
        steps.now.view = {"ok": True, "dialog": True}
        return await steps._target()
    target = asyncio.run(go())
    assert (target.pid, target.window_id, target.frame, target.role, target.bundle) == \
        (812, 1, (0.0, 0.0, 320.0, 200.0), "dialog", "com.test.mail")


def test_no_look_or_no_window_is_no_target(desk, seen, monkeypatch):
    from backend.ghost_hands import running_apps
    steps = settled_runner(SeenLoop())

    async def go():
        return await steps._target()
    assert asyncio.run(go()) is None
    steps.now = loop_step.Looked(None, [{"pid": "x", "layer": 0, "frame": [0, 0, 5, 5]}], None,
                                 ls.Signature(None), 0.0)
    assert asyncio.run(go()) is None

    def broken(pid):
        raise OSError("no LaunchServices")
    monkeypatch.setattr(running_apps, "bundle_of", broken)
    steps.now = loop_step.Looked(None, [{"pid": 5, "layer": 0, "frame": [0, 0, 5, 5]}], None, ls.Signature(None), 0.0)
    target = asyncio.run(go())
    assert target.bundle == "" and target.window_id is None and target.role == "window"


def test_a_step_the_actuator_refused_is_not_waited_on(desk):
    def refused(loop, params):
        return False, "the screen is locked (or that cannot be told), so nothing was clicked"
    loop = Loop({"left_click": refused})
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        started = time.monotonic()
        acted = await steps.act(turn=1, action="left_click", params={"coordinate": [1, 1]}, target="OK")
        return acted, time.monotonic() - started
    acted, took = asyncio.run(go())
    assert not acted.ok and acted.step.outcome == "failed" and loop.captures == 2
    assert took < SETTINGS["settle_max_s"] / 2


def test_a_read_only_step_is_not_settled_or_judged(desk):
    loop = Loop()
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        return await steps.act(turn=1, action="scroll", params={}, target="list")
    acted = asyncio.run(go())
    assert acted.changed is None and steps.progress.blocked == {} and loop.captures == 1


# ------------------------------------------------------------------ judged
def test_a_click_nudged_a_few_pixels_each_turn_is_seen_for_what_it_is(desk):
    """Live: the model nudged the same no-op click on 'first video' a few
    pixels each turn for all 20 turns. Now: one pivot, then a halt."""
    loop = Loop()
    steps = runner(loop)
    kinds = []

    async def go():
        for turn in range(1, 5):
            _looked, verdict = await steps.begin_turn()
            kinds.append(verdict.kind)
            if verdict.kind == ls.HALT:
                return verdict
            await steps.act(turn=turn, action="left_click", params={"coordinate": [700 + turn, 400 - turn]},
                            target="first video")
    final = asyncio.run(go())
    assert kinds == [ls.GO, ls.PIVOT, ls.HALT]
    assert final.why.startswith(ls.LOOP_STAGNATED)


def test_a_busy_page_is_waited_on_once_before_it_is_judged(desk):
    """The click started a page loading, and nothing showed while it was
    clicked. Before the loop is told it got nowhere, it waits on the busy page
    once -- and the page, finished, has moved on: the click took effect after
    all (no pivot; the ledger knows it landed)."""
    views, _ = desk
    views["current"] = {"ok": True, "view": 1, "elements": [], "busy": True}
    loop = Loop()
    looks = {"after_step": None}
    real = loop._capture_cu_screenshot

    async def capture():
        if looks["after_step"] is not None:
            looks["after_step"] += 1
            if looks["after_step"] == 2:                 # loaded while the turn waits on it
                loop.state = 2
                views["current"] = {"ok": True, "view": 2, "elements": [], "busy": False}
        return await real()
    loop._capture_cu_screenshot = capture
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        acted = await steps.act(turn=1, action="left_click", params={"coordinate": [1, 1]}, target="Search")
        looks["after_step"] = 0
        return acted, await steps.begin_turn()
    acted, (looked, verdict) = asyncio.run(go())
    assert acted.changed is False                        # nothing showed while it was clicked
    assert looked.sig.busy is False and loop.state == 2 and looks["after_step"] == 2
    assert verdict.kind == ls.GO and steps.progress.remaining("Search") == list(ls.MODALITIES)
    assert steps.book.steps[-1].changed(0.005) is True   # landed late: for the ledger, it took effect


def test_a_send_that_landed_while_the_page_loaded_is_not_sent_again(desk):
    views, _ = desk
    views["current"] = {"ok": True, "view": 1, "elements": [], "busy": True}
    loop = Loop()
    looks = {"after_step": None}
    real = loop._capture_cu_screenshot

    async def capture():
        if looks["after_step"] is not None:
            looks["after_step"] += 1
            if looks["after_step"] == 2:
                loop.state = 3
                views["current"] = {"ok": True, "view": 2, "elements": [], "busy": False}
        return await real()
    loop._capture_cu_screenshot = capture
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        await steps.act(turn=1, action="left_click", params={"coordinate": [1, 1]}, target="Send")
        looks["after_step"] = 0
        await steps.begin_turn()
        return await steps.act(turn=2, action="left_click", params={"coordinate": [1, 1]}, target="Send")
    again = asyncio.run(go())
    assert again.refused and "not done twice: s1" in again.said and len(loop.done) == 1


def test_a_page_that_is_not_busy_is_judged_at_once(desk):
    loop = Loop()
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        await steps.act(turn=1, action="left_click", params={"coordinate": [1, 1]}, target="Search")
        before = loop.captures
        _looked, verdict = await steps.begin_turn()
        return before, verdict
    before, verdict = asyncio.run(go())
    assert verdict.kind == ls.PIVOT and loop.captures == before          # the settled look, used again


# ------------------------------------------------------------------ forensics
def test_a_step_that_dies_leaves_the_desktop_before_it_in_the_black_box(desk, monkeypatch):
    from backend.vision import black_box
    noted = []
    monkeypatch.setattr(black_box, "enabled", lambda: True)

    async def capture():
        return black_box.Snapshot(availability="ok")
    monkeypatch.setattr(black_box, "capture", capture)
    monkeypatch.setattr(black_box, "note_forensics", noted.append)

    def dies(loop, params):
        raise RuntimeError("the worker died")
    loop = Loop({"left_click": dies})
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        await steps.act(turn=1, action="left_click", params={"coordinate": [1, 1]}, target="Delete")
    with pytest.raises(RuntimeError, match="the worker died"):
        asyncio.run(go())
    [payload] = noted
    assert payload["action"] == "left_click" and payload["target"] == "Delete" and "worker died" in payload["error"]
    assert steps.book.steps[-1].outcome == "failed"


def test_each_step_and_each_judgement_is_in_the_log_without_typed_words(desk, caplog):
    import logging
    caplog.set_level(logging.INFO, logger="backend.vision.loop_step")
    loop = Loop({"left_click": changes})
    steps = runner(loop)

    async def go():
        await steps.begin_turn()
        await steps.act(turn=1, action="left_click", params={"coordinate": [1, 1]}, target="Send")
        await steps.act(turn=2, action="type", params={"text": "my pin 4321"}, target="note")
        for turn in range(3, 6):
            await steps.begin_turn()
            await steps.act(turn=turn, action="double_click", params={"coordinate": [9, 9]}, target="title")
    asyncio.run(go())
    text = caplog.text
    assert "modality: pointer effect_class: side_effecting -> done, the screen changed -- DONE FOR GOOD" in text
    assert "type 'note' (11 characters) modality: keyboard" in text and "4321" not in text
    assert "NOT PROGRESSING" in text and "loop_stagnated" in text
