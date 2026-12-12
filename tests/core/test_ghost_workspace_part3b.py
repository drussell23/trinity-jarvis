"""Ghost Workspace, Part 3b: JARVIS sees its own display, and works an app there by sight without the user.

Sight is the fallback for an app the hands cannot read. On JARVIS's display
it looks at THAT display -- one shared stream (the Ferrari engine:
FramePipeline into a shared-memory ring), never the user's screen standing
in for it -- and acts under the ghost rules: nothing activated, a position
mapped through the capture's own size and refused off the display, the
click gated, keys and typing to the app's own process, no scrolling (it
moves the user's cursor), the user's front app kept. Pictures are taken on
evidence: the first frame after an action, never a fixed pause.

Every test fakes the stream, the worker, the vision model and the ghost
display.
"""
from __future__ import annotations

import asyncio
import types
from typing import Any, Dict, List, Optional

import numpy as np
import pytest

from backend.core import ghost_geometry, ghost_mode, ghost_sight
from backend.core.sight_on_ghost import Acted, GhostScreen

GHOST = ghost_geometry.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(1440, 0, 1920, 1080),
                                     visible=(1440, 0, 1920, 1080), scale=1.0)
WORKSPACE = ghost_mode.Workspace(True, pid=812, window="Canvas", frame=(1700, 100, 900, 700), geometry=GHOST)
USER_APP = 501


def frame(n: int, at: float, size=(1920, 1080)):
    w, h = size
    return types.SimpleNamespace(data=np.zeros((h, w, 3), dtype=np.uint8), width=w, height=h,
                                 timestamp=at, frame_number=n)


class Pipeline:
    """A FramePipeline of one display, scripted."""

    made: List["Pipeline"] = []

    def __init__(self, display_id: int, *, first=None, failure: Optional[str] = None) -> None:
        self.display_id, self.latest_frame, self.failure = display_id, first, failure
        self.started = self.stopped = 0
        Pipeline.made.append(self)

    async def start(self):
        self.started += 1

    async def stop(self):
        self.stopped += 1


@pytest.fixture
def stream(monkeypatch):
    Pipeline.made = []
    ghost_sight.reset_for_tests()
    settings = {"first": frame(1, 100.0), "failure": None}
    monkeypatch.setattr(ghost_sight, "_pipeline_for",
                        lambda display_id: Pipeline(display_id, first=settings["first"], failure=settings["failure"]))
    monkeypatch.setattr(ghost_sight, "_bounds", lambda: ghost_sight._Bounds(first_frame_s=0.2, first_pause_s=0.02,
                                                                         linger_s=0.0))
    yield settings
    ghost_sight.reset_for_tests()


# -- the frame source: one stream, never the user's screen ------------------------------------------------

def test_a_stream_of_a_particular_display_never_falls_back_to_the_main_display(monkeypatch):
    from backend.vision.realtime.frame_pipeline import FramePipeline

    captured_main: List[int] = []

    async def shm_fails(self):
        raise RuntimeError("SCK thread did not start")

    async def main_display(self):
        captured_main.append(1)
    monkeypatch.setattr(FramePipeline, "_shm_capture_loop", shm_fails)
    monkeypatch.setattr(FramePipeline, "_coregraphics_capture_loop", main_display)
    monkeypatch.setenv("VISION_CAPTURE_BACKEND", "auto")
    ghost = FramePipeline(use_sck=False, display_id=21)
    with pytest.raises(RuntimeError):
        asyncio.run(ghost._sck_capture_loop())
    assert captured_main == [] and "did not start" in ghost.failure
    monkeypatch.setenv("VISION_CAPTURE_BACKEND", "coregraphics")
    with pytest.raises(RuntimeError, match="cannot capture display 21"):
        asyncio.run(FramePipeline(use_sck=False, display_id=21)._sck_capture_loop())
    monkeypatch.setenv("VISION_CAPTURE_BACKEND", "auto")
    asyncio.run(FramePipeline(use_sck=False)._sck_capture_loop())       # the main display keeps its fallback
    assert captured_main == [1]


def test_readers_share_one_stream_of_the_ghost_display_and_the_last_lets_it_go(stream):
    async def go():
        async with ghost_sight.watching(GHOST) as a:
            async with ghost_sight.watching(GHOST) as b:
                assert a._shared is b._shared
        await asyncio.sleep(0.05)                                       # the linger (0 s) runs out
    asyncio.run(go())
    assert len(Pipeline.made) == 1 and Pipeline.made[0].display_id == 21
    assert Pipeline.made[0].started == 1 and Pipeline.made[0].stopped == 1


def test_a_display_that_cannot_be_seen_is_said_so(stream):
    stream.update(first=None, failure="the SCK shared-memory bridge failed")

    async def go():
        async with ghost_sight.watching(GHOST):
            pass
    with pytest.raises(ghost_sight.SightUnavailable, match="bridge failed"):
        asyncio.run(go())
    with pytest.raises(ghost_sight.SightUnavailable, match="not there"):
        asyncio.run(_watch_none())


async def _watch_none():
    async with ghost_sight.watching(None):
        pass


def test_a_picture_after_an_action_is_the_first_frame_captured_after_it(stream):
    async def go():
        async with ghost_sight.watching(GHOST) as eyes:
            pipeline = eyes._shared.pipeline

            async def later():
                await asyncio.sleep(0.02)
                pipeline.latest_frame = frame(2, 200.0)
            asyncio.ensure_future(later())
            fresh = await eyes.look(after=150.0, budget_s=1.0)
            stale = await eyes.look(after=300.0, budget_s=0.05)        # nothing changed since
            return fresh, stale
    fresh, stale = asyncio.run(go())
    assert fresh.changed and fresh.at == 200.0 and fresh.captured == (1920, 1080)
    assert not stale.changed and stale.at == 200.0                      # "nothing changed" is the answer
    assert max(fresh.sent) <= 1536 and fresh.jpeg_b64


# -- the sight agent's screen on JARVIS's display ---------------------------------------------------------

class Worker:
    def __init__(self, *, fronts=(USER_APP,), state=None, focused_secure=False) -> None:
        self.fronts, self.sent = list(fronts), []
        self.state = state or {"ok": True, "typing_is_safe": True, "screen_locked": False, "idle_s": 30.0}
        self.focused_secure = focused_secure

    async def request(self, cmd, *, timeout=None):
        self.sent.append(dict(cmd))
        if cmd["cmd"] == "input_state":
            front = self.fronts.pop(0) if len(self.fronts) > 1 else self.fronts[0]
            return {**self.state, "front_pid": front}
        if cmd["cmd"] == "ax_view":
            return {"ok": True, "elements": [{"id": "e1", "kind": "secure text field", "focused": True,
                                              "secure": True}] if self.focused_secure else []}
        if cmd["cmd"] == "pid_click":
            return {"ok": True, "window_id": 3021, "route": "skylight"}
        if cmd["cmd"] == "ax_front":
            return {"ok": True, "front": True}
        return {"ok": True}

    def of(self, name):
        return [c for c in self.sent if c["cmd"] == name]


class Eyes:
    geometry = GHOST

    def __init__(self) -> None:
        self.asked: List[Dict[str, Any]] = []

    async def look(self, *, after=None, budget_s=None):
        self.asked.append({"after": after, "budget_s": budget_s})
        return ghost_sight.Sight("QUJD", (1536, 864), (1920, 1080), 1.0, True)


@pytest.fixture
def said(monkeypatch):
    lines: List[str] = []

    async def say(text):
        lines.append(text)
    monkeypatch.setattr(ghost_mode, "say", say)
    return lines


def screen(worker, eyes=None):
    s = GhostScreen("Canvas", WORKSPACE, eyes or Eyes(), worker)
    asyncio.run(s.prepare(1.0))
    return s


def test_nothing_is_activated_and_the_picture_is_jarviss_display(said):
    worker, eyes = Worker(), Eyes()
    s = screen(worker, eyes)
    assert [c["cmd"] for c in worker.sent] == ["input_state"] and s.user_front == USER_APP
    assert asyncio.run(s.look(1.0)) == "QUJD" and eyes.asked == [{"after": None, "budget_s": None}]


def test_a_position_maps_through_the_capture_onto_jarviss_display_and_is_refused_off_it(said):
    s = screen(Worker())
    asyncio.run(s.look(1.0))
    on = s.to_point({"x": 500, "y": 500}, 1000)                         # the model's 0-1000 grid
    assert (on["x"], on["y"]) == (1440 + 960, 540) and "outside" not in on
    s._sight = ghost_sight.Sight("x", (100, 100), (0, 0), 1.0, True)    # a capture with no pixels
    assert "outside" in s.to_point({"x": 1, "y": 1}, None)


def leased(coro):
    """*coro* run as the screen's actor (a click requires the lease: ghost_mode.gated_click)."""
    from backend.core import screen_lease

    async def go():
        async with screen_lease.acting("the test"):
            return await coro
    return asyncio.run(go())


def test_a_click_is_posted_to_the_app_at_the_mapped_point(said):
    worker = Worker()
    s = screen(worker)
    asyncio.run(s.look(1.0))
    acted = leased(s.click(s.to_point({"x": 500, "y": 500}, 1000)))
    sent = worker.of("pid_click")[0]
    assert acted.ok and sent["point"] == [2400, 540] and sent["pid"] == WORKSPACE.pid and not said
    out = leased(s.click({"x": 1, "y": 1, "outside": "off the display"}))
    assert not out.ok and len(worker.of("pid_click")) == 1               # never clicked off JARVIS's display


def test_a_busy_user_is_not_waited_for_the_cursor_is_not_used(said):
    worker = Worker(state={"ok": True, "typing_is_safe": True, "screen_locked": False, "idle_s": 0.3})
    s = screen(worker)
    assert leased(s.click({"x": 2400, "y": 540})).ok and len(worker.of("pid_click")) == 1 and not said


def test_keys_and_typing_go_to_the_apps_process_and_never_into_a_password_field(said):
    worker = Worker()
    s = screen(worker)
    assert asyncio.run(s.type("milk")).ok and asyncio.run(s.key("cmd+n")).ok
    assert worker.of("type_unicode") == [{"cmd": "type_unicode", "text": "milk", "pid": 812}]
    assert worker.of("key") == [{"cmd": "key", "name": "n", "modifiers": ["cmd"], "pid": 812}]
    guarded = Worker(focused_secure=True)
    out = asyncio.run(screen(guarded).type("hunter2"))
    assert not out.ok and "password field" in out.why and guarded.of("type_unicode") == []
    unsafe = Worker(state={"ok": True, "typing_is_safe": False, "why_not": "the screen is locked"})
    out = asyncio.run(screen(unsafe).type("milk"))
    assert not out.ok and "locked" in out.why and unsafe.of("type_unicode") == []


def test_scrolling_is_refused_on_jarviss_display(said):
    worker = Worker()
    out = asyncio.run(screen(worker).scroll("down", 3))
    assert not out.ok and "move your cursor" in out.why and len(worker.sent) == 1   # only prepare's reading


def test_after_an_action_the_users_front_is_kept_and_the_next_look_waits_for_a_new_frame(said):
    # prepare, the keystroke check, then the reading after the key: the app took the front
    worker, eyes = Worker(fronts=(USER_APP, USER_APP, 812)), Eyes()
    s = screen(worker, eyes)
    acted = asyncio.run(s.key("return"))
    assert acted.ok and "given back" in acted.why
    assert {"cmd": "ax_front", "pid": USER_APP, "bring": True} in worker.sent
    asyncio.run(s.look(1.5))
    assert eyes.asked[-1]["after"] is not None and eyes.asked[-1]["budget_s"] == 1.5


# -- the agent: the screen is chosen by where the app's window is ---------------------------------------------

def test_the_agent_works_by_sight_on_jarviss_display_without_activating_or_capturing_the_users_screen(
        monkeypatch, stream, said):
    from backend.ghost_hands import silent_actuator
    from backend.neural_mesh.agents import native_app_control_agent as nac

    worker = Worker()
    monkeypatch.setattr(silent_actuator.SilentActuator, "get_instance", classmethod(lambda cls: worker))

    async def workspace_for(actuator, app, *, require=False):
        return WORKSPACE
    monkeypatch.setattr(ghost_mode, "workspace_for", workspace_for)
    agent = nac.NativeAppControlAgent.__new__(nac.NativeAppControlAgent)
    agent._app_inventory_service = None

    async def never(*a, **k):
        raise AssertionError("the user's screen was used")
    monkeypatch.setattr(agent, "_activate_app", never, raising=False)
    monkeypatch.setattr(agent, "_take_screenshot", never, raising=False)

    async def plan(goal, app):
        return ["click the canvas"], False
    decisions = iter([{"action_type": "click", "detail": {"x": 500, "y": 500}, "message": "clicking",
                       "coordinate_grid": 1000},
                      {"done": True, "message": "done", "detail": {}}])

    async def ask(*a, **k):
        return next(decisions)

    async def remember(*a, **k):
        return None
    monkeypatch.setattr(agent, "_decompose_goal", plan, raising=False)
    monkeypatch.setattr(agent, "_ask_jprime_for_action", ask, raising=False)
    monkeypatch.setattr(agent, "_remember_plan", remember, raising=False)
    monkeypatch.setenv("JARVIS_NATIVE_CONTROL_STEP_DELAY", "0.05")
    # The leased entry: a click on JARVIS's display needs the screen lease it holds.
    out = asyncio.run(agent._interact_with_app({"app_name": "Canvas", "goal": "click the canvas"}))
    assert out["success"] is True
    assert worker.of("pid_click")[0]["point"] == [2400, 540]             # on JARVIS's display, mapped
    assert Pipeline.made and Pipeline.made[0].display_id == 21


def test_a_refused_action_is_said_back_to_the_model():
    import inspect

    from backend.neural_mesh.agents import native_app_control_agent as nac
    src = inspect.getsource(nac.NativeAppControlAgent._steps)                 # _run_steps' loop, stoppable (L6)
    assert 'actions_taken[-1]["worked"] = False' in src and "not done: {acted.why}" in src
    assert "asyncio.sleep(step_delay)" not in src                        # the screen settles: on evidence there
