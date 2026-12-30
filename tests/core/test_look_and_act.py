"""Work by sight (``core.look_and_act``): one look, one decision, one action.

What is held here: the user's cursor is never used; the user's stop ends it
where it waits and no action starts after it; what was not done, not seen or
not readable is never reported as done.

Nothing here reaches the desktop, a model or ``osascript``: the seams are
stand-ins.
"""
from __future__ import annotations

import ast
import asyncio
import base64
import io
import time
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.core import command_cancel as cc
from backend.core import cursor_free, ghost_mode
from backend.core import look_and_act as laa
from backend.core.sight_on_ghost import Acted

SOURCE = Path(laa.__file__).read_text(encoding="utf-8")
BOUND_S = 0.150
LOOK = [{"pid": 812, "window_id": 3021, "frame": [100.0, 100.0, 800.0, 600.0]}]
DRIFTED = {"ok": False, "refusal": "window_drifted",
           "error": "the window at that point has moved or changed size since it was looked at, look again"}
CLICK = {"action_type": "click", "detail": {"x": 1, "y": 2}, "message": "clicking"}
DONE = {"done": True, "last_action_worked": True, "message": "the note is open"}


# ------------------------------------------------------------------ the turns
class Screen:
    """A screen whose waits take as long as the test says."""

    def __init__(self, *, look_s=0.0, settle_s=0.0, prepare_s=0.0, acted=Acted(True), picture="picture") -> None:
        self.waits = {"prepare": prepare_s, "look": look_s, "settle": settle_s}
        self.acted, self.picture, self.did = acted, picture, []

    async def prepare(self, settle_s):
        await self._wait("prepare")

    async def look(self, budget_s):
        await self._wait("look")
        return self.picture

    async def settle(self, budget_s):
        await self._wait("settle")

    async def _wait(self, what):
        self.did.append(what)
        await asyncio.sleep(self.waits[what])

    def to_point(self, detail, grid):
        return detail

    async def _act(self, what):
        self.did.append(what)
        if isinstance(self.acted, Exception):
            raise self.acted
        return self.acted

    async def click(self, detail):
        return await self._act("click")

    async def type(self, text):
        return await self._act(f"type {text}")

    async def key(self, combo):
        return await self._act(f"key {combo}")

    async def scroll(self, direction, amount):
        return await self._act(f"scroll {direction} {amount}")


@pytest.fixture
def decisions(monkeypatch):
    """The model's scripted answers (the last one repeats), and what it was told."""
    script = SimpleNamespace(answers=[CLICK], seen=[], takes_s=0.0, on_decide=None)

    async def decide(picture, app, goal, actions):
        script.seen.append([dict(a) for a in actions])
        await asyncio.sleep(script.takes_s)
        if script.on_decide:
            script.on_decide()
        return dict(script.answers.pop(0) if len(script.answers) > 1 else script.answers[0])
    monkeypatch.setattr(laa, "decide", decide)
    cc.reset_cancellation_registry()
    yield script
    cc.reset_cancellation_registry()


def turns(screen):
    return asyncio.run(laa.run_turns(screen, "Notes", "open the note", 0.0))


def test_each_turn_is_one_look_one_decision_one_action_until_the_picture_shows_it_done(decisions):
    decisions.answers = [CLICK, {"action_type": "type", "detail": {"text": "milk"}, "last_action_worked": True},
                         {"action_type": "key", "detail": {"key": "enter"}},
                         {"action_type": "scroll", "detail": {"direction": "down", "amount": 4}}, DONE]
    screen = Screen()
    out = turns(screen)
    assert out["success"] is True and out["final_message"] == "the note is open" and out["steps_taken"] == 4
    assert [d for d in screen.did if d not in ("look", "settle")] == ["click", "type milk", "key enter", "scroll down 4"]
    assert screen.did.count("look") == 5 and "error" not in out
    assert out["actions"][0]["worked"] is True


def test_the_next_decision_is_told_which_action_did_not_take_effect_and_why(decisions):
    decisions.answers = [CLICK, {**CLICK, "last_action_worked": True}, DONE]
    out = turns(Screen(acted=Acted(False, "the window moved")))
    told = decisions.seen[1][0]
    assert told["worked"] is False and told["message"] == "clicking -- not done: the window moved"
    assert out["actions"][0]["worked"] is False           # refused: the picture cannot make it done


@pytest.mark.parametrize("bad, why", [
    ({"action_type": "drag", "detail": {}}, "unknown action 'drag'"),
    ({"action_type": "type", "detail": {"text": ""}}, "no text was given"),
    ({"action_type": None, "detail": None}, "unknown action ''")])
def test_an_action_that_means_nothing_does_nothing_and_is_said_back(decisions, bad, why):
    decisions.answers, screen = [bad, DONE], Screen()
    out = turns(screen)
    assert why in out["actions"][0]["message"] and [d for d in screen.did if d not in ("look", "settle")] == []


@pytest.mark.parametrize("detail, did", [
    ({}, "scroll down 3"), ({"direction": "up"}, "scroll up 3"), ({"amount": 7}, "scroll down 7")])
def test_a_scroll_without_a_direction_or_an_amount_is_three_lines_down(decisions, detail, did):
    decisions.answers, screen = [{"action_type": "scroll", "detail": detail}, DONE], Screen()
    turns(screen)
    assert did in screen.did


def test_the_position_the_model_gave_is_the_one_converted_whatever_its_shape(decisions):
    decisions.answers, screen, given = [
        {**CLICK, "detail": {"element": "Run", "point_2d": [30, 70]}, "coordinate_grid": 1000}, DONE], Screen(), []
    screen.to_point = lambda detail, grid: given.append((detail["x"], detail["y"], grid)) or detail
    turns(screen)
    assert given == [(30, 70, 1000)]


def test_an_action_that_breaks_is_said_back_not_raised(decisions):
    decisions.answers = [CLICK, DONE]
    out = turns(Screen(acted=RuntimeError("worker gone")))
    assert "RuntimeError: worker gone" in out["actions"][0]["message"]


@pytest.mark.parametrize("answer, picture, said", [
    ({"failed": True, "message": "I could not see the screen"}, "picture", "could not see"),
    ({"impossible": True, "message": "there is no such note"}, "picture", "no such note"),
    (DONE, None, "could not see the screen")])
def test_what_was_not_seen_or_cannot_be_done_is_a_failure_and_nothing_is_touched(decisions, answer, picture, said):
    decisions.answers, screen = [answer], Screen(picture=picture)
    out = turns(screen)
    assert out["success"] is False and said in out["error"] == out["final_message"] and "click" not in screen.did


def test_running_out_of_turns_is_a_failure(decisions, monkeypatch):
    monkeypatch.setenv("JARVIS_NATIVE_CONTROL_MAX_STEPS", "3")
    screen = Screen()
    out = turns(screen)
    assert out["success"] is False and screen.did.count("click") == out["steps_taken"] == 3
    assert "not done after 3 steps" in out["error"]


# ------------------------------------------------------------------ the user's stop
async def run_and_cancel(screen):
    with cc.cancel_scope("cmd-1"):
        task = asyncio.ensure_future(laa.run_turns(screen, "Notes", "edit", 0.0))
        await asyncio.sleep(0.05)
        at = time.monotonic()
        assert cc.cancel_command("cmd-1", "cancelled_by_the_user") == cc.CancelOutcome.STOPPING
        with pytest.raises(cc.CommandInterrupted, match="cancelled_by_the_user"):
            await task
        return time.monotonic() - at


@pytest.mark.parametrize("model_s, waits, clicks", [
    (10.0, {}, 0), (0.0, {"look_s": 10.0}, 0), (0.0, {"settle_s": 10.0}, 1)])
def test_a_stop_ends_it_where_it_waits_and_nothing_follows(decisions, model_s, waits, clicks):
    decisions.takes_s, screen = model_s, Screen(**waits)
    assert asyncio.run(run_and_cancel(screen)) < BOUND_S
    assert screen.did.count("click") == clicks and screen.did[-1] in ("look", "settle")


def test_a_stop_between_the_decision_and_the_action_starts_no_action(decisions):
    decisions.on_decide = lambda: cc.cancel_command("cmd-1", "cancelled_by_the_user")
    screen = Screen()

    async def go():
        with cc.cancel_scope("cmd-1"):
            await laa.run_turns(screen, "Notes", "edit", 0.0)
    with pytest.raises(cc.CommandInterrupted):
        asyncio.run(go())
    assert screen.did == ["look"]


def test_a_stop_that_lands_just_after_the_decision_still_starts_no_action(decisions):
    """The decision had already come back when the stop arrived: the wait has
    nothing left to cut off, and the safe point before the action holds it."""
    decisions.on_decide = lambda: asyncio.get_running_loop().call_soon(
        cc.cancel_command, "cmd-1", "cancelled_by_the_user")
    screen = Screen()

    async def go():
        with cc.cancel_scope("cmd-1"):
            await laa.run_turns(screen, "Notes", "edit", 0.0)
    with pytest.raises(cc.CommandInterrupted):
        asyncio.run(go())
    assert screen.did == ["look"]


@pytest.mark.parametrize("env, taken", [(None, 20), ("many", 20), ("0", 1)])
def test_how_many_turns_it_gets(decisions, monkeypatch, env, taken):
    monkeypatch.delenv("JARVIS_NATIVE_CONTROL_MAX_STEPS", raising=False)
    if env:
        monkeypatch.setenv("JARVIS_NATIVE_CONTROL_MAX_STEPS", env)
    assert turns(Screen())["steps_taken"] == taken


@pytest.mark.parametrize("answer", [{**CLICK, "done": "false"}, {**CLICK, "done": "no"}, {**CLICK, "done": 1}])
def test_only_a_plain_true_is_done(decisions, monkeypatch, answer):
    monkeypatch.setenv("JARVIS_NATIVE_CONTROL_MAX_STEPS", "1")
    decisions.answers = [answer]
    assert turns(Screen())["success"] is False


def test_every_wait_in_the_turns_is_raced_and_no_action_is():
    tree = ast.parse(SOURCE)
    body = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "run_turns")
    awaited = [ast.unparse(n.value) for n in ast.walk(body) if isinstance(n, ast.Await)]
    assert sorted(a for a in awaited if not a.startswith("race(")) == ["_act(screen, choice, said, actions)"]
    assert len(awaited) == 4


# ------------------------------------------------------------------ the whole tool
@pytest.fixture
def entry(monkeypatch, decisions):
    """``interact_with_app`` with its lease, ledger and screen recorded."""
    from backend.core import app_hands, screen_lease
    rec = SimpleNamespace(noted=[], lease=[], refusal="", screen=Screen(), script=decisions)

    async def state(app):
        return None

    @asynccontextmanager
    async def acting(who):
        rec.lease.append("taken")
        try:
            yield
        finally:
            rec.lease.append("released")

    @asynccontextmanager
    async def screen_for(app):
        assert rec.lease == ["taken"]
        yield rec.screen
    monkeypatch.setattr(app_hands, "app_state", state)
    monkeypatch.setattr(app_hands, "run_refusal", lambda *a, **k: rec.refusal)
    monkeypatch.setattr(app_hands, "note_run", lambda *a, **k: rec.noted.append(k["failed"]))
    monkeypatch.setattr(screen_lease, "acting", acting)
    monkeypatch.setattr(laa, "screen_for", screen_for)
    return rec


def interact(**payload):
    return asyncio.run(laa.interact_with_app({"app_name": "Notes", "goal": "edit", **payload}))


def test_the_tool_works_under_the_lease_and_notes_how_it_went(entry):
    entry.script.answers = [DONE]
    assert interact()["success"] is True and entry.noted == [False] and entry.lease == ["taken", "released"]
    entry.lease.clear()
    entry.script.answers = [{"impossible": True, "message": "no"}]
    assert interact()["success"] is False and entry.noted == [False, True]


@pytest.mark.parametrize("missing", ["app_name", "goal"])
def test_without_an_app_or_a_goal_nothing_starts(entry, missing):
    out = interact(**{missing: " "})
    assert out["success"] is False and missing in out["error"] and entry.lease == []


def test_a_goal_that_just_failed_the_same_way_is_refused_before_any_look(entry):
    entry.refusal = "this failed here already"
    out = interact()
    assert out["success"] is False and out["error"] == "this failed here already"
    assert entry.screen.did == [] and entry.script.seen == [] and entry.noted == []


@pytest.mark.parametrize("env, seconds", [(None, 1.0), ("0.25", 0.25), ("-3", 0.0), ("soon", 1.0)])
def test_the_screen_gets_the_configured_time_to_show_an_effect(entry, monkeypatch, env, seconds):
    monkeypatch.delenv("JARVIS_NATIVE_CONTROL_STEP_DELAY", raising=False)
    if env:
        monkeypatch.setenv("JARVIS_NATIVE_CONTROL_STEP_DELAY", env)
    given = []

    async def prepare(settle_s):
        given.append(settle_s)
    entry.screen.prepare, entry.script.answers = prepare, [DONE]
    interact()
    assert given == [seconds]


def test_a_screen_that_cannot_be_seen_is_a_failure_that_is_not_held_against_the_goal(entry):
    from backend.core.ghost_sight import SightUnavailable

    async def prepare(settle_s):
        raise SightUnavailable("Notes is not installed")
    entry.screen.prepare = prepare
    out = interact()
    assert out["success"] is False and out["steps_taken"] == 0 and entry.noted == []
    assert out["error"] == "I couldn't see the screen to work in Notes: Notes is not installed"


def test_a_stop_while_the_app_is_opened_is_not_noted_as_a_failure(entry):
    entry.screen = Screen(prepare_s=10.0)

    async def go():
        with cc.cancel_scope("cmd-3"):
            task = asyncio.ensure_future(laa.interact_with_app({"app_name": "Notes", "goal": "edit"}))
            await asyncio.sleep(0.05)
            at = time.monotonic()
            cc.cancel_command("cmd-3", "cancelled_by_the_user")
            with pytest.raises(cc.CommandInterrupted):
                await task
            return time.monotonic() - at
    assert asyncio.run(go()) < BOUND_S
    assert entry.screen.did == ["prepare"] and entry.noted == [] and entry.lease == ["taken", "released"]


# ------------------------------------------------------------------ the decision
@pytest.mark.parametrize("text", ['{"done": true}', '```json\n{"done": true}\n```', 'Sure: {"done": true} there', '{"done": true}.'])
def test_an_answer_is_read_with_whatever_is_around_it(text):
    assert laa.read_choice(text) == {"done": True}


@pytest.mark.parametrize("text", ["", None, "Done!", "{broken", "}{", "[1]", '{"done": tru}'])
def test_an_answer_that_cannot_be_read_decides_nothing(text):
    with pytest.raises(ValueError, match="could not be read"):
        laa.read_choice(text)


def test_an_unreadable_mind_is_followed_by_claude_and_two_unreadable_answers_are_a_failure(monkeypatch):
    from backend.core import frame_gate, prime_client, voice_brain_lane
    said = {"mind": "I think it is done.", "claude": '{"done": true, "message": "ok"}'}
    prompts: List[str] = []

    async def look(**kw):
        prompts.append(kw["prompt"])
        return SimpleNamespace(content=said["mind"], metadata={"coordinate_grid": 1000})

    async def client():
        return SimpleNamespace(send_vision_request=look)

    async def claude(job, **kw):
        assert job == laa.PAID_JOB
        return said["claude"]
    cleared: List[str] = []
    monkeypatch.setattr(prime_client, "get_prime_client", client)
    monkeypatch.setattr(voice_brain_lane, "claude_message", claude)
    monkeypatch.setattr(frame_gate, "require_payload_egress", lambda job, asked: cleared.append(job) or asked)

    def decide():
        return asyncio.run(laa.decide("cGlj", "Notes", "edit", [{"action_type": "click", "message": "m", "worked": False}]))
    assert decide() == {"done": True, "message": "ok"} and cleared == [laa.PAID_JOB]
    assert "[click] m -- DID NOT TAKE EFFECT" in prompts[0]
    said["claude"] = "It is done."
    blind = decide()
    assert blind["failed"] is True and not blind.get("done") and "could not be read" in blind["message"]
    said["mind"] = '{"action_type": "click"}'
    assert decide()["coordinate_grid"] == 1000 and len(cleared) == 2       # the Mind answered: nothing paid


def test_the_model_is_reminded_of_its_last_eight_actions(monkeypatch):
    told: List[str] = []

    async def mind(picture, prompt):
        told.append(prompt)
        return {"done": True}
    monkeypatch.setattr(laa, "_ask_mind", mind)
    asyncio.run(laa.decide("cGlj", "Notes", "edit", [{"action_type": "key", "message": f"m{i}."} for i in range(10)]))
    assert "m1." not in told[0] and "m2." in told[0] and "m9." in told[0]


# ------------------------------------------------------------------ the user's screen
class Desk:
    """What the cursor-free seam was asked for, and what it answers."""

    def __init__(self) -> None:
        self.asked: List[Tuple[str, tuple, Dict[str, Any]]] = []
        self.answers: List[Dict[str, Any]] = []
        self.at: Optional[Dict[str, int]] = None
        self.sent: List[Dict[str, Any]] = []
        self.focus: List[Dict[str, Any]] = []
        self.keyboard: Dict[str, Any] = {"ok": True, "typing_is_safe": True}

    async def request(self, cmd):
        if cmd["cmd"] == "ax_view":
            return {"ok": True, "elements": self.focus}
        self.sent.append(cmd)
        return self.answers.pop(0) if self.answers else {"ok": True}

    async def resolve(self, **kw):
        return self.at


@pytest.fixture
def desk(monkeypatch) -> Desk:
    from backend.neural_mesh.agents import accessibility_resolver
    d = Desk()

    def record(name: str) -> Any:
        async def fn(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            d.asked.append((name, args, kwargs))
            return dict(d.answers.pop(0)) if d.answers else {"ok": True, "how": "posted"}
        return fn

    async def look(**_kw):
        return list(LOOK)

    async def keyboard(actuator):
        return d.keyboard
    for name in ("click", "scroll"):
        monkeypatch.setattr(cursor_free, name, record(name))
    monkeypatch.setattr(cursor_free, "look", look)
    monkeypatch.setattr(ghost_mode, "input_state", keyboard)
    monkeypatch.setattr(accessibility_resolver, "get_accessibility_resolver", lambda: d)
    return d


def users(desk: Desk) -> laa.UserScreen:
    screen = laa.UserScreen("Notes", desk)
    screen.pid, screen._seen = 812, LOOK
    return screen


NAMED = {"element": "Send", "x": 300, "y": 410}


def test_an_element_found_by_name_is_clicked_where_it_is_now_in_its_own_app(desk):
    desk.at = {"x": 640, "y": 400}
    assert asyncio.run(users(desk).click(NAMED)) == Acted(True)
    assert desk.asked == [("click", ((640, 400),), {"pid": 812})]          # read now: no picture goes with it


def test_a_position_read_off_the_picture_goes_with_the_look_taken_with_it(desk):
    assert asyncio.run(users(desk).click(NAMED)).ok
    assert desk.asked == [("click", ((300, 410),), {"pid": 812, "seen": LOOK})]


def test_a_refused_click_tries_the_other_way_once_and_says_the_last_refusal(desk):
    desk.at, desk.answers = {"x": 640, "y": 400}, [{"ok": False, "error": "covered"}, DRIFTED]
    acted = asyncio.run(users(desk).click(NAMED))
    assert not acted.ok and "moved or changed size" in acted.why and len(desk.asked) == 2


def test_nothing_to_click_is_said_as_that(desk):
    assert asyncio.run(users(desk).click({"element": ""})) == Acted(False, "no way to click it was found")
    assert desk.asked == []


def test_a_scroll_is_the_window_in_front_and_its_outcome_is_the_workers(desk):
    assert asyncio.run(users(desk).scroll(" Down ", -5)).ok
    assert desk.asked == [("scroll", (None,), {"direction": "down", "amount": 5})]
    desk.answers = [{"ok": False, "error": "no window is in front"}]
    assert "no window is in front" in asyncio.run(users(desk).scroll("up", 3)).why


def test_keys_go_to_the_app_and_never_into_a_password_field_or_a_locked_keyboard(desk):
    screen = users(desk)
    assert asyncio.run(screen.type("milk")).ok and asyncio.run(screen.key("return")).ok
    assert [(c["cmd"], c["pid"]) for c in desk.sent] == [("type_unicode", 812), ("key", 812)]
    desk.sent.clear()
    desk.focus = [{"focused": True, "secure": True}]
    assert "password field" in asyncio.run(screen.type("x")).why
    desk.focus, desk.keyboard = [], {"ok": True, "typing_is_safe": False, "why_not": "the screen is locked"}
    assert "locked" in asyncio.run(screen.key("return")).why
    desk.keyboard, screen.pid = {"ok": True, "typing_is_safe": True}, None
    assert "which process" in asyncio.run(screen.type("x")).why and desk.sent == []
    screen.pid, desk.answers = 812, [{"ok": False, "error": "the app is gone"}]
    assert asyncio.run(screen.type("x")) == Acted(False, "the app is gone")


@pytest.mark.parametrize("opened, works", [
    (dict(ok=True, in_front=True, pid=7), True), (dict(ok=True, in_front=None, pid=None), True),
    (dict(ok=True, in_front=False, pid=7), False), (dict(ok=False, in_front=None, pid=None, error="not installed"), False)])
def test_nothing_is_done_in_an_app_that_is_not_in_front(desk, monkeypatch, opened, works):
    from backend.core import desktop_open
    from backend.core.ghost_sight import SightUnavailable
    from backend.ghost_hands import running_apps

    async def open_app(name):
        return desktop_open.OpenOutcome(kind="app", target=name, **opened)
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    monkeypatch.setattr(running_apps, "pid_for", lambda app: 99)
    screen = laa.UserScreen("Notes", desk)
    if works:
        asyncio.run(screen.prepare(0.0))
        assert screen.pid == (opened["pid"] or 99)
    else:
        with pytest.raises(SightUnavailable, match=opened.get("error") or "brought to the front"):
            asyncio.run(screen.prepare(0.0))


def _jpeg(size=(1536, 960)) -> str:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size).save(buf, "JPEG")
    return base64.b64encode(buf.getvalue()).decode()


def test_no_picture_keeps_no_look_from_an_earlier_one(desk, monkeypatch):
    import numpy as np
    from backend.vision import outgoing_picture
    from tests.support.painted_stand_in import painted
    shots: List[Any] = [painted(np.zeros((1000, 3000, 3), np.uint8)), outgoing_picture.NoPicture("sight_paused"),
                        RuntimeError("the display is asleep")]

    async def shot():
        taken = shots.pop(0)
        if isinstance(taken, Exception):
            raise taken
        return taken
    monkeypatch.setattr(outgoing_picture, "of_main_display", shot)
    screen = users(desk)
    screen._seen = None
    monkeypatch.setenv("JARVIS_SCREENSHOT_MAX_DIM", "300")
    shots.insert(0, shots[0])
    assert laa._size_of(asyncio.run(screen.look(0.0))) == (300, 100)
    monkeypatch.delenv("JARVIS_SCREENSHOT_MAX_DIM")
    assert laa._size_of(asyncio.run(screen.look(0.0))) == (1536, 512) and screen._seen == LOOK
    for _ in range(2):
        assert asyncio.run(screen.look(0.0)) is None and screen._seen is None


def test_a_position_is_clicked_in_display_points_and_one_that_cannot_be_converted_is_dropped(monkeypatch):
    from backend.core import native_display
    monkeypatch.setattr(native_display, "main_display_size", lambda: (1440, 900))
    shot = _jpeg()
    assert laa.in_display_points({"element": "Run", "x": 855, "y": 830}, 1000, shot) == {
        "element": "Run", "x": 1231, "y": 747}
    assert laa.in_display_points({"x": 768, "y": 480}, None, shot) == {"x": 720, "y": 450}
    assert laa.in_display_points({"element": "Run", "x": "left", "y": 1}, 1000, shot) == {"element": "Run"}
    monkeypatch.setattr(native_display, "main_display_size", lambda: None)
    assert laa.in_display_points({"x": 855, "y": 830}, 1000, shot) == {}


def test_the_users_screen_converts_a_position_with_the_picture_it_was_read_off(desk, monkeypatch):
    from backend.core import native_display
    monkeypatch.setattr(native_display, "main_display_size", lambda: (1440, 900))
    screen = users(desk)
    screen._picture = _jpeg()
    assert screen.to_point({"x": 768, "y": 480}, None) == {"x": 720, "y": 450}
    screen._picture = None
    assert screen.to_point({"element": "Run", "x": 768, "y": 480}, None) == {"element": "Run"}


def test_the_screen_is_given_its_time_to_settle(desk, monkeypatch):
    slept: List[float] = []

    async def sleep(seconds):
        slept.append(seconds)
    monkeypatch.setattr(laa.asyncio, "sleep", sleep)
    asyncio.run(users(desk).settle(0.75))
    assert slept == [0.75]


def test_there_is_no_way_to_take_the_cursor_and_no_client_of_its_own():
    # Spelled in halves: the cursor guard (test_nothing_takes_the_cursor) reads this file too.
    for gone in ("cli" + "click", "click " + "at {", "py" + "autogui", "CGWarp" + "MouseCursorPosition", "osascript",
                 "import anthropic", "ANTHROPIC_API_KEY"):
        assert gone not in SOURCE, gone
    assert SOURCE.count("voice_brain_lane.claude_message(") == 1
