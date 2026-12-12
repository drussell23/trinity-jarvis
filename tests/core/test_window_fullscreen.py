"""A window out of macOS full screen, settled, before it moves to JARVIS's display; back into it after.

2026-11-30 (live): a full-screen Safari did not move to JARVIS's display. JARVIS
said "Safari's window did not end on my display", then that it was out of full
screen, which it was not. Nothing here touches a real window: the worker, the
desktop watch, the lease store and Accessibility are stand-ins.
"""
from __future__ import annotations

import asyncio
import sys
import time
import types
from typing import Any, Dict, List, Optional

import pytest

from backend.core import desktop_watch as dw
from backend.core import ghost_placement as gp
from backend.core import policy_file
from backend.core import window_fullscreen as wf
from tests.core import test_ghost_workspace_part3a as p3a
from tests.core import test_move_window as mw
from tests.core.test_ghost_workspace_part3a import world  # noqa: F401 -- the fixture
from tests.core.test_move_window import desk  # noqa: F401 -- the fixture

FULL = [0, 0, 1440, 900]           # the user's display, filled
WINDOWED = [100, 100, 800, 600]    # where the window is once out of full screen
FAST = {"space_settle_max_s": 1.0, "settle_first_pause_s": 0.005}


@pytest.fixture(autouse=True)
def policy(monkeypatch):
    """The policy's window_fullscreen section, fast for tests (each test may
    replace it)."""
    real = policy_file.section
    holder = {"window_fullscreen": dict(FAST)}

    def section(name):
        return holder[name] if name in holder else real(name)
    monkeypatch.setattr(policy_file, "section", section)
    return holder


class Screen:
    """One window's full screen, as the worker answers for it. A write starts
    the Space animation: the window server's bounds move for *animation*
    readings, then hold (never, with *never*)."""

    def __init__(self, *, fullscreen: Optional[bool] = True, settable: bool = True, animation: int = 2,
                 never: bool = False, refuse_write: bool = False, readable: bool = True, watch: Any = None,
                 unsteady: bool = False) -> None:
        self.fullscreen, self.settable, self.animation = fullscreen, settable, animation
        self.never, self.refuse_write, self.readable, self.watch = never, refuse_write, readable, watch
        self.unsteady = unsteady
        self.writes: List[bool] = []
        self.target: Optional[bool] = None
        self.left = 0
        self.reads = 0
        self.server = list(FULL) if fullscreen else list(WINDOWED)

    def answer(self, cmd: Dict[str, Any]) -> Dict[str, Any]:
        if "set" in cmd:
            want = bool(cmd["set"])
            if self.refuse_write:
                return {"ok": False, "error": "ax_attribute_readonly", "fullscreen": self.fullscreen}
            if self.fullscreen == want:
                return {"ok": True, "fullscreen": self.fullscreen, "settable": self.settable, "changed": False}
            self.writes.append(want)
            self.target, self.left = want, self.animation
            if self.watch is not None:
                self.watch.emit(dw.SPACE_CHANGED)
            return {"ok": True, "fullscreen": self.fullscreen, "settable": self.settable, "changed": True}
        if not self.readable:
            return {"ok": False, "error": "window 4711 not found"}
        self.reads += 1
        if self.target is not None and not self.never:
            if self.left > 0:
                self.left -= 1
                self.server = [self.server[0] + 7, self.server[1], self.server[2] - 7, self.server[3]]
            elif self.fullscreen != self.target:
                self.fullscreen = self.target
                self.server = list(FULL) if self.target else list(WINDOWED)
        if self.unsteady:
            self.server = [self.server[0] + 1] + self.server[1:]
        return {"ok": True, "pid": 812, "fullscreen": self.fullscreen, "settable": self.settable,
                "frame": list(self.server), "server_frame": list(self.server)}


class Worker:
    def __init__(self, screen: Screen) -> None:
        self.screen = screen
        self.sent: List[Dict[str, Any]] = []

    async def request(self, cmd, *, timeout=None):
        self.sent.append(dict(cmd))
        if cmd["cmd"] == "ax_fullscreen":
            return self.screen.answer(cmd)
        return {"ok": True}


class Events:
    """The desktop watch's subscriptions: what the worker's writes emit."""

    def __init__(self) -> None:
        self.subscribers: List[Any] = []

    def subscribe(self, cb):
        self.subscribers.append(cb)
        return lambda: self.subscribers.remove(cb)

    def emit(self, kind):
        for cb in list(self.subscribers):
            cb(types.SimpleNamespace(kind=kind))


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ what a window is

def test_a_window_is_native_borderless_or_windowed():
    native = wf.Reading(True, True, FULL, FULL)
    plain = wf.Reading(False, True, WINDOWED, WINDOWED)
    displays = [FULL, [1440, 0, 1920, 1080]]
    assert wf.kind_of(native, FULL, displays) == wf.NATIVE
    assert wf.kind_of(native, WINDOWED, displays) == wf.NATIVE        # full screen is what AX says
    assert wf.kind_of(plain, FULL, displays) == wf.BORDERLESS          # covers a display by itself
    assert wf.kind_of(plain, [1440, 0, 1920, 1080], displays) == wf.BORDERLESS
    assert wf.kind_of(plain, WINDOWED, displays) == wf.WINDOWED
    assert wf.kind_of(None, FULL, displays) == wf.BORDERLESS            # unreadable: judged by its frame
    assert wf.kind_of(None, WINDOWED, displays) == wf.WINDOWED
    assert wf.kind_of(None, None, displays) == wf.WINDOWED
    assert wf.kind_of(None, [1, 2, 3], [[1, 2, 3]]) == wf.WINDOWED      # not a frame


def test_a_reading_is_asked_of_the_worker_for_that_one_window():
    worker = Worker(Screen(fullscreen=True))
    got = run(wf.read(worker, 812, 4711))
    assert got == wf.Reading(True, True, FULL, FULL)
    assert worker.sent == [{"cmd": "ax_fullscreen", "pid": 812, "window_id": 4711}]
    assert run(wf.read(worker, None, 4711)) is None and run(wf.read(worker, 812, None)) is None
    assert run(wf.read(Worker(Screen(readable=False)), 812, 4711)) is None
    no_attr = run(wf.read(Worker(Screen(fullscreen=None)), 812, 4711))
    assert no_attr is not None and no_attr.fullscreen is None


# ------------------------------------------------------------------ leaving full screen

def test_it_leaves_by_writing_false_once_and_waits_until_settled():
    screen = Screen(fullscreen=True, animation=3)
    out = run(wf.leave(Worker(screen), 812, 4711))
    assert out.ok and out.changed and out.reason is None
    assert screen.writes == [False]                                     # AXFullScreen = False, once
    assert out.frame == WINDOWED                                        # where it settled
    assert screen.reads >= 3 + 2                                        # the animation, then two steady readings


def test_a_second_call_never_toggles_it_back_into_full_screen():
    screen = Screen(fullscreen=True)
    worker = Worker(screen)
    first, second = run(wf.leave(worker, 812, 4711)), run(wf.leave(worker, 812, 4711))
    assert first.ok and first.changed and second.ok and not second.changed
    assert screen.writes == [False]                                     # never True, never twice
    sets = [c for c in worker.sent if "set" in c]
    assert [c["set"] for c in sets] == [False]


def test_a_window_not_in_full_screen_is_not_written_to():
    for fullscreen in (False, None):
        worker = Worker(Screen(fullscreen=fullscreen))
        out = run(wf.leave(worker, 812, 4711))
        assert out.ok and not out.changed and not [c for c in worker.sent if "set" in c]


def test_a_read_only_full_screen_is_said_and_not_written():
    worker = Worker(Screen(fullscreen=True, settable=False))
    out = run(wf.leave(worker, 812, 4711))
    assert not out.ok and out.reason == wf.FullScreenReason.AX_ATTRIBUTE_READONLY
    assert not [c for c in worker.sent if "set" in c]
    refused = run(wf.leave(Worker(Screen(fullscreen=True, refuse_write=True)), 812, 4711))
    assert not refused.ok and refused.reason == wf.FullScreenReason.AX_ATTRIBUTE_READONLY
    assert refused.detail == "ax_attribute_readonly" and not refused.changed


def test_a_space_that_never_settles_is_a_transition_timeout(policy):
    policy["window_fullscreen"] = {"space_settle_max_s": 0.1, "settle_first_pause_s": 0.005}
    screen = Screen(fullscreen=True, never=True)
    out = run(wf.leave(Worker(screen), 812, 4711))
    assert not out.ok and out.changed and out.reason == wf.FullScreenReason.SPACE_TRANSITION_TIMEOUT
    unsteady = run(wf.leave(Worker(Screen(fullscreen=True, animation=0, unsteady=True)), 812, 4711))
    assert unsteady.reason == wf.FullScreenReason.SPACE_TRANSITION_TIMEOUT   # bounds still moving


def test_out_of_full_screen_but_unreadable_bounds_is_not_settled(policy):
    policy["window_fullscreen"] = {"space_settle_max_s": 0.1, "settle_first_pause_s": 0.005}
    screen = Screen(fullscreen=True, animation=0)
    worker = Worker(screen)
    original = screen.answer

    def no_bounds(cmd):
        reply = original(cmd)
        if "set" not in cmd:
            reply["server_frame"] = None
        return reply
    screen.answer = no_bounds
    assert run(wf.leave(worker, 812, 4711)).reason == wf.FullScreenReason.SPACE_TRANSITION_TIMEOUT


def test_a_reading_lost_mid_animation_starts_the_steadiness_over(policy):
    """Steady means two readings IN A ROW: a lost reading between two equal
    ones is not steadiness."""
    policy["window_fullscreen"] = {"space_settle_max_s": 0.2, "settle_first_pause_s": 0.005}
    screen = Screen(fullscreen=True, animation=0)
    original = screen.answer
    seq = iter([True, False, True, False, True, False, True, False] * 50)

    def flicker(cmd):
        if "set" in cmd:
            return original(cmd)
        reply = original(cmd)
        return reply if next(seq) else {"ok": False, "error": "lost"}
    screen.answer = flicker
    assert run(wf.leave(Worker(screen), 812, 4711)).reason == wf.FullScreenReason.SPACE_TRANSITION_TIMEOUT


def test_the_space_change_event_drives_the_settling(policy):
    """Backstop pauses of 2 s: settled in far less only because the watch's
    space_changed event woke the wait."""
    policy["window_fullscreen"] = {"space_settle_max_s": 5.0, "settle_first_pause_s": 2.0}
    events = Events()
    screen = Screen(fullscreen=True, animation=0, watch=events)
    started = time.monotonic()
    out = run(wf.leave(Worker(screen), 812, 4711, watch=events))
    assert out.ok and time.monotonic() - started < 1.0
    assert events.subscribers == []                                    # unsubscribed after


def test_only_a_space_change_wakes_it(policy):
    policy["window_fullscreen"] = {"space_settle_max_s": 0.6, "settle_first_pause_s": 0.4}
    events = Events()
    screen = Screen(fullscreen=True, animation=0)
    original = screen.answer

    def other_event(cmd):
        if "set" in cmd:
            events.emit(dw.SCREENS_WOKE)
        return original(cmd)
    screen.answer = other_event
    started = time.monotonic()
    out = run(wf.leave(Worker(screen), 812, 4711, watch=events))
    assert out.ok and time.monotonic() - started >= 0.35              # waited out its backstop pause


def test_without_a_watch_the_backstop_still_settles_it():
    out = run(wf.leave(Worker(Screen(fullscreen=True)), 812, 4711, watch=object()))
    assert out.ok and out.changed


@pytest.mark.parametrize("section", [None, {}, {"space_settle_max_s": 5}, {"space_settle_max_s": "x",
                                     "settle_first_pause_s": 0.1}, {"space_settle_max_s": 0,
                                     "settle_first_pause_s": 0.1}, {"space_settle_max_s": 5,
                                     "settle_first_pause_s": -1}])
def test_a_missing_or_malformed_policy_changes_nothing(policy, section):
    policy["window_fullscreen"] = section
    worker = Worker(Screen(fullscreen=True))
    out = run(wf.leave(worker, 812, 4711))
    assert not out.ok and out.reason == wf.FullScreenReason.BLOCKED_BY_FULLSCREEN
    assert "policy" in out.detail and worker.sent == []


def test_the_shipped_policy_holds(policy):
    policy.pop("window_fullscreen")
    got = wf._policy()
    assert got["space_settle_max_s"] > 0 and got["settle_first_pause_s"] > 0


def test_an_unknown_or_unreadable_window_is_blocked_not_guessed():
    for pid, wid in ((None, 4711), (812, None)):
        worker = Worker(Screen())
        out = run(wf.leave(worker, pid, wid))
        assert out.reason == wf.FullScreenReason.BLOCKED_BY_FULLSCREEN and worker.sent == []
    out = run(wf.leave(Worker(Screen(readable=False)), 812, 4711))
    assert out.reason == wf.FullScreenReason.BLOCKED_BY_FULLSCREEN and "could not be read" in out.detail


def test_a_worker_fault_is_blocked_and_a_stop_is_not_swallowed():
    class Broken:
        async def request(self, cmd, *, timeout=None):
            raise RuntimeError("pipe closed")
    out = run(wf.leave(Broken(), 812, 4711))
    assert out.reason == wf.FullScreenReason.BLOCKED_BY_FULLSCREEN and "pipe closed" in out.detail

    from backend.core.command_cancel import CommandInterrupted

    class Stopped:
        async def request(self, cmd, *, timeout=None):
            raise CommandInterrupted("stop")
    with pytest.raises(CommandInterrupted):
        run(wf.leave(Stopped(), 812, 4711))


def test_restore_writes_true_only_when_it_is_not_already():
    screen = Screen(fullscreen=False)
    worker = Worker(screen)
    first, second = run(wf.restore(worker, 812, 4711)), run(wf.restore(worker, 812, 4711))
    assert first.ok and first.changed and second.ok and not second.changed
    assert screen.writes == [True] and first.frame == FULL
    no_attr = run(wf.restore(Worker(Screen(fullscreen=None)), 812, 4711))
    assert no_attr.reason == wf.FullScreenReason.AX_ATTRIBUTE_READONLY


def test_every_reason_is_said():
    assert {r.value for r in wf.FullScreenReason} == {"blocked_by_fullscreen", "space_transition_timeout",
                                                       "ax_attribute_readonly"}
    assert all(r.said for r in wf.FullScreenReason)


# ------------------------------------------------------------------ placing it on JARVIS's display

class PlacingWorker(p3a.Worker):
    """The part 3a worker, with a window that may be in full screen."""

    def __init__(self, screen: Screen, **kw) -> None:
        super().__init__(**kw)
        self.screen = screen

    async def request(self, cmd, *, timeout=None):
        if cmd["cmd"] == "ax_fullscreen":
            self.sent.append(dict(cmd))
            reply = self.screen.answer(cmd)
            if reply.get("frame") and not self.screen.fullscreen:
                self.frame = list(reply["frame"])
            return reply
        return await super().request(cmd, timeout=timeout)


def writes(worker) -> List[bool]:
    return [c["set"] for c in worker.sent if c["cmd"] == "ax_fullscreen" and "set" in c]


def test_a_full_screen_window_leaves_full_screen_then_moves_and_is_seen_there(world):  # noqa: F811
    world.leases.order.clear()
    worker = PlacingWorker(Screen(fullscreen=True), frame=FULL)
    out = p3a.place(world, worker, consent=gp.NAMED)
    assert out.ended == gp.PLACED and out.error is None
    assert writes(worker) == [False]
    assert world.leases.records[4711]["was_fullscreen"] is True          # "bring it back" restores it
    assert world.leases.order == ["leased", "moved"]
    display, target = world.moves[0]
    assert display == 21 and target == p3a.desktop_open.fit_into(WINDOWED, p3a.GHOST_DISPLAY)


def test_a_windowed_window_is_leased_as_not_full_screen(world):  # noqa: F811
    worker = PlacingWorker(Screen(fullscreen=False))
    out = p3a.place(world, worker, consent=gp.NAMED)
    assert out.ended == gp.PLACED and writes(worker) == []
    assert world.leases.records[4711]["was_fullscreen"] is False


def test_a_read_only_full_screen_is_refused_with_its_reason(world):  # noqa: F811
    worker = PlacingWorker(Screen(fullscreen=True, settable=False), frame=FULL)
    out = p3a.place(world, worker, consent=gp.NAMED)
    assert out.ended == gp.REFUSED and out.error == wf.FullScreenReason.AX_ATTRIBUTE_READONLY
    assert "in full screen and the app does not let" in out.summary
    assert world.moves == [] and writes(worker) == [] and world.leases.returned == [4711]


def test_a_space_that_does_not_settle_fails_and_puts_full_screen_back(world, policy):  # noqa: F811
    policy["window_fullscreen"] = {"space_settle_max_s": 0.1, "settle_first_pause_s": 0.005}
    screen = Screen(fullscreen=True, animation=0, unsteady=True)
    worker = PlacingWorker(screen, frame=FULL)
    out = p3a.place(world, worker, consent=gp.NAMED)
    assert out.ended == gp.FAILED and out.error == wf.FullScreenReason.SPACE_TRANSITION_TIMEOUT
    assert "macOS did not finish taking it out of full screen" in out.summary
    assert writes(worker) == [False, True] and world.moves == []        # put back as it was


def test_a_move_that_fails_after_leaving_full_screen_puts_it_back(world):  # noqa: F811
    world.refuse = True
    worker = PlacingWorker(Screen(fullscreen=True), frame=FULL)
    out = p3a.place(world, worker, consent=gp.NAMED)
    assert out.ended == gp.FAILED and out.error == wf.FullScreenReason.BLOCKED_BY_FULLSCREEN
    assert "was in full screen" in out.summary and "did not end on my display" not in out.summary
    assert writes(worker) == [False, True] and world.leases.returned == [4711]


def test_a_borderless_window_that_will_not_move_is_blocked_by_full_screen(world):  # noqa: F811
    world.refuse = True
    worker = PlacingWorker(Screen(fullscreen=False), frame=FULL)
    out = p3a.place(world, worker, consent=gp.NAMED)
    assert out.ended == gp.FAILED and out.error == wf.FullScreenReason.BLOCKED_BY_FULLSCREEN
    assert "fills a display" in out.summary and writes(worker) == []
    assert world.leases.records == {} and world.leases.returned == [4711]


def test_a_windowed_window_that_will_not_move_keeps_its_plain_answer(world):  # noqa: F811
    world.refuse = True
    out = p3a.place(world, PlacingWorker(Screen(fullscreen=False)), consent=gp.NAMED)
    assert out.ended == gp.FAILED and out.error is None and "did not end on my display" in out.summary


def test_placing_twice_never_toggles_full_screen(world):  # noqa: F811
    worker = PlacingWorker(Screen(fullscreen=True), frame=FULL)
    first = p3a.place(world, worker, consent=gp.NAMED)
    second = p3a.place(world, worker, consent=gp.NAMED)
    assert first.ended == gp.PLACED and second.ended == gp.ALREADY
    assert writes(worker) == [False]


# ------------------------------------------------------------------ handing it back

class Manager:
    def __init__(self, was_fullscreen: bool) -> None:
        self.was_fullscreen = was_fullscreen
        self.returned: List[int] = []

    async def get_all_window_states(self):
        return {501: types.SimpleNamespace(app_name="TextEdit", original_x=100, original_y=125, original_width=750,
                                           original_height=475, was_fullscreen=self.was_fullscreen)}

    async def where(self, wid):
        from backend.vision import ghost_persistence_manager as gpm
        return gpm.ON_GHOST, ""

    async def record_return(self, wid):
        self.returned.append(wid)
        return True


class BackWorker(mw.Worker):
    def __init__(self, screen: Screen, windows) -> None:
        super().__init__(windows)
        self.screen = screen

    async def request(self, cmd, *, timeout=None):
        if cmd["cmd"] == "ax_fullscreen":
            self.sent.append(dict(cmd))
            return self.screen.answer(cmd)
        return await super().request(cmd, timeout=timeout)


@pytest.mark.parametrize("was", [True, False])
def test_handing_back_restores_full_screen_only_when_it_was(desk, monkeypatch, was):  # noqa: F811
    from backend.ghost_hands.silent_actuator import SilentActuator
    from backend.vision import ghost_persistence_manager as gpm
    screen = Screen(fullscreen=False)
    worker = BackWorker(screen, {501: {"window": "Untitled", "frame": [9100, 100, 800, 500]}})
    monkeypatch.setattr(SilentActuator, "get_instance", lambda: worker)
    manager = Manager(was)
    monkeypatch.setattr(gpm, "get_persistence_manager", lambda: manager)
    [back] = asyncio.run(gp.hand_back("TextEdit", window_id=501, to=mw.LG))
    assert back.ended == gp.PLACED and manager.returned == [501]
    if was:
        assert screen.writes == [True] and back.summary == "TextEdit is back on your screen, in full screen again"
    else:
        assert screen.writes == [] and back.summary == "TextEdit is back on your screen"
    assert back.error is None


def test_a_full_screen_that_cannot_be_restored_is_said(desk, monkeypatch):  # noqa: F811
    from backend.ghost_hands.silent_actuator import SilentActuator
    from backend.vision import ghost_persistence_manager as gpm
    worker = BackWorker(Screen(fullscreen=False, settable=False),
                        {501: {"window": "Untitled", "frame": [9100, 100, 800, 500]}})
    monkeypatch.setattr(SilentActuator, "get_instance", lambda: worker)
    monkeypatch.setattr(gpm, "get_persistence_manager", lambda: Manager(True))
    [back] = asyncio.run(gp.hand_back("TextEdit", window_id=501, to=mw.LG))
    assert back.ended == gp.PLACED and back.error == wf.FullScreenReason.AX_ATTRIBUTE_READONLY
    assert back.summary == ("TextEdit is back on your screen, but not in full screen again: the app does not let "
                            "its full screen be changed")


# ------------------------------------------------------------------ the worker: AXFullScreen itself

class FakeAX:
    """ApplicationServices for one window: its AXFullScreen, and the writes."""

    def __init__(self, value=True, *, present=True, settable=True, settable_err=0, set_err=0, raises=False):
        self.value, self.present, self.settable = value, present, settable
        self.settable_err, self.set_err, self.raises = settable_err, set_err, raises
        self.set: List[Any] = []

    def AXUIElementCopyAttributeValue(self, element, name, _):
        assert name == "AXFullScreen"
        return (0, self.value) if self.present else (-25205, None)

    def AXUIElementIsAttributeSettable(self, element, name, _):
        if self.raises:
            raise TypeError("no such call")
        return self.settable_err, self.settable

    def AXUIElementSetAttributeValue(self, element, name, value):
        assert name == "AXFullScreen"
        self.set.append(value)
        if not self.set_err:
            self.value = value
        return self.set_err


@pytest.fixture
def ax(monkeypatch):
    def make(**kw):
        fake = FakeAX(**kw)
        monkeypatch.setitem(sys.modules, "ApplicationServices", fake)
        return fake
    return make


def test_the_worker_reads_full_screen_and_whether_it_may_be_written(ax):
    from backend.ghost_hands import ax_windows as axw
    ax(value=True)
    assert axw.fullscreen_state(object()) == {"fullscreen": True, "settable": True}
    ax(value=False, settable=False)
    assert axw.fullscreen_state(object()) == {"fullscreen": False, "settable": False}
    ax(present=False)
    assert axw.fullscreen_state(object())["fullscreen"] is None
    ax(value=True, settable=True, settable_err=-25200)
    assert axw.fullscreen_state(object())["settable"] is False
    ax(value=True, raises=True)
    assert axw.fullscreen_state(object())["settable"] is False


def test_the_worker_writes_only_a_change_and_twice_is_once(ax):
    from backend.ghost_hands import ax_windows as axw
    fake = ax(value=True)
    first, second = axw.set_fullscreen(object(), False), axw.set_fullscreen(object(), False)
    assert first["changed"] and not second["changed"] and fake.set == [False]
    assert "reason" not in first and "reason" not in second


def test_the_worker_refuses_what_cannot_be_written(ax):
    from backend.ghost_hands import ax_windows as axw
    fake = ax(value=True, settable=False)
    assert axw.set_fullscreen(object(), False)["reason"] == axw.READONLY and fake.set == []
    fake = ax(value=True, set_err=-25200)
    out = axw.set_fullscreen(object(), False)
    assert out["reason"] == axw.READONLY and not out["changed"] and fake.set == [False]
    fake = ax(present=False)
    assert axw.set_fullscreen(object(), True)["reason"] == axw.NO_ATTRIBUTE and fake.set == []
    out = axw.set_fullscreen(object(), False)                             # nothing to leave: not an error
    assert not out["changed"] and "reason" not in out and fake.set == []


def test_the_worker_command_is_bound_to_the_window_it_names(monkeypatch):
    from backend.ghost_hands import ax_windows as axw
    from backend.ghost_hands import cgevent_worker as cw
    monkeypatch.setattr(cw, "_ax", lambda: None)
    monkeypatch.setattr(cw, "_resolve_pid", lambda cmd: 812)
    monkeypatch.setattr(cw, "_bound_ax_calls", lambda: None)
    monkeypatch.setattr(cw, "_server_bounds", lambda wid: [1, 2, 3, 4])
    asked = []
    monkeypatch.setattr(axw, "window_by_id", lambda pid, wid, strict=False: asked.append((pid, wid, strict))
                        or ("W" if wid == 4711 else None))
    monkeypatch.setattr(axw, "frame", lambda w: [5, 6, 7, 8])
    monkeypatch.setattr(axw, "fullscreen_state", lambda w: {"fullscreen": True, "settable": True})
    monkeypatch.setattr(axw, "set_fullscreen", lambda w, want: {"fullscreen": True, "settable": True,
                                                                "changed": True} if not want else
                        {"fullscreen": True, "settable": False, "changed": False, "reason": axw.READONLY})
    assert cw._do_ax_fullscreen({"pid": 812, "window_id": 4711}) == {
        "ok": True, "pid": 812, "fullscreen": True, "settable": True, "frame": [5, 6, 7, 8],
        "server_frame": [1, 2, 3, 4]}
    assert asked == [(812, 4711, True)]                                  # strict: never another window
    assert cw._do_ax_fullscreen({"pid": 812, "window_id": 4711, "set": False})["changed"] is True
    refused = cw._do_ax_fullscreen({"pid": 812, "window_id": 4711, "set": True})
    assert refused["ok"] is False and refused["error"] == axw.READONLY
    assert cw._do_ax_fullscreen({"pid": 812, "window_id": 9})["ok"] is False
    assert "names its window" in cw._do_ax_fullscreen({"pid": 812})["error"]
    monkeypatch.setattr(cw, "_resolve_pid", lambda cmd: None)
    assert "not running" in cw._do_ax_fullscreen({"app": "Safari", "window_id": 4711})["error"]


def test_the_window_servers_bounds_are_that_windows(monkeypatch):
    from backend.ghost_hands import cgevent_worker as cw
    listing = [{"kCGWindowNumber": 9, "kCGWindowBounds": {"X": 0, "Y": 0, "Width": 1, "Height": 1}},
               {"kCGWindowNumber": 4711, "kCGWindowBounds": {"X": 10.0, "Y": 20, "Width": 300, "Height": 200}}]
    quartz = types.SimpleNamespace(kCGWindowListOptionIncludingWindow=8,
                                   CGWindowListCopyWindowInfo=lambda opt, wid: listing)
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    assert cw._server_bounds(4711) == [10, 20, 300, 200]
    assert cw._server_bounds(5) is None
    listing.append({"kCGWindowNumber": 6, "kCGWindowBounds": {"X": "?"}})
    assert cw._server_bounds(6) is None


# ------------------------------------------------------------------ adaptive_poll's wake

def test_a_wake_ends_a_pause_and_is_cleared():
    from backend.core import adaptive_poll

    async def go():
        wake = asyncio.Event()
        asked: List[float] = []
        loop = asyncio.get_running_loop()
        start = loop.time()

        async def probe():
            asked.append(loop.time() - start)
            if len(asked) == 1:
                wake.set()
            return len(asked) >= 3 or None
        got = await adaptive_poll.until(probe, budget_s=3.0, first_pause_s=1.0, wake=wake)
        return got, asked, wake.is_set()
    got, asked, still = asyncio.run(go())
    assert got is True and asked[1] < 0.5          # woken at once
    assert asked[2] - asked[1] >= 0.9              # cleared: the next pause waited
    assert still is False


def test_the_settled_frame_is_the_one_the_app_reports():
    """The move fits the window by the app's own frame (AXPosition/AXSize);
    the window server's bounds only show that it stopped moving."""
    screen = Screen(fullscreen=True, animation=0)
    original = screen.answer

    def app_frame(cmd):
        reply = original(cmd)
        if "set" not in cmd:
            reply["frame"] = [120, 130, 780, 560]
        return reply
    screen.answer = app_frame
    out = run(wf.leave(Worker(screen), 812, 4711))
    assert out.ok and out.frame == [120, 130, 780, 560]


def test_a_write_that_changed_nothing_is_not_reported_as_a_change(policy):
    """Read in full screen, out of it by the time of the write (the user
    left it): nothing written, so nothing to put back if it does not settle."""
    policy["window_fullscreen"] = {"space_settle_max_s": 0.05, "settle_first_pause_s": 0.005}
    screen = Screen(fullscreen=True, never=True)
    original = screen.answer

    def already(cmd):
        if "set" in cmd:
            return {"ok": True, "fullscreen": False, "settable": True, "changed": False}
        return original(cmd)
    screen.answer = already
    out = run(wf.leave(Worker(screen), 812, 4711))
    assert out.reason == wf.FullScreenReason.SPACE_TRANSITION_TIMEOUT and out.changed is False


def test_an_accessibility_error_is_not_read_as_full_screen(monkeypatch):
    from backend.ghost_hands import ax_windows as axw
    fake = FakeAX(value=True)
    fake.AXUIElementCopyAttributeValue = lambda element, name, _: (-25212, True)    # error, with a stale value
    monkeypatch.setitem(sys.modules, "ApplicationServices", fake)
    assert axw.fullscreen_state(object())["fullscreen"] is None
