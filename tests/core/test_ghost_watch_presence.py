"""A ghost watch whose window cannot be seen pauses; one whose window is gone ends.

Minimised, its app hidden, or moved to another Space, the watched window has
no picture: the watch says so ONCE, reads no frame (no OCR, no paid look),
and resumes on the desktop's word that it is back. Closed, or its app quit:
the watch ends CLOSED. A blank crop only PROMPTS the question; a window that
is truly empty is still judged. No evidence keeps it watching.

Every test fakes placement, the stream, the worker (ax_window, app_state),
the window server, the desktop watch, OCR, the model and memory.
"""
from __future__ import annotations

import asyncio
import contextlib
import types
from typing import Any, Callable, List, Optional

import numpy as np
import pytest

from backend.core import desktop_watch as dw
from backend.core import ghost_geometry, ghost_mode, ghost_placement, ghost_sight, ghost_watch as gw
from backend.core import ghost_watch_ladder as ladder
from backend.core import window_presence as wp
from backend.vision import local_vision_client as lvc

GHOST = ghost_geometry.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(1440, 0, 1920, 1080),
                                     visible=(1440, 0, 1920, 1080), scale=1.0)
WINDOW = (1700, 100, 900, 700)
WORKSPACE = ghost_mode.Workspace(True, pid=812, window="Builds", frame=WINDOW, geometry=GHOST)


def screen(value: int, *, flat=False) -> np.ndarray:
    pixels = np.full((1080, 1920, 3), value, dtype=np.uint8)
    if not flat:
        pixels[:, :, 1] = (np.arange(pixels.shape[1]) % 251).astype(np.uint8)   # a picture, not one colour
    return pixels


class Eyes:
    """The stream, scripted: each ``show`` is a frame captured NOW (the wall
    clock, as ghost_sight stamps them); a look after a moment returns only a
    frame captured after it, as the real one does."""

    geometry = GHOST

    def __init__(self) -> None:
        self.queue: "asyncio.Queue[tuple]" = asyncio.Queue()
        self.looks = 0
        self.rests = 0
        self.last: Optional[tuple] = None
        self.seq = 0

    def show(self, pixels: np.ndarray) -> None:
        import time
        self.queue.put_nowait((time.time(), pixels))

    async def look(self, *, after=None, budget_s=None, encode=True):
        self.looks += 1
        while True:
            try:
                got = await asyncio.wait_for(self.queue.get(), timeout=budget_s)
            except asyncio.TimeoutError:
                at, pixels = self.last or (0.0, screen(0))
                return ghost_sight.Sight("", (10, 10), (1920, 1080), at, False, pixels, self.seq, 1)
            self.last = got
            self.seq += 1
            if after is None or got[0] > after:
                return ghost_sight.Sight("", (10, 10), (1920, 1080), got[0], True, got[1], self.seq, 1)

    async def to_send(self, rect):
        return self.last[1]

    def rest(self) -> None:
        self.rests += 1

    def mark(self):
        return (1, self.seq)

    async def settled(self, at, *, quiet_s, first_ask_s):
        return True


class Detector:
    def __init__(self, hits=()) -> None:
        self.hits, self.reads = set(hits), 0

    async def detect_text(self, pixels, target, fuzzy=True):
        self.reads += 1
        hit = int(pixels[0, 0, 0]) in self.hits
        return types.SimpleNamespace(detected=hit, confidence=0.95 if hit else 0.0, text_found=target if hit else "")


class Client:
    def __init__(self) -> None:
        self.asked = 0

    async def describe(self, pixels, prompt, *, max_tokens=300, priority=None, role=None):
        self.asked += 1
        return lvc.VisionAnswer(ok=True, text='{"seen": false, "evidence": "-"}', model="m",
                                usage={"prompt_tokens": 1, "completion_tokens": 1})


class Worker:
    """The CGEvent worker: where the window is (ax_window) and what the app
    shows (app_state) -- both set by the test as the desktop changes."""

    def __init__(self) -> None:
        self.state: dict = present()
        self.box: Optional[List[int]] = list(WINDOW)
        self.asked: List[str] = []

    async def request(self, cmd, *, timeout=None):
        self.asked.append(cmd["cmd"])
        if cmd["cmd"] == "ax_window":
            return {"ok": self.box is not None, "pid": 812, "frame": self.box}
        if cmd["cmd"] == "app_state":
            return dict(self.state)
        if cmd["cmd"] == "ax_view":
            return {"ok": True, "truncated": False, "elements": []}
        return {"ok": True}


def present():
    return {"ok": True, "running": True, "hidden": False, "ax": "ok", "elsewhere": 0,
            "windows": [{"window": "Builds", "frame": list(WINDOW), "minimized": False, "window_id": 4711}]}


def minimised():
    return {"ok": True, "running": True, "hidden": False, "ax": "ok", "elsewhere": 0,
            "windows": [{"window": "Builds", "frame": list(WINDOW), "minimized": True, "window_id": None}]}


def off_space():
    return {"ok": True, "running": True, "hidden": False, "ax": "ok", "elsewhere": 1, "windows": []}


class Desk:
    """desktop_watch, scripted: who subscribed, which apps are observed."""

    def __init__(self) -> None:
        self.callbacks: List[Callable[[Any], Any]] = []
        self.watched: List[int] = []
        self.released: List[int] = []

    def subscribe(self, callback):
        self.callbacks.append(callback)
        return lambda: self.callbacks.remove(callback)

    async def watch_app(self, pid):
        self.watched.append(pid)
        return True

    async def unwatch_app(self, pid):
        self.released.append(pid)
        return True

    def say(self, kind: str, pid: Optional[int] = 812) -> None:
        for callback in list(self.callbacks):
            callback(dw.DesktopEvent(kind, dw.DesktopState(), None, {"pid": pid} if pid else {}))


@pytest.fixture
def world(monkeypatch, tmp_path):
    state = types.SimpleNamespace(said=[], eyes=None, worker=Worker(), desk=Desk(),
                                  server={4711: {"kCGWindowNumber": 4711, "kCGWindowIsOnscreen": True,
                                                 "kCGWindowBounds": {"X": 1700, "Y": 100, "Width": 900,
                                                                     "Height": 700}}})

    async def to_ghost(app, *, consent=None, **k):
        return ghost_placement.Placement(ghost_placement.PLACED, app, "placed", pid=812, window_id=4711,
                                         frame=list(WINDOW))

    async def workspace_for(actuator, app, *, require=False):
        return WORKSPACE

    @contextlib.asynccontextmanager
    async def watching(geometry):
        yield state.eyes

    async def say(text):
        state.said.append(text)
    from backend.core import voice_memory
    monkeypatch.setattr(ghost_placement, "to_ghost", to_ghost)
    monkeypatch.setattr(ghost_mode, "workspace_for", workspace_for)
    monkeypatch.setattr(ghost_sight, "watching", watching)
    monkeypatch.setattr(ghost_mode, "say", say)
    monkeypatch.setattr(voice_memory, "get_voice_memory",
                        lambda: types.SimpleNamespace(record_turn=lambda *a, **k: None))
    monkeypatch.setattr(gw, "_paid_looks_allowed", lambda: True)
    monkeypatch.setattr(gw, "_price", lambda answer: 0.0)
    monkeypatch.setattr(dw, "get_desktop_watch", lambda: state.desk)
    monkeypatch.setattr(wp, "server_record", lambda wid: state.server.get(int(wid)))
    monkeypatch.setattr(gw, "_state_path", lambda: tmp_path / "learned.json")
    monkeypatch.setattr(gw, "_secure_input", lambda: types.SimpleNamespace(enabled=False))
    monkeypatch.setattr(gw, "_bundle_of", lambda pid: "com.apple.terminal")
    monkeypatch.setattr(ladder, "settings", lambda: ladder.Settings(
        max_s=20, idle_s=5, text_words=4, ocr_confidence=0.8, memo_max=256, settle_quiet_s=0.05,
        settle_first_ask_s=0.01, ax_timeout_s=1.0, looks_per_watch=60, look_interval_s=0.0,
        look_interval_max_s=0.0, budget_window_s=600, budget_looks=1000, promote_after=2, stale_after_s=1209600))
    monkeypatch.setattr(gw, "_JUDGED", gw._Memo())
    ladder.reset_for_tests()
    return state


async def until(condition, budget_s=5.0):
    from backend.core.adaptive_poll import until as poll

    async def now():
        return True if condition() else None
    assert await poll(now, budget_s=budget_s, first_pause_s=0.002), "never happened"


def watch(world, condition="'build passed'", hits=(7,), **kw):
    """Start the watch in a running loop; the test drives the desktop."""
    world.eyes = Eyes()
    world.detector, world.client = Detector(hits), Client()
    world.status = gw.WatchStatus()
    world.stop = asyncio.Event()
    return asyncio.ensure_future(gw.watch("Terminal", condition, actuator=world.worker, client=world.client,
                                          detector=world.detector, learned=gw.Learned(), status=world.status,
                                          stop=world.stop, **kw))


# -- minimised: paused, said once, no frame judged, resumed when restored ---------------------------------

def test_a_minimised_window_pauses_the_watch_and_restoring_it_resumes(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.eyes.show(screen(1))                                    # watched: not yet
        await until(lambda: world.detector.reads == 1)
        world.worker.state, world.worker.box = minimised(), None
        world.desk.say(dw.WINDOW_MINIMIZED)
        await until(lambda: world.status.state == gw.PAUSED_MINIMIZED)
        reads, looks = world.detector.reads, world.eyes.looks
        world.desk.say(dw.SPACE_CHANGED)                              # another event while paused: still paused
        await until(lambda: world.worker.asked.count("app_state") >= 2)
        assert world.status.state == gw.PAUSED_MINIMIZED
        assert world.detector.reads == reads and world.eyes.looks == looks   # nothing was read while paused
        assert world.eyes.rests                                       # and it said so: its lease is kept
        world.worker.state, world.worker.box = present(), list(WINDOW)
        world.desk.say(dw.WINDOW_RESTORED)
        await until(lambda: world.status.state == gw.WATCHING)
        world.eyes.show(screen(7))                                    # the build passed
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.SEEN and out.pauses == 1 and out.paused_s > 0
    paused = [s for s in world.said if "minimised" in s]
    assert len(paused) == 1 and any("is back" in s for s in world.said)


def test_hidden_and_off_space_pause_with_their_own_state(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.state = {**present(), "hidden": True, "windows": []}
        world.desk.say(dw.APP_ACTIVATED)                              # not an event about its windows: no check
        world.desk.say(dw.SPACE_CHANGED)
        await until(lambda: world.status.state == gw.PAUSED_HIDDEN)
        world.worker.state = off_space()
        world.server[4711]["kCGWindowIsOnscreen"] = False
        world.desk.say(dw.SPACE_CHANGED)
        await until(lambda: world.status.state == gw.PAUSED_OFF_SPACE)
        world.stop.set()                                              # a stop while paused ends it at once
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.STOPPED and out.pauses == 1                 # one pause, two reasons in turn
    assert any("hidden" in s for s in world.said) and any("another Space" in s for s in world.said)


# -- gone: the watch ends CLOSED ------------------------------------------------------------------------

def test_a_closed_window_ends_the_watch_closed(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.state = {**present(), "windows": []}
        world.server.clear()
        world.desk.say(dw.WINDOW_CLOSED)
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.CLOSED and "closed the window" in out.summary


def test_an_app_that_quits_ends_the_watch_closed(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.state = {"ok": True, "running": False, "windows": []}
        world.desk.say(dw.APP_TERMINATED)
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.CLOSED and "quit" in out.summary


def test_another_app_s_window_events_ask_nothing(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.desk.say(dw.WINDOW_CLOSED, pid=999)
        world.desk.say(dw.WINDOW_MINIMIZED, pid=999)
        world.eyes.show(screen(1))                                    # a whole turn of the loop after them
        await until(lambda: world.detector.reads == 1)
        world.eyes.show(screen(2))
        await until(lambda: world.detector.reads == 2)
        world.eyes.show(screen(7))
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.SEEN and "app_state" not in world.worker.asked


# -- a blank crop: a question, never a verdict ------------------------------------------------------------

def test_a_truly_empty_window_is_still_judged(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.eyes.show(screen(7, flat=True))                         # one flat colour, the window is there
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.SEEN and world.worker.asked.count("app_state") == 1


def test_a_blank_crop_of_a_window_gone_elsewhere_is_never_sent_to_ocr(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.state = off_space()                              # no event came: the frame prompts
        world.server[4711]["kCGWindowIsOnscreen"] = False
        world.eyes.show(screen(3, flat=True))
        await until(lambda: world.status.state == gw.PAUSED_OFF_SPACE)
        world.stop.set()
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.STOPPED and world.detector.reads == 0 and world.client.asked == 0


def test_a_window_not_where_it_was_is_asked_about_before_it_is_called_gone(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.box = None                                       # ax_window cannot find it
        world.worker.state = minimised()
        world.eyes.show(screen(1))
        await until(lambda: world.status.state == gw.PAUSED_MINIMIZED)
        world.stop.set()
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.STOPPED                                     # paused, not "left my display"


def test_a_window_moved_off_the_display_with_no_other_word_still_ends_failed(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.box = [10, 10, 900, 700]                         # on the user's screen now
        world.worker.state = {**present(), "windows": [{"window": "Builds", "frame": [10, 10, 900, 700],
                                                        "minimized": False, "window_id": 4711}]}
        world.eyes.show(screen(1))
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.FAILED and "left my display" in out.summary


# -- the desktop watch is borrowed and given back ----------------------------------------------------------

def test_the_app_is_observed_for_the_watch_and_released_after(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.eyes.show(screen(7))
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.SEEN
    assert world.desk.watched == [812] and world.desk.released == [812] and world.desk.callbacks == []


def test_a_running_watch_shows_its_state():
    async def go():
        stop_status = gw.WatchStatus()
        assert stop_status.state == gw.WATCHING
        running = gw.RunningWatch("Terminal", "x", asyncio.ensure_future(asyncio.sleep(0)), asyncio.Event(),
                                  stop_status)
        await running.task
        return running
    assert asyncio.run(go()).status.state == gw.WATCHING


def test_the_brain_is_told_which_watches_are_paused_and_why(monkeypatch):
    from backend.core import ghost_task
    from backend.vision import ghost_persistence_manager as gpm

    async def no_leases():
        return {}
    monkeypatch.setattr(gpm, "get_persistence_manager",
                        lambda: types.SimpleNamespace(state_file="/nonexistent", get_all_window_states=no_leases))
    monkeypatch.setattr(ghost_task, "awaiting", lambda: [])

    async def go():
        done = asyncio.ensure_future(asyncio.sleep(3600))
        paused = gw.WatchStatus(gw.PAUSED_MINIMIZED, "Terminal's window was minimised")
        monkeypatch.setattr(gw, "running", lambda: [
            gw.RunningWatch("Terminal", "build passed", done, asyncio.Event(), paused),
            gw.RunningWatch("Mail", "a reply", done, asyncio.Event(), gw.WatchStatus())])
        try:
            return await ghost_task.lease_notes()
        finally:
            done.cancel()
    note = asyncio.run(go())
    assert "Terminal for 'build passed' (paused: Terminal's window was minimised)" in note
    assert "Mail for 'a reply'." in note


# -- the edges the mutation run found unpinned ------------------------------------------------------------

def test_a_picture_captured_while_paused_is_not_judged_after_resuming(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.state, world.worker.box = minimised(), None
        world.desk.say(dw.WINDOW_MINIMIZED)
        await until(lambda: world.status.state == gw.PAUSED_MINIMIZED)
        world.eyes.show(screen(7))                                    # a stale picture, from before it came back
        world.worker.state, world.worker.box = present(), list(WINDOW)
        world.desk.say(dw.WINDOW_RESTORED)
        await until(lambda: world.status.state == gw.WATCHING)
        await until(lambda: world.eyes.looks >= 1 and world.eyes.queue.empty())
        world.stop.set()
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.STOPPED and world.detector.reads == 0


def test_a_window_accessibility_lost_but_present_elsewhere_on_the_display_is_read_there(world):
    moved = [1900, 300, 900, 700]
    pixels = screen(1)
    pixels[300:1000, 460:1360] = screen(7)[300:1000, 460:1360]       # where the window is now: the text

    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.box = None
        world.worker.state = {**present(), "windows": [{"window": "Builds", "frame": moved, "minimized": False,
                                                        "window_id": 4711}]}
        world.eyes.show(pixels)
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.SEEN


def test_with_no_word_from_the_app_its_old_place_is_still_read(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.box, world.worker.state = None, {"ok": True}      # an older worker: no facts
        world.eyes.show(screen(7))
        return await task
    assert asyncio.run(go()).ended == gw.SEEN


def test_a_window_gone_from_where_it_was_with_no_word_ends_as_before(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.box, world.worker.state = [10, 10, 900, 700], {"ok": True}
        world.eyes.show(screen(1))
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.FAILED and "left my display" in out.summary


def test_a_minimised_window_whose_frame_changed_is_told_by_its_title(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.state = {**minimised(), "windows": [{"window": "Builds", "frame": [0, 0, 10, 10],
                                                          "minimized": True, "window_id": None}]}
        world.desk.say(dw.WINDOW_MINIMIZED)
        await until(lambda: world.status.state == gw.PAUSED_MINIMIZED)
        world.stop.set()
        return await task
    assert asyncio.run(go()).ended == gw.STOPPED


def test_a_blank_stretch_is_asked_about_once_and_again_after_a_picture(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        for n, pixels in enumerate([screen(3, flat=True), screen(4, flat=True), screen(1), screen(5, flat=True)]):
            world.eyes.show(pixels)
            await until(lambda n=n: world.detector.reads == n + 1)
        world.stop.set()
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.STOPPED and world.worker.asked.count("app_state") == 2


def test_each_desktop_event_while_paused_is_one_question(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.state, world.worker.box = minimised(), None
        world.desk.say(dw.WINDOW_MINIMIZED)
        await until(lambda: world.status.state == gw.PAUSED_MINIMIZED)
        asked = world.worker.asked.count("app_state")
        world.desk.say(dw.SPACE_CHANGED)
        await until(lambda: world.worker.asked.count("app_state") == asked + 1)
        for _ in range(20):
            await asyncio.sleep(0)                                    # time to ask more, if it would
        settled = world.worker.asked.count("app_state")
        world.stop.set()
        out = await task
        return out, asked, settled
    out, asked, settled = asyncio.run(go())
    assert out.ended == gw.STOPPED and asked == 1 and settled == 2


def test_a_desktop_event_with_no_word_from_the_app_keeps_the_watch_going(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.state = {"ok": True}                              # an older worker: no facts
        world.desk.say(dw.WINDOW_MOVED)
        await until(lambda: "app_state" in world.worker.asked)
        world.eyes.show(screen(7))
        return await task
    assert asyncio.run(go()).ended == gw.SEEN


def test_one_event_while_watching_is_one_question_however_many_frames_follow(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.desk.say(dw.WINDOW_MOVED)
        await until(lambda: "app_state" in world.worker.asked)
        for n, value in enumerate((1, 2, 3)):
            world.eyes.show(screen(value))
            await until(lambda n=n: world.detector.reads == n + 1)
        world.worker.box = [10, 10, 900, 700]                          # then the window leaves: asked again
        world.worker.state = {"ok": True}
        world.eyes.show(screen(4))
        out = await task
        return out
    out = asyncio.run(go())
    assert world.worker.asked.count("app_state") == 2
    assert out.ended == gw.FAILED                                      # missing + no word: as before


def test_a_check_a_frame_prompted_is_asked_once_not_on_every_frame_after(world):
    async def go():
        task = watch(world)
        await until(lambda: world.desk.callbacks)
        world.worker.box = [10, 10, 900, 700]                          # a stale answer: not on my display
        world.eyes.show(screen(1))
        await until(lambda: "app_state" in world.worker.asked)          # asked: it IS on my display
        world.worker.box = list(WINDOW)
        for n, value in enumerate((2, 3)):
            world.eyes.show(screen(value))
            await until(lambda n=n: world.detector.reads == n + 1)
        world.eyes.show(screen(7))
        return await task
    out = asyncio.run(go())
    assert out.ended == gw.SEEN and world.worker.asked.count("app_state") == 1
