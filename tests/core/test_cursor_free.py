"""Pointer actions at a screen position, without the user's cursor.

The operator's rule (2026-11-18): JARVIS never moves, warps, hides or borrows
the cursor, and never posts a mouse event into the hardware event stream.
``backend.core.cursor_free`` is the one way a click, scroll or drag at a
screen position is made: the CGEvent worker posts it to the app whose window
is there (``backend.ghost_hands.pid_click``). An app in the background may
drop a posted click (measured 2026-11-21: Electron's and Safari's pages do),
so there a control that offers a press is pressed through Accessibility
first, and a posted click says it may be ignored. Nothing is posted while
the screen is locked: a posted event reaches an app behind the lock screen.

Every test fakes the window list, the post and Accessibility.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Tuple

import pytest

from backend.core import cursor_free
from backend.ghost_hands import cgevent_worker as worker
from backend.ghost_hands import pid_click

APP, OTHER = 812, 999
WINDOW = {"pid": APP, "window_id": 3021, "layer": 0, "alpha": 1.0, "frame": [100.0, 100.0, 800.0, 600.0]}
POINT = (300.0, 400.0)


class Poster:
    def __init__(self, windows=(WINDOW,), *, fail_at: int = 0) -> None:
        self._windows, self.fail_at = list(windows), fail_at
        self.posts: List[Tuple[str, Any, Dict[str, Any]]] = []
        self.slept: List[float] = []

    def windows(self):
        return self._windows

    def post(self, kind, point, **where):
        self.posts.append((kind, point, where))
        if self.fail_at and len(self.posts) == self.fail_at:
            raise OSError("the window server refused it")
        return "skylight"

    def sleep(self, seconds):
        self.slept.append(seconds)


def kinds(poster) -> List[str]:
    return [k for k, _, _ in poster.posts]


# -- the addressed post: click variants, scroll, drag ---------------------------------------------------

def test_a_double_click_is_the_pair_again_with_the_click_count_raised():
    p = Poster()
    out = pid_click.click(p, APP, POINT, count=2)
    assert out["ok"] and out["how"] == "posted" and kinds(p) == ["down", "up", "down", "up"]
    assert [w.get("count", 1) for _, _, w in p.posts] == [1, 1, 2, 2]
    assert all(w["local"] == (200.0, 300.0) and w["window_id"] == 3021 for _, _, w in p.posts)


def test_a_right_click_with_a_key_held_says_both_and_a_plain_click_says_neither():
    p = Poster()
    assert pid_click.click(p, APP, POINT, button="right", modifiers=["cmd"])["ok"]
    assert all(w["button"] == "right" and w["modifiers"] == ["cmd"] for _, _, w in p.posts)
    plain = Poster()
    pid_click.click(plain, APP, POINT)
    assert all(set(w) == {"pid", "window_id", "local"} for _, _, w in plain.posts)
    assert not pid_click.click(Poster(), APP, POINT, button="thumb")["ok"]


def test_one_half_of_a_click_posts_only_that_half():
    down, up = Poster(), Poster()
    assert pid_click.click(down, APP, POINT, phases=("down",))["ok"] and kinds(down) == ["down"]
    assert pid_click.click(up, APP, POINT, phases=("up",))["ok"] and kinds(up) == ["up"]


def test_a_scroll_is_one_wheel_event_at_the_point_and_needs_a_direction():
    p = Poster()
    out = pid_click.scroll(p, APP, POINT, dy=-3)
    assert out["ok"] and kinds(p) == ["scroll"] and p.posts[0][2]["delta"] == (0, -3)
    assert not pid_click.scroll(Poster(), APP, POINT)["ok"]
    covered = pid_click.scroll(Poster([{**WINDOW, "pid": OTHER}, WINDOW]), APP, POINT, dy=1)
    assert not covered["ok"] and "nothing was scrolled" in covered["error"]


def test_a_drag_goes_down_at_the_start_along_the_way_and_up_at_the_end(monkeypatch):
    monkeypatch.setenv("JARVIS_POINTER_DRAG_STEPS", "4")
    p = Poster()
    out = pid_click.drag(p, APP, POINT, (500.0, 400.0))
    assert out["ok"] and out["to"] == [500, 400] and kinds(p) == ["down", "drag", "drag", "drag", "drag", "up"]
    assert [round(at[0]) for _, at, _ in p.posts] == [300, 350, 400, 450, 500, 500]
    assert p.posts[-1][2]["local"] == (400.0, 300.0)                     # window-local at the end too


def test_a_drag_that_faults_midway_still_releases_the_button(monkeypatch):
    monkeypatch.setenv("JARVIS_POINTER_DRAG_STEPS", "4")
    p = Poster(fail_at=3)
    out = pid_click.drag(p, APP, POINT, (500.0, 400.0))
    assert not out["ok"] and "the drag failed" in out["error"] and kinds(p)[-1] == "up"


def test_the_owner_of_a_point_is_the_front_most_ordinary_window_there():
    overlay = {"pid": 7, "window_id": 1, "layer": 25, "alpha": 1.0, "frame": [0.0, 0.0, 5000.0, 5000.0]}
    assert pid_click.owner_at([overlay, {**WINDOW, "pid": OTHER}, WINDOW], POINT) == OTHER
    assert pid_click.owner_at([overlay, {**WINDOW, "alpha": 0.0}], POINT) is None


# -- the worker: press first in the background, never while locked --------------------------------------

@pytest.fixture
def desk(monkeypatch):
    """The worker with the window list, Accessibility and the lock scripted."""
    state: Dict[str, Any] = {"poster": Poster(), "hit": ("the button", APP), "background": True,
                             "pressable": True, "pressed": [], "locked": False}

    def pressed(element):
        if state["pressable"]:
            state["pressed"].append(element)
        return state["pressable"]

    def locked(undone):
        if state["locked"] is False:
            return None
        return {"ok": False, "error": f"the screen is locked (or that cannot be told), so nothing was {undone}"}
    monkeypatch.setattr(worker, "_QuartzPidClickIO", lambda: state["poster"])
    monkeypatch.setattr(worker, "_hit", lambda point: state["hit"])
    monkeypatch.setattr(worker, "_in_background", lambda pid: state["background"])
    monkeypatch.setattr(worker, "_pressed", pressed)
    monkeypatch.setattr(worker, "_locked_refusal", locked)
    return state


def click(**cmd):
    return worker._do_pid_click({"point": list(POINT), **cmd}, anywhere=True)


def test_a_background_apps_control_is_pressed_and_nothing_is_posted(desk):
    out = click()
    assert out == {"ok": True, "how": "press", "point": [300, 400], "pid": APP}
    assert desk["pressed"] == ["the button"] and desk["poster"].posts == []


def test_what_cannot_be_pressed_is_posted_and_says_it_may_be_ignored(desk):
    desk["pressable"] = False
    out = click()
    assert out["ok"] and out["how"] == "posted" and out["may_be_ignored"] is True
    assert kinds(desk["poster"]) == ["down", "up"]


def test_the_app_in_front_gets_a_real_click_not_a_press(desk):
    desk["background"] = False
    out = click()
    assert out["how"] == "posted" and "may_be_ignored" not in out and desk["pressed"] == []


@pytest.mark.parametrize("cmd", [{"button": "right"}, {"count": 2}, {"modifiers": ["cmd"]}, {"phase": "down"}])
def test_only_a_plain_left_click_is_ever_a_press(desk, cmd):
    out = click(**cmd)
    assert out["ok"] and out["how"] == "posted" and desk["pressed"] == []


def test_a_right_click_is_taken_either_way_so_it_is_not_marked(desk):
    assert "may_be_ignored" not in click(button="right")


def test_unknown_whether_the_app_is_in_front_is_never_read_as_in_front(desk):
    desk["background"], desk["pressable"] = None, False
    assert click()["may_be_ignored"] is True


def test_nothing_is_posted_or_pressed_while_the_screen_is_locked_or_that_is_unknown(desk):
    for locked in (True, None):
        desk["locked"] = locked
        for out in (click(), worker._do_point_scroll({"point": list(POINT), "dy": -3}),
                    worker._do_point_drag({"from": list(POINT), "to": [500, 400]})):
            assert not out["ok"] and "locked" in out["error"]
    assert desk["poster"].posts == [] and desk["pressed"] == []


def test_the_real_lock_check_fails_closed(monkeypatch):
    import backend.core.secure_input as secure_input

    class State:
        screen_locked = None
    monkeypatch.setattr(secure_input, "read", lambda: State())
    assert "locked" in worker._locked_refusal("clicked")["error"]
    State.screen_locked = False
    assert worker._locked_refusal("clicked") is None

    def broken():
        raise OSError("no session")
    monkeypatch.setattr(secure_input, "read", broken)
    assert worker._locked_refusal("clicked") is not None


def test_a_named_app_behind_another_apps_window_is_not_clicked_or_pressed(desk):
    desk["hit"] = ("their button", OTHER)
    desk["poster"] = Poster([{**WINDOW, "pid": OTHER, "window_id": 77}, WINDOW])
    out = click(pid=APP)
    assert not out["ok"] and "another app's window" in out["error"] and desk["pressed"] == []


def test_unnamed_the_click_is_for_whichever_app_is_at_the_point(desk):
    desk["hit"], desk["pressable"] = ("their button", OTHER), False
    desk["poster"] = Poster([{**WINDOW, "pid": OTHER, "window_id": 77}, WINDOW])
    out = click()
    assert out["ok"] and out["pid"] == OTHER and out["window_id"] == 77


def test_without_accessibility_the_owner_is_read_from_the_window_list(desk):
    desk["hit"] = (None, None)
    out = click()
    assert out["ok"] and out["how"] == "posted" and out["pid"] == APP
    desk["poster"] = Poster([])
    assert "no app's window is at that point" in click()["error"]


def test_a_control_no_window_of_its_app_holds_is_pressed_a_menu_bar_item(desk):
    desk["background"] = False
    desk["poster"] = Poster([{"pid": 1, "window_id": 9, "layer": 24, "alpha": 1.0, "frame": [0.0, 0.0, 2000.0, 30.0]}])
    out = worker._do_pid_click({"point": [300, 10]}, anywhere=True)
    assert out["ok"] and out["how"] == "press" and desk["pressed"] == ["the button"]


def test_on_jarviss_display_the_point_must_be_on_it_and_any_screen_needs_no_display(desk):
    ghost = {"display_id": 5, "name": "JARVIS GHOST", "frame": [1440, 900, 1920, 1080]}
    off = worker._do_pid_click({"point": list(POINT), "pid": APP, "within": ghost})
    assert not off["ok"] and "not clicked" in off["error"]
    unsaid = worker._do_pid_click({"point": list(POINT), "pid": APP})
    assert not unsaid["ok"] and "JARVIS's display" in unsaid["error"]
    assert click()["ok"]


def test_a_scroll_or_drag_goes_to_the_app_at_the_point(desk):
    scrolled = worker._do_point_scroll({"point": list(POINT), "dy": -3})
    assert scrolled["ok"] and "may_be_ignored" not in scrolled and kinds(desk["poster"]) == ["scroll"]
    dragged = worker._do_point_drag({"from": list(POINT), "to": [500, 400]})
    assert dragged["ok"] and dragged["may_be_ignored"] is True
    assert not worker._do_point_drag({"from": list(POINT)})["ok"]


def test_a_scroll_with_no_point_is_for_the_window_in_front(desk, monkeypatch):
    monkeypatch.setattr(worker, "_front_window_centre", lambda: POINT)
    assert worker._do_point_scroll({"dy": -3})["ok"] and desk["poster"].posts[0][1] == POINT
    monkeypatch.setattr(worker, "_front_window_centre", lambda: None)
    assert "no window is in front" in worker._do_point_scroll({"dy": -3})["error"]


# -- the seam the kernel asks ---------------------------------------------------------------------------

class Worker:
    def __init__(self, answer=None) -> None:
        self.sent: List[Dict[str, Any]] = []
        self.answer = answer or {"ok": True, "how": "posted", "route": "skylight"}

    async def request(self, cmd, *, timeout=None):
        self.sent.append(dict(cmd))
        return dict(self.answer)


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(cursor_free.sys, "platform", "darwin")


def test_a_plain_click_asks_for_nothing_it_does_not_need(mac):
    w = Worker()
    assert asyncio.run(cursor_free.click((10, 20), actuator=w))["ok"]
    assert w.sent == [{"cmd": "point_click", "point": [10.0, 20.0]}]


def test_every_variant_is_said_to_the_worker(mac):
    w = Worker()
    asyncio.run(cursor_free.click((10, 20), button="right", count=2, modifiers=["cmd"], phase="down", pid=7, actuator=w))
    assert w.sent[0] == {"cmd": "point_click", "point": [10.0, 20.0], "button": "right", "count": 2,
                         "modifiers": ["cmd"], "phase": "down", "pid": 7}
    asyncio.run(cursor_free.drag((1, 2), (3, 4), actuator=w))
    assert w.sent[1] == {"cmd": "point_drag", "from": [1.0, 2.0], "to": [3.0, 4.0]}


@pytest.mark.parametrize("direction,delta", [("down", (0, -3)), ("up", (0, 3)), ("left", (3, 0)), ("right", (-3, 0))])
def test_a_direction_is_wheel_lines_positive_toward_the_start(mac, direction, delta):
    w = Worker()
    asyncio.run(cursor_free.scroll((10, 20), direction=direction, amount=3, actuator=w))
    assert (w.sent[0]["dx"], w.sent[0]["dy"]) == delta
    assert not asyncio.run(cursor_free.scroll((1, 1), direction="sideways", amount=1, actuator=w))["ok"]


def test_a_scroll_with_no_point_sends_none(mac):
    w = Worker()
    asyncio.run(cursor_free.scroll(None, dy=-3, actuator=w))
    assert w.sent == [{"cmd": "point_scroll", "dx": 0, "dy": -3}]


def test_off_macos_every_action_is_refused_and_the_worker_is_never_asked(monkeypatch):
    monkeypatch.setattr(cursor_free.sys, "platform", "win32")
    w = Worker()
    for coro in (cursor_free.click((1, 1), actuator=w), cursor_free.scroll((1, 1), dy=1, actuator=w),
                 cursor_free.drag((1, 1), (2, 2), actuator=w)):
        out = asyncio.run(coro)
        assert not out["ok"] and "macOS only" in out["error"]
    assert w.sent == []


def test_a_hover_is_refused_and_an_outcome_never_says_more_than_is_known():
    assert cursor_free.outcome(cursor_free.hover_refusal()) == (False, cursor_free.hover_refusal()["error"])
    assert cursor_free.outcome({"ok": True, "how": "press"}) == (True, None)
    done, said = cursor_free.outcome({"ok": True, "how": "posted", "may_be_ignored": True})
    assert done and "may ignore it" in said
    assert cursor_free.outcome({"ok": False}) == (False, "it was not done")


# -- the three that ask it ------------------------------------------------------------------------------

@pytest.fixture
def seam(monkeypatch):
    """What each caller asked ``cursor_free`` for; every action answered as posted."""
    asked: List[Tuple[str, tuple, Dict[str, Any]]] = []
    answer = {"ok": True, "how": "posted"}

    def record(name):
        async def fn(*args, **kwargs):
            asked.append((name, args, kwargs))
            return dict(answer)
        return fn
    for name in ("click", "scroll", "drag"):
        monkeypatch.setattr(cursor_free, name, record(name))
    return asked, answer


def lean():
    from backend.vision.lean_loop import LeanVisionLoop

    loop = LeanVisionLoop.__new__(LeanVisionLoop)
    loop._cu_to_screen = lambda coord: (int(coord[0]), int(coord[1]))
    return loop


@pytest.mark.parametrize("action,params,expected", [
    ("left_click", {}, ("click", ((10, 20),), {"button": "left", "count": 1, "modifiers": ()})),
    ("double_click", {}, ("click", ((10, 20),), {"button": "left", "count": 2, "modifiers": ()})),
    ("triple_click", {}, ("click", ((10, 20),), {"button": "left", "count": 3, "modifiers": ()})),
    ("right_click", {}, ("click", ((10, 20),), {"button": "right", "count": 1, "modifiers": ()})),
    ("middle_click", {}, ("click", ((10, 20),), {"button": "middle", "count": 1, "modifiers": ()})),
    ("left_click", {"text": "shift"}, ("click", ((10, 20),), {"button": "left", "count": 1, "modifiers": ["shift"]})),
    ("scroll", {"scroll_direction": "up", "scroll_amount": 5},
     ("scroll", ((10, 20),), {"direction": "up", "amount": 5})),
    ("left_click_drag", {"start_coordinate": [1, 2]}, ("drag", ((1, 2), (10, 20)), {})),
    ("left_mouse_down", {}, ("click", ((10, 20),), {"phase": "down"})),
    ("left_mouse_up", {}, ("click", ((10, 20),), {"phase": "up"})),
])
def test_the_vision_loops_pointer_actions_all_go_through_the_seam(seam, action, params, expected):
    asked, _ = seam
    ok, err = asyncio.run(lean()._execute_cu_action(action, {"coordinate": [10, 20], **params}))
    assert (ok, err) == (True, None) and asked == [expected]


def test_the_vision_loop_refuses_to_move_the_pointer_and_says_a_refusal(seam):
    asked, answer = seam
    ok, err = asyncio.run(lean()._execute_cu_action("mouse_move", {"coordinate": [10, 20]}))
    assert not ok and "pointer is yours" in err and asked == []
    answer.update(ok=False, error="another app's window is in front of that point, so nothing was clicked")
    ok, err = asyncio.run(lean()._execute_cu_action("left_click", {"coordinate": [10, 20]}))
    assert not ok and "another app's window" in err


def test_the_background_actuators_coordinate_backend_asks_the_seam_and_never_claims_what_it_did_not_do(seam):
    from backend.ghost_hands.background_actuator import (Action, ActionResult, ActionType, ActuatorConfig,
                                                         CGEventBackend)

    asked, answer = seam
    backend = CGEventBackend(ActuatorConfig())

    def run(kind, **kw):
        return asyncio.run(backend.execute(Action(action_type=kind, coordinates=(10, 20), **kw)))
    assert run(ActionType.CLICK).result == ActionResult.SUCCESS
    assert run(ActionType.DOUBLE_CLICK).result == ActionResult.SUCCESS
    assert run(ActionType.RIGHT_CLICK).result == ActionResult.SUCCESS
    assert run(ActionType.SCROLL, text="-4").result == ActionResult.SUCCESS
    assert asked == [("click", ((10, 20),), {}), ("click", ((10, 20),), {"count": 2}),
                     ("click", ((10, 20),), {"button": "right"}), ("scroll", ((10, 20),), {"dy": -4})]
    unsupported = run(ActionType.SELECT)
    assert unsupported.result == ActionResult.FAILED and "does not do select" in unsupported.error
    answer.update(ok=False, error="no app's window is at that point, so nothing was clicked")
    refused = run(ActionType.CLICK)
    assert refused.result == ActionResult.FAILED and "no app's window" in refused.error



def test_the_applescript_backend_clicks_a_point_through_the_seam_and_an_element_by_name(seam, monkeypatch):
    """System Events' click-at-a-position built here; whether it moves the
    pointer was never measured. A point goes through the seam, in the app
    named; a named button stays AppleScript (no position)."""
    from backend.ghost_hands import background_actuator as ba
    from backend.ghost_hands import running_apps

    asked, answer = seam
    backend = ba.AppleScriptBackend(ba.ActuatorConfig())
    monkeypatch.setattr(running_apps, "pid_for", lambda app: 812 if app == "Notes" else None)
    ran: List[str] = []

    async def osascript(*argv: str, **_kw: Any) -> Any:
        ran.append(argv[-1])
        raise AssertionError("a point must not be clicked by AppleScript")
    monkeypatch.setattr(ba.asyncio, "create_subprocess_exec", osascript)
    report = asyncio.run(backend.execute(ba.Action(action_type=ba.ActionType.CLICK, coordinates=(10, 20),
                                                   app_name="Notes")))
    assert report.result == ba.ActionResult.SUCCESS and report.metadata["via"] == "cursor_free" and ran == []
    assert asked == [("click", ((10, 20),), {"pid": 812})]
    answer.update(ok=False, error="another app's window is in front of that point, so nothing was clicked")
    refused = asyncio.run(backend.execute(ba.Action(action_type=ba.ActionType.CLICK, coordinates=(10, 20))))
    assert refused.result == ba.ActionResult.FAILED and "another app's window" in refused.error
    script = backend._build_script(ba.Action(action_type=ba.ActionType.CLICK, element_selector="OK", app_name="Notes"))
    assert 'click button "OK" of window 1' in script

# -- a point read off a picture goes stale ---------------------------------------------------------------
#
# Between the picture and the action the window may move, change size, go to
# another Space, close, or be covered -- and the same point is then something
# else. Whoever takes the picture takes the window list with it (``seen``);
# anything but "as it was" is a refusal that names what happened.

def moved(window=WINDOW, **changes):
    return {**window, **changes}


MENU = {"pid": APP, "window_id": 3099, "layer": 101, "alpha": 1.0, "frame": [250.0, 350.0, 200.0, 300.0]}
OVERLAY = {"pid": 77, "window_id": 12, "layer": 25, "alpha": 1.0, "frame": [0.0, 0.0, 1440.0, 900.0]}
BEHIND = {"pid": OTHER, "window_id": 4001, "layer": 0, "alpha": 1.0, "frame": [0.0, 0.0, 1440.0, 900.0]}
ELSEWHERE = {"pid": OTHER, "window_id": 4002, "layer": 0, "alpha": 1.0, "frame": [1000.0, 50.0, 300.0, 200.0]}


def test_a_window_that_is_as_it_was_is_not_stale_whatever_else_moved():
    assert pid_click.stale([WINDOW, BEHIND], [WINDOW, BEHIND], POINT) is None
    # A window that does not hold the point, and what is behind the one that does, are not in the picture there.
    now = [moved(ELSEWHERE, frame=[900.0, 60.0, 300.0, 200.0]), WINDOW, moved(BEHIND, frame=[5.0, 5.0, 1440.0, 900.0])]
    assert pid_click.stale([ELSEWHERE, WINDOW, BEHIND], now, POINT) is None


@pytest.mark.parametrize("frame", [[140.0, 100.0, 800.0, 600.0], [100.0, 100.0, 640.0, 480.0]])
def test_a_window_that_moved_or_changed_size_is_refused_with_where_it_was_and_is(frame):
    refusal = pid_click.stale([WINDOW], [moved(frame=frame)], POINT)
    assert refusal["ok"] is False and refusal["refusal"] == pid_click.DRIFTED == "window_drifted"
    assert refusal["was"] == [100, 100, 800, 600] and refusal["now"] == [int(v) for v in frame]
    assert (refusal["window_id"], refusal["pid"]) == (3021, APP)
    assert "moved or changed size" in refusal["error"] and refusal["error"].endswith("nothing was clicked: look again")


def test_a_window_no_longer_on_the_screen_is_off_its_space_or_gone():
    off = pid_click.stale([WINDOW], [], POINT, elsewhere=lambda window_id: window_id == 3021)
    assert off["refusal"] == pid_click.OFF_SPACE == "window_off_space" and "another Space" in off["error"]
    assert off["was"] == [100, 100, 800, 600] and off["now"] is None
    for elsewhere in (lambda window_id: False, None):
        gone = pid_click.stale([WINDOW], [], POINT, elsewhere=elsewhere)
        assert gone["refusal"] == pid_click.GONE == "window_gone" and "closed" in gone["error"]


def test_something_new_in_front_of_the_point_is_refused():
    covered = pid_click.stale([WINDOW], [moved(BEHIND, window_id=5000, frame=[200.0, 300.0, 400.0, 400.0]), WINDOW], POINT)
    assert covered["refusal"] == pid_click.COVERED == "window_covered" and covered["window_id"] == 5000
    # The picture showed bare desktop there, and a window is there now.
    assert pid_click.stale([], [WINDOW], POINT)["refusal"] == pid_click.COVERED


def test_a_menu_the_picture_showed_that_has_closed_is_refused_though_the_window_under_it_stayed():
    gone = pid_click.stale([MENU, WINDOW], [WINDOW], POINT)
    assert gone["refusal"] == pid_click.GONE and gone["window_id"] == MENU["window_id"]


def test_an_overlay_over_the_whole_screen_does_not_hide_the_window_under_it_moving():
    refusal = pid_click.stale([OVERLAY, WINDOW], [OVERLAY, moved(frame=[160.0, 100.0, 800.0, 600.0])], POINT)
    assert refusal["refusal"] == pid_click.DRIFTED and refusal["window_id"] == WINDOW["window_id"]


def test_a_look_that_cannot_be_read_is_never_unchanged():
    for seen in ("the windows", [{"pid": APP}], 7):
        refusal = pid_click.stale(seen, [WINDOW], POINT, undone="scrolled")
        assert refusal["ok"] is False and refusal["refusal"] == "window_unknown" and "nothing was scrolled" in refusal["error"]


def test_nothing_is_posted_at_a_point_that_went_stale_and_an_unchanged_one_is(monkeypatch):
    monkeypatch.setenv("JARVIS_POINTER_DRAG_STEPS", "2")
    monkeypatch.setenv("JARVIS_POINTER_DRAG_STEP_S", "0")
    was = [moved(frame=[60.0, 100.0, 800.0, 600.0])]
    for act, undone in ((lambda p: pid_click.click(p, APP, POINT, seen=was), "clicked"),
                        (lambda p: pid_click.scroll(p, APP, POINT, dy=-3, seen=was), "scrolled"),
                        (lambda p: pid_click.drag(p, APP, POINT, (350.0, 400.0), seen=was), "dragged")):
        p = Poster()
        refusal = act(p)
        assert refusal["refusal"] == pid_click.DRIFTED and f"nothing was {undone}" in refusal["error"] and p.posts == []
    p = Poster()
    assert pid_click.click(p, APP, POINT, seen=[WINDOW])["ok"] and kinds(p) == ["down", "up"]
    # Whether a window that left the screen still exists is the io's to say.
    p = Poster(windows=[])
    p.exists = lambda window_id: True
    assert pid_click.click(p, APP, POINT, seen=[WINDOW])["refusal"] == pid_click.OFF_SPACE


def test_the_worker_refuses_a_stale_point_before_it_presses_or_posts(desk):
    stale_look = [moved(frame=[60.0, 100.0, 800.0, 600.0])]
    out = click(seen=stale_look)                              # a background app's pressable control: still not pressed
    assert out["refusal"] == "window_drifted" and desk["pressed"] == [] and desk["poster"].posts == []
    assert click(seen=[WINDOW]) == {"ok": True, "how": "press", "point": [300, 400], "pid": APP}
    for out in (worker._do_point_scroll({"point": list(POINT), "dy": -3, "seen": stale_look}),
                worker._do_point_drag({"from": list(POINT), "to": [350, 400], "seen": stale_look})):
        assert out["refusal"] == "window_drifted" and desk["poster"].posts == []


def test_a_button_that_is_down_is_always_let_up_whatever_moved(desk):
    desk["pressable"] = False
    stale_look = [moved(frame=[60.0, 100.0, 800.0, 600.0])]
    assert click(phase="down", seen=stale_look)["refusal"] == "window_drifted"
    out = click(phase="up", seen=stale_look)
    assert out["ok"] and kinds(desk["poster"]) == ["up"]


def test_the_layout_is_the_windows_on_the_screen_and_a_scroll_with_no_point_is_not_judged_by_it(desk, monkeypatch):
    assert worker._do_window_layout({}) == {"ok": True, "windows": [WINDOW]}
    monkeypatch.setattr(worker, "_front_window_centre", lambda: POINT)
    assert worker._do_point_scroll({"dy": -3, "seen": [moved(frame=[60.0, 100.0, 800.0, 600.0])]})["ok"]

    def unreadable():
        raise OSError("no window server")
    desk["poster"].windows = unreadable
    assert worker._do_window_layout({})["ok"] is False
    assert click(seen=[WINDOW])["refusal"] == "window_unknown"   # unknown is not "unchanged"


def test_a_look_is_the_windows_now_or_nothing_and_is_handed_back_with_the_action(mac):
    w = Worker({"ok": True, "windows": [WINDOW]})
    seen = asyncio.run(cursor_free.look(actuator=w))
    assert seen == [WINDOW] and w.sent == [{"cmd": "window_layout"}]
    assert asyncio.run(cursor_free.look(actuator=Worker({"ok": False, "error": "x"}))) is None

    class Broken:
        async def request(self, cmd, **_kw):
            raise OSError("the worker is gone")
    assert asyncio.run(cursor_free.look(actuator=Broken())) is None

    w = Worker()
    asyncio.run(cursor_free.click((10, 20), seen=seen, actuator=w))
    asyncio.run(cursor_free.scroll((10, 20), dy=-3, seen=seen, actuator=w))
    asyncio.run(cursor_free.scroll(None, dy=-3, seen=seen, actuator=w))      # no point: nothing read off a picture
    asyncio.run(cursor_free.drag((1, 2), (3, 4), seen=seen, actuator=w))
    assert [cmd.get("seen") for cmd in w.sent] == [[WINDOW], [WINDOW], None, [WINDOW]]


def test_off_macos_there_is_no_look(monkeypatch):
    monkeypatch.setattr(cursor_free.sys, "platform", "linux")
    w = Worker()
    assert asyncio.run(cursor_free.look(actuator=w)) is None and w.sent == []


def test_no_test_reaches_the_real_worker_through_the_seam(mac):
    """``tests/conftest.py``: unnamed, the seam's worker refuses."""
    assert asyncio.run(cursor_free.look()) is None
    out = asyncio.run(cursor_free.click((10, 20)))
    assert out == {"ok": False, "error": "tests have no desktop worker"}


def test_the_vision_loop_takes_the_look_with_the_picture_and_hands_it_back(seam, monkeypatch):
    asked, _ = seam
    loop, pictures = lean(), ["png"]

    async def png():
        return pictures[0]

    async def look(**_kw):
        return [WINDOW]
    loop._capture_cu_png = png
    monkeypatch.setattr(cursor_free, "look", look)
    assert asyncio.run(loop._capture_cu_screenshot()) == "png" and loop._seen == [WINDOW]
    for action, params in (("left_click", {}), ("scroll", {"scroll_direction": "up", "scroll_amount": 5}),
                           ("left_click_drag", {"start_coordinate": [1, 2]}), ("left_mouse_down", {}),
                           ("left_mouse_up", {})):
        asyncio.run(loop._execute_cu_action(action, {"coordinate": [10, 20], **params}))
    assert [kwargs.get("seen") for _, _, kwargs in asked] == [[WINDOW], [WINDOW], [WINDOW], [WINDOW], None]
    pictures[0] = None                                        # no picture: no look is kept from an earlier one
    assert asyncio.run(loop._capture_cu_screenshot()) is None and loop._seen is None


def test_the_yabai_aware_actuators_click_asks_the_seam_and_says_a_refusal(seam):
    """It posted a down and an up into the hardware event stream."""
    from backend.ghost_hands import yabai_aware_actuator as yaa

    asked, answer = seam
    owner = next(cls for cls in vars(yaa).values() if isinstance(cls, type) and "_cg_click" in vars(cls))
    hands = owner.__new__(owner)
    assert asyncio.run(hands._cg_click(640.0, 400.0, 812)) is True
    assert asked == [("click", ((640.0, 400.0),), {"pid": 812})]
    answer.update(ok=False, error="another app's window is in front of that point, so nothing was clicked")
    assert asyncio.run(hands._cg_click(640.0, 400.0)) is False        # a refusal is not "clicked"
