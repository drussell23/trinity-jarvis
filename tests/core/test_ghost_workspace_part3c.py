"""Ghost Workspace, Part 3c: "watch X for Y" on JARVIS's display -- free eyes first, paid eyes only when they must.

The watcher rebuilt on the workspace's parts: placement with the consent the
command gives by naming the app, the one stream of JARVIS's display, local
memory of what was watched. Detection climbs a cost ladder -- nothing
changed (no work), a frame already judged (memory), local OCR (free), a paid
LOOK by the cheapest seeing model -- and an acting watch needs two
independent signals to agree. It learns per app whether OCR can be trusted.
Vision roles reach the Mind: LOOK for reading/judging, LOCATE for where to
click (measured 2026-11-15).

Every test fakes placement, the stream, OCR, the model and memory.
"""
from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import inspect
import types
from typing import Any, Dict, List, Optional

import numpy as np
import pytest

from tests.support.vision_brain_policy import vision_on_the_mind  # noqa: F401 -- the fixture

from backend.core import ghost_geometry, ghost_mode, ghost_placement, ghost_sight, ghost_watch as gw
from backend.core import ghost_watch_ladder as ladder
from backend.vision import local_vision_client as lvc

GHOST = ghost_geometry.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(1440, 0, 1920, 1080),
                                     visible=(1440, 0, 1920, 1080), scale=1.0)
WINDOW = (1700, 100, 900, 700)
WORKSPACE = ghost_mode.Workspace(True, pid=812, window="Builds", frame=WINDOW, geometry=GHOST)


def screen(value: int) -> np.ndarray:
    return np.full((1080, 1920, 3), value, dtype=np.uint8)


class Eyes:
    """The stream: *frames* in turn (None = nothing changed), then nothing changes."""

    geometry = GHOST

    def __init__(self, frames: List[Optional[int]]) -> None:
        self.frames, self.t, self.seq = list(frames), 0.0, 0
        self.settles = True

    async def look(self, *, after=None, budget_s=None, encode=True):
        value = self.frames.pop(0) if self.frames else None
        if value is None and after is not None:
            await asyncio.sleep(0)
            return ghost_sight.Sight("", (10, 10), (1920, 1080), self.t, False, screen(0), self.seq, 1)
        self.t += 1.0
        self.seq += 1
        self.shown = screen(value if value is not None else 0)
        return ghost_sight.Sight("", (10, 10), (1920, 1080), self.t, True, self.shown, self.seq, 1)

    async def to_send(self, rect):
        x, y, w, h = (int(v) for v in rect)
        return self.shown[y:y + h, x - GHOST.frame[0]:x - GHOST.frame[0] + w]

    def mark(self):
        return (1, self.seq)

    async def settled(self, at, *, quiet_s, first_ask_s):
        return self.settles


class Shown:
    """Eyes whose windows may all be shown to a model."""

    async def to_send(self, rect):
        return b"as shown"


class Detector:
    """OCR: *hits* frame values whose window shows the text."""

    def __init__(self, hits=(), confidence=0.95) -> None:
        self.hits, self.confidence, self.reads = set(hits), confidence, 0

    async def detect_text(self, pixels, target, fuzzy=True):
        self.reads += 1
        hit = int(pixels[0, 0, 0]) in self.hits
        return types.SimpleNamespace(detected=hit, confidence=self.confidence if hit else 0.0,
                                     text_found=target if hit else "")


class Client:
    """The vision model: *seen* frame values it says show the condition."""

    def __init__(self, seen=(), *, unreadable=False) -> None:
        self.seen, self.unreadable, self.asked = set(seen), unreadable, []

    async def describe(self, pixels, prompt, *, max_tokens=300, priority=None, role=None):
        self.asked.append(role)
        if self.unreadable:
            return lvc.VisionAnswer(ok=True, text="hmm", model="Qwen/Qwen3.6-35B-A3B-FP8")
        shown = int(pixels[0, 0, 0]) in self.seen
        return lvc.VisionAnswer(ok=True, text=f'{{"seen": {str(shown).lower()}, "evidence": "the bar"}}',
                                model="Qwen/Qwen3.6-35B-A3B-FP8", role=role,
                                usage={"prompt_tokens": 40, "completion_tokens": 20})


class Worker:
    view = {"ok": True, "truncated": False, "elements": [{"id": "e1", "label": "Builds", "kind": "button"}]}

    async def request(self, cmd, *, timeout=None):
        if cmd["cmd"] == "ax_window":
            return {"ok": True, "pid": 812, "frame": list(WINDOW)}
        if cmd["cmd"] == "ax_view":
            return self.view
        return {"ok": True}


#: The policy's ghost_watch, as the tests run it (quick, and looks never wait on an interval).
POLICY = ladder.Settings(max_s=5, idle_s=30, text_words=4, ocr_confidence=0.8, memo_max=256, settle_quiet_s=0.05,
                         settle_first_ask_s=0.01, ax_timeout_s=1.0, looks_per_watch=60, look_interval_s=0.0,
                         look_interval_max_s=0.0, budget_window_s=600, budget_looks=1000, promote_after=2,
                         stale_after_s=1209600)


@pytest.fixture(autouse=True)
def ladder_stand_ins(monkeypatch, tmp_path):
    """Every watch here: secure entry off, the app named, the test policy, a fresh shared memo and budget."""
    monkeypatch.setattr(gw, "_secure_input", lambda: types.SimpleNamespace(enabled=False))
    monkeypatch.setattr(gw, "_bundle_of", lambda pid: "com.apple.terminal")
    monkeypatch.setattr(gw, "_state_path", lambda: tmp_path / "learned.json")
    monkeypatch.setattr(ladder, "settings", lambda: POLICY)
    monkeypatch.setattr(gw, "_JUDGED", gw._Memo())
    ladder.reset_for_tests()


VIEW = {"ok": True, "truncated": False, "elements": []}


@pytest.fixture
def world(monkeypatch, tmp_path):
    state = types.SimpleNamespace(said=[], remembered=[], placed=[], paid=True, eyes=None,
                                  placement=ghost_placement.Placement(ghost_placement.PLACED, "Terminal", "placed"))

    async def to_ghost(app, *, consent=None, **k):
        state.placed.append(consent)
        return state.placement

    async def workspace_for(actuator, app, *, require=False):
        return WORKSPACE

    @contextlib.asynccontextmanager
    async def watching(geometry):
        yield state.eyes

    async def say(text):
        state.said.append(text)
    memory = types.SimpleNamespace(record_turn=lambda req, reply, acts=None: state.remembered.append((req, reply, acts)))
    from backend.core import voice_memory
    monkeypatch.setattr(ghost_placement, "to_ghost", to_ghost)
    monkeypatch.setattr(ghost_mode, "workspace_for", workspace_for)
    monkeypatch.setattr(ghost_sight, "watching", watching)
    monkeypatch.setattr(ghost_mode, "say", say)
    monkeypatch.setattr(voice_memory, "get_voice_memory", lambda: memory)
    monkeypatch.setattr(gw, "_paid_looks_allowed", lambda: state.paid)
    monkeypatch.setattr(gw, "_price", lambda answer: 0.00002)
    state.policy = POLICY
    monkeypatch.setattr(ladder, "settings", lambda: state.policy)
    return state


def run(world, frames, condition, *, detector=None, client=None, acts=False, learned=None):
    world.eyes = Eyes(frames)
    detector, client = detector or Detector(), client or Client()
    out = asyncio.run(gw.watch("Terminal", condition, acts=acts, actuator=Worker(), client=client,
                               detector=detector, learned=learned or gw.Learned()))
    return out, detector, client


# -- what a condition is ---------------------------------------------------------------------------------

# (Which rungs a condition climbs -- no word list -- is tests/core/test_ghost_watch_ladder.py.)


# -- the cost ladder ---------------------------------------------------------------------------------------

def test_text_ocr_can_read_is_seen_for_free(world):
    out, detector, client = run(world, [1, 2, 7], "'build passed'", detector=Detector(hits={7}))
    assert out.ended == gw.SEEN and out.looks == 0 and client.asked == [] and out.cost_usd == 0.0
    assert world.placed == [ghost_placement.NAMED]                     # the command named the app: consent
    assert any("is showing" in s for s in world.said)
    assert gw.Learned().counts("Terminal")["ocr_settled"] == 1


def test_nothing_changed_costs_nothing(world, monkeypatch):
    world.policy = dataclasses.replace(POLICY, max_s=0.2)
    out, detector, client = run(world, [1, None, None, None], "'build passed'")
    assert out.ended == gw.LIMIT and out.frames == 1 and detector.reads == 1 and client.asked == []


def test_a_visual_condition_is_judged_by_the_cheapest_seeing_model(world):
    out, detector, client = run(world, [1, 2, 3], "the progress bar is full", client=Client(seen={3}))
    assert out.ended == gw.SEEN and detector.reads == 0                # not text: no OCR
    assert client.asked == [lvc.LOOK] * 3 and out.looks == 3 and out.cost_usd == pytest.approx(0.00006)
    assert out.evidence and out.evidence[0].startswith("look")


def test_where_ocr_reads_the_app_its_no_is_trusted_and_no_look_is_bought(world, monkeypatch):
    world.policy = dataclasses.replace(world.policy, max_s=0.3)
    out, _, client = run(world, [1, 2, 3], "'build passed'")
    assert out.ended == gw.LIMIT and client.asked == []


def test_where_ocr_missed_what_a_look_then_found_the_app_is_looked_at_and_that_is_learned(world):
    learned = gw.Learned()
    learned.note("Terminal", "ocr_missed")                             # an app OCR misses in
    out, _, client = run(world, [1, 5], "'build passed'", client=Client(seen={5}), learned=learned)
    assert out.ended == gw.SEEN and client.asked == [lvc.LOOK, lvc.LOOK]
    assert gw.Learned().counts("Terminal")["ocr_missed"] == 2


def test_a_window_already_judged_is_not_judged_again(world, monkeypatch):
    world.policy = dataclasses.replace(world.policy, max_s=0.3)
    out, _, client = run(world, [4, 4, 4], "the progress bar is full", client=Client(seen=()))
    assert client.asked == [lvc.LOOK] and out.frames == 3               # the same window: answered from memory


def test_looks_are_capped_per_watch(world, monkeypatch):
    world.policy = dataclasses.replace(POLICY, looks_per_watch=2)
    world.policy = dataclasses.replace(world.policy, max_s=0.3)
    out, _, client = run(world, [1, 2, 3, 4, 5], "the progress bar is full", client=Client(seen=()))
    assert len(client.asked) == 2 and out.looks == 2


def test_an_unreadable_answer_is_no_evidence(world, monkeypatch):
    world.policy = dataclasses.replace(world.policy, max_s=0.3)
    out, _, _ = run(world, [1, 2], "the progress bar is full", client=Client(unreadable=True))
    assert out.ended == gw.LIMIT


# -- models that complement each other: agreement before acting ----------------------------------------------

def test_an_acting_watch_needs_ocr_and_a_look_to_agree(world):
    out, _, client = run(world, [7], "'build passed'", detector=Detector(hits={7}), client=Client(seen={7}), acts=True)
    assert out.ended == gw.SEEN and client.asked == [lvc.LOOK]
    assert {e.split(":")[0] for e in out.evidence} == {"ocr", "look"}


def test_when_the_look_disagrees_the_acting_watch_does_not_fire(world, monkeypatch):
    world.policy = dataclasses.replace(world.policy, max_s=0.3)
    out, _, _ = run(world, [7], "'build passed'", detector=Detector(hits={7}), client=Client(seen=()), acts=True)
    assert out.ended == gw.LIMIT


def test_with_the_paid_lane_off_it_watches_on_ocr_alone_and_acts_on_two_frames(world):
    world.paid = False
    out, _, client = run(world, [7, 8], "'build passed'", detector=Detector(hits={7, 8}), acts=True)
    assert out.ended == gw.SEEN and client.asked == [] and out.looks == 0
    world.paid = False
    out, _, client = run(world, [1, 2], "the progress bar is full")
    assert client.asked == []                                            # nothing paid, ever


# -- the watch's life -------------------------------------------------------------------------------------------

def test_a_window_that_cannot_be_placed_is_not_watched(world):
    world.placement = ghost_placement.Placement(ghost_placement.REFUSED, "Terminal", "JARVIS's own display is not there")
    out, detector, _ = run(world, [1], "'x'")
    assert out.ended == gw.REFUSED and detector.reads == 0 and "couldn't put Terminal" in out.summary


def test_what_was_watched_is_remembered(world):
    run(world, [7], "'build passed'", detector=Detector(hits={7}))
    request, reply, acts = world.remembered[-1]
    assert request == "watch Terminal for 'build passed'" and acts[0]["capability"] == "ghost_watch"
    assert acts[0]["ended"] == gw.SEEN


def test_a_running_watch_can_be_stopped(world):
    world.eyes = Eyes([1] + [None] * 1000)

    async def go():
        running = gw.start("Terminal", "'never'", actuator=Worker(), client=Client(), detector=Detector(),
                           announce=False)
        await asyncio.sleep(0.01)
        assert [r.app for r in gw.running()] == ["Terminal"]
        assert gw.stop_watching("terminal") == ["Terminal"]
        return await running.task
    out = asyncio.run(go())
    assert out.ended == gw.STOPPED and gw.running() == []


# -- the voice command and the vision roles ----------------------------------------------------------------------

def test_watch_x_for_y_is_asked_of_the_one_watch_path(monkeypatch):
    """The voice command asks ghost_watch.begin -- the one way a watch begins
    (the display attached when it is not, the policy's limit) -- with what it
    parsed, and says what begin said."""
    from backend.core import ghost_watch
    from backend.voice import intelligent_command_handler as ich

    asked = []

    async def begin(app, condition, **kw):
        asked.append((app, condition, kw))
        return ghost_watch.Begun(ghost_watch.WATCHING, "Watching Terminal.")
    monkeypatch.setattr(ghost_watch, "begin", begin)
    handler = ich.IntelligentCommandHandler.__new__(ich.IntelligentCommandHandler)
    said = asyncio.run(handler._execute_surveillance_command(
        {"app_name": "Terminal", "trigger_text": "done", "all_spaces": True, "max_duration": 90}))
    assert said == "Watching Terminal."
    assert asked == [("Terminal", "done", {"all_windows": True, "max_s": 90})]


@pytest.mark.asyncio
async def test_watch_all_windows_tiles_and_watches_multiple_windows_independently(monkeypatch, tmp_path):
    import types
    import numpy as np
    from backend.core import desktop_truth as dt, desktop_watch as dw, ghost_geometry, ghost_sight, ghost_watch
    from backend.ghost_hands.silent_actuator import SilentActuator
    from backend.vision import ghost_persistence_manager as gpm

    geom = ghost_geometry.GhostGeometry(
        display_id=2, name="JARVIS GHOST", frame=(1920, 0, 1920, 1080),
        visible=(1920, 0, 1920, 1080), scale=1.0,
    )
    user_disp = {"id": 1, "index": 1, "name": "Built-in Retina Display", "main": True,
                 "frame": [0, 0, 1920, 1080], "visible": [0, 25, 1920, 1055]}
    ghost_disp = {"id": 2, "index": 2, "name": "JARVIS GHOST", "main": False,
                  "frame": [1920, 0, 1920, 1080], "visible": [1920, 0, 1920, 1080],
                  "space_ids": [3]}

    win_frames = {
        201: [100, 100, 700, 500],
        202: [200, 150, 700, 500],
    }

    class FakeActuator:
        async def request(self, cmd):
            op = cmd.get("cmd")
            if op == "ax_window":
                if cmd.get("all"):
                    return {"ok": True, "pid": 42, "windows": [
                        {"ok": True, "pid": 42, "window": "Window 1", "window_id": 201, "frame": list(win_frames[201])},
                        {"ok": True, "pid": 42, "window": "Window 2", "window_id": 202, "frame": list(win_frames[202])},
                    ]}
                wid = cmd.get("window_id") or 201
                return {"ok": True, "pid": 42, "window": "Notes", "window_id": wid, "frame": list(win_frames[wid])}
            if op == "ax_place":
                wid = cmd.get("window_id")
                frame = [int(v) for v in cmd["frame"]]
                if wid in win_frames:
                    win_frames[wid] = frame
                return {"ok": True, "frame": frame}
            if op == "ax_front":
                return {"ok": True}
            if op == "ax_view":
                return VIEW
            return {"ok": False}

    actuator = FakeActuator()

    class FakeWatch:
        live = True
        state = dw.DesktopState(
            displays=(user_disp, ghost_disp), app="Cursor", pid=99,
            window="editor.py", frame=(10, 40, 1200, 800),
            running=({"app": "Notes", "pid": 42},),
        )

        def subscribe(self, callback):
            return lambda: None

        async def watch_app(self, pid):
            return True

        async def unwatch_app(self, pid):
            return True

    class FakeManager:
        async def get_window_state(self, window_id):
            return None

        async def record_teleportation(self, **kwargs):
            return True

        async def confirm_teleport(self, window_id):
            return True

        async def get_all_window_states(self):
            return {}

    async def fake_truth():
        return dt.DesktopTruth(
            displays=(
                dt.Display(id=1, name="Built-in Retina Display", frame=(0, 0, 1920, 1080),
                           visible=(0, 25, 1920, 1055), scale=1.0, main=True, is_ghost=False, spaces=(1,)),
                dt.Display(id=2, name="JARVIS GHOST", frame=(1920, 0, 1920, 1080),
                           visible=(1920, 0, 1920, 1080), scale=1.0, main=False, is_ghost=True, spaces=(3,)),
            ),
            windows=(
                dt.Window(id=201, app="Notes", title="Window 1", space=1,
                          display_id=2 if win_frames[201][0] >= 1920 else 1, reachable=True, minimized=False),
                dt.Window(id=202, app="Notes", title="Window 2", space=1,
                          display_id=2 if win_frames[202][0] >= 1920 else 1, reachable=True, minimized=False),
            ),
        )

    async def fake_yabai(*args, **kwargs):
        if args[:2] == ("query", "--windows"):
            return dt.YabaiReply(status=dt.OK, data={"is-floating": True, "display": 1, "space": 1, "is-visible": True})
        return dt.YabaiReply(status=dt.OK, data={})

    canvas = np.zeros((1080, 1920, 3), dtype=np.uint8)
    # Paint bright marker in right half (window 2's tile) and leave left half black
    canvas[:, 960:] = 200

    class FakeEyes(Shown):
        def __init__(self, g):
            self.geometry = g
            self._n = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def look(self, *, after=None, budget_s=None, encode=True):
            self._n += 1
            return ghost_sight.Sight(
                jpeg_b64="", sent=(1920, 1080), captured=(1920, 1080),
                at=float(self._n), changed=True, pixels=canvas, seq=self._n, generation=1,
            )

        def mark(self):
            return (1, self._n)

        async def settled(self, at, *, quiet_s, first_ask_s):
            return True

    class FakeDetector:
        async def detect_text(self, pixels, target_text=None, fuzzy=True):
            # Only window 2 (right tile) has pixel intensity > 100
            matched = bool(pixels.size and pixels.mean() > 100)
            return types.SimpleNamespace(
                detected=matched, confidence=0.95 if matched else 0.0,
                text_found="Build passed" if matched else "",
            )

    monkeypatch.setattr(SilentActuator, "get_instance", lambda: actuator)
    monkeypatch.setattr(dw, "get_desktop_watch", lambda: FakeWatch())
    monkeypatch.setattr(dt, "bounded_truth", fake_truth)
    monkeypatch.setattr(dt, "yabai_ask", fake_yabai)
    monkeypatch.setattr(gpm, "get_persistence_manager", lambda: FakeManager())
    monkeypatch.setattr(ghost_geometry, "current", lambda: _async_val(geom))
    monkeypatch.setattr(ghost_sight, "watching", lambda g: FakeEyes(g))
    # Tiling and judging each window apart, on the free rungs: no look is part of it.
    monkeypatch.setattr(ghost_watch, "_paid_looks_allowed", lambda: False)

    from backend.core import ghost_mode
    monkeypatch.setattr(ghost_mode, "say", lambda *a, **k: _async_val(None))

    out = await ghost_watch.watch(
        "Notes", "Build passed", all_windows=True, actuator=actuator,
        detector=FakeDetector(), client=object(),
        learned=ghost_watch.Learned(tmp_path / "learned.json"), announce=False,
    )
    assert out.ended == ghost_watch.SEEN
    assert out.windows_watched == 2
    assert out.window_id == 202
    assert win_frames[201][0] != win_frames[202][0]


@pytest.mark.asyncio
async def test_watch_with_act_goal_requires_two_signals_and_runs_act_on_ghost(monkeypatch, tmp_path):
    import types
    import numpy as np
    from backend.core import ghost_geometry, ghost_mode, ghost_placement, ghost_sight, ghost_task, ghost_watch

    geom = ghost_geometry.GhostGeometry(
        display_id=2, name="JARVIS GHOST", frame=(1920, 0, 1920, 1080),
        visible=(1920, 0, 1920, 1080), scale=1.0,
    )

    class FakeActuator:
        async def request(self, cmd):
            if cmd.get("cmd") == "ax_window":
                return {"ok": True, "pid": 77, "window": "Panel", "window_id": 303, "frame": [1920, 0, 800, 600]}
            if cmd.get("cmd") == "ax_view":
                return VIEW
            return {"ok": True}

    monkeypatch.setattr(
        ghost_placement, "to_ghost",
        lambda *a, **k: _async_val(ghost_placement.Placement(
            ghost_placement.ALREADY, "Notes", "on ghost", pid=77, window_id=303, frame=[1920, 0, 800, 600],
        )),
    )
    monkeypatch.setattr(
        ghost_mode, "workspace_for",
        lambda *a, **k: _async_val(ghost_mode.Workspace(
            True, pid=77, frame=(1920, 0, 800, 600), geometry=geom,
        )),
    )
    monkeypatch.setattr(ghost_mode, "say", lambda *a, **k: _async_val(None))
    monkeypatch.setattr(ghost_watch, "_paid_looks_allowed", lambda: True)

    frame_arr = np.zeros((1080, 1920, 3), dtype=np.uint8)

    class FakeEyes(Shown):
        def __init__(self, g):
            self.geometry = g
            self._n = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def look(self, *, after=None, budget_s=None, encode=True):
            self._n += 1
            px = np.full((1080, 1920, 3), min(255, self._n * 20), dtype=np.uint8)
            return ghost_sight.Sight(
                jpeg_b64="", sent=(1920, 1080), captured=(1920, 1080),
                at=float(self._n), changed=True, pixels=px, seq=self._n, generation=1,
            )

        def mark(self):
            return (1, self._n)

        async def settled(self, at, *, quiet_s, first_ask_s):
            return True

    monkeypatch.setattr(ghost_sight, "watching", lambda g: FakeEyes(g))

    class FakeDetector:
        async def detect_text(self, pixels, target_text=None, fuzzy=True):
            return types.SimpleNamespace(detected=True, confidence=0.95, text_found="Ready")

    looks_count = 0

    class FakeClient:
        async def describe(self, *a, **k):
            nonlocal looks_count
            looks_count += 1
            # First frame: OCR agrees, vision disagrees -> must NOT act. Second frame: both agree.
            seen = looks_count > 1
            return types.SimpleNamespace(
                ok=True,
                text=f'{{"seen": {"true" if seen else "false"}, "evidence": "button"}}',
                model="test-vision",
                usage={},
            )

    acted_calls = []

    async def fake_act_on_ghost(app, goal, **kwargs):
        acted_calls.append((app, goal))
        return ghost_task.TaskOutcome(ghost_task.DONE, app, goal, "Clicked Continue.")

    monkeypatch.setattr(ghost_task, "act_on_ghost", fake_act_on_ghost)

    out = await ghost_watch.watch(
        "Notes", "Ready", act_goal="click Continue", actuator=FakeActuator(),
        detector=FakeDetector(), client=FakeClient(),
        learned=ghost_watch.Learned(tmp_path / "learned.json"), announce=False,
        max_s=2.0,
    )
    assert out.ended == ghost_watch.SEEN
    assert out.frames == 2
    assert acted_calls == [("Notes", "click Continue")]
    assert out.acted == "Clicked Continue."


async def _async_val(val):
    return val


@pytest.mark.parametrize("answer,where", [({"x": 10, "y": 20}, (10.0, 20.0)), ({"point_2d": [749, 156]}, (749.0, 156.0)),
                                          ({"bbox_2d": [0, 0, 100, 50]}, (50.0, 25.0)),
                                          ([{"point_2d": [1, 2]}], (1.0, 2.0)), ({"label": "x"}, None)])
def test_a_position_is_read_in_whatever_shape_the_model_gives(answer, where):
    assert lvc.position_of(answer) == where


@pytest.mark.usefixtures("vision_on_the_mind")   # J-Prime's path
def test_a_role_travels_to_the_mind_and_the_answer_says_who_served(monkeypatch):
    sent: Dict[str, Any] = {}

    class Response:
        status = 200

        async def json(self):
            return {"model": "Qwen/Qwen3.8-27B-FP8", "usage": {"prompt_tokens": 900, "completion_tokens": 17},
                    "choices": [{"message": {"content": '{"x": 750, "y": 160}'}}],
                    "x_jarvis_routing": {"vision": True, "coordinate_grid": 1000, "vision_role": "locate"}}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

    class Session:
        def __init__(self, *a, **k):
            pass

        def post(self, url, json=None, headers=None):
            sent.update(json)
            return Response()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False
    import aiohttp
    monkeypatch.setattr(aiohttp, "ClientSession", Session)
    client = lvc.LocalVisionClient(base_url="http://127.0.0.1:9/v1", model="jarvis-prime")
    answer = asyncio.run(client.chat([{"role": "user", "content": "x"}], role=lvc.LOCATE))
    assert sent["metadata"] == {lvc.ROLE_KEY: lvc.LOCATE}
    assert (answer.role, answer.grid, answer.model) == ("locate", 1000, "Qwen/Qwen3.8-27B-FP8")
    assert answer.usage["prompt_tokens"] == 900


def test_work_by_sight_locates_and_the_screen_question_looks():
    from backend.core import look_and_act
    from backend.vision import screen_question as sq
    assert "role=LOCATE" in inspect.getsource(look_and_act._ask_mind)
    assert "role=LOOK" in inspect.getsource(sq)
