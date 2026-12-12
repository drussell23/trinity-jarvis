"""Is a watched window still there: shown, minimised, hidden, on another Space, or gone?

window_presence judges from FACTS -- the app's own answer (ax_windows.app_state
through the worker) and the window server's record of the window by id --
never from pixels; pixels only prompt a check. No evidence is UNKNOWN, never
an absence. The desktop watcher reports a watched app's windows minimised,
restored and closed (its AX notifications), a closed one as it was last known.
No desktop is touched: the worker, the window server and AX are scripted.
"""
from __future__ import annotations

import asyncio
from typing import Optional

import numpy as np
import pytest

from backend.core import desktop_watch as dw
from backend.core import window_presence as wp

FRAME = [1700, 100, 900, 700]


def app_state(*, running=True, hidden=False, ax="ok", windows=(), elsewhere=0, ok=True):
    return {"ok": ok, "pid": 812, "running": running, "hidden": hidden, "ax": ax, "windows": list(windows),
            "elsewhere": elsewhere}


def shown(window_id=4711, frame=FRAME, title="Builds"):
    return {"window": title, "frame": list(frame), "minimized": False, "window_id": window_id}


def minimised(frame=FRAME, title="Builds"):
    return {"window": title, "frame": list(frame), "minimized": True, "window_id": None}


def record(onscreen, bounds=(1700, 100, 900, 700)):
    x, y, w, h = bounds
    return {"kCGWindowNumber": 4711, "kCGWindowIsOnscreen": onscreen,
            "kCGWindowBounds": {"X": x, "Y": y, "Width": w, "Height": h}}


def judge(state, *, window_id: Optional[int] = 4711, title="Builds", frame=FRAME, server=None):
    return wp.judge(state, window_id=window_id, title=title, frame=frame, server=server or (lambda _w: None))


# -- the verdict ------------------------------------------------------------------------------------------

def test_a_window_shown_on_this_space_is_present_where_the_app_says():
    v = judge(app_state(windows=[shown(frame=(1710, 110, 900, 700))]))
    assert v.state == wp.PRESENT and v.frame == (1710, 110, 900, 700) and v.window_id == 4711


def test_an_app_that_quit_is_closed():
    assert judge(app_state(running=False)).state == wp.CLOSED


def test_a_minimised_window_is_told_by_its_frame_and_title():
    v = judge(app_state(windows=[minimised()]))
    assert v.state == wp.MINIMIZED and "minimised" in v.why


def test_a_minimised_window_moved_slightly_is_still_matched_by_title_when_unique():
    assert judge(app_state(windows=[minimised(frame=(0, 0, 10, 10))])).state == wp.MINIMIZED
    two = app_state(windows=[minimised(frame=(0, 0, 10, 10)), minimised(frame=(5, 5, 10, 10))])
    assert judge(two).state != wp.MINIMIZED                    # two of that title: not told apart by it


def test_another_window_minimised_is_not_this_one():
    v = judge(app_state(windows=[minimised(frame=(0, 0, 10, 10), title="Other")]),
              server=lambda _w: record(onscreen=False))
    assert v.state == wp.OFF_SPACE


def test_a_hidden_app_is_hidden():
    assert judge(app_state(hidden=True)).state == wp.HIDDEN


def test_a_window_the_server_has_but_not_on_screen_is_on_another_space():
    v = judge(app_state(), server=lambda _w: record(onscreen=False))
    assert v.state == wp.OFF_SPACE and "another Space" in v.why


def test_without_accessibility_not_on_screen_is_still_paused_and_says_it_cannot_tell():
    v = judge(app_state(ax="untrusted"), server=lambda _w: record(onscreen=False))
    assert v.state == wp.OFF_SPACE and "minimised or on another Space" in v.why


def test_a_window_the_server_no_longer_has_is_closed():
    v = judge(app_state(windows=[shown(window_id=99)]), server=lambda _w: None)
    assert v.state == wp.CLOSED and "closed" in v.why


def test_a_window_on_screen_by_the_server_is_present_at_its_bounds():
    v = judge(app_state(ax="untrusted"), server=lambda _w: record(onscreen=True, bounds=(1, 2, 3, 4)))
    assert v.state == wp.PRESENT and v.frame == (1, 2, 3, 4)


@pytest.mark.parametrize("reply", [{}, {"ok": False, "error": "no worker"}, {"ok": True}, "garbage"])
def test_no_facts_is_unknown_never_an_absence(reply):
    assert judge(reply).state == wp.UNKNOWN


def test_without_an_id_the_app_s_windows_decide():
    assert judge(app_state(windows=[shown()]), window_id=None).state == wp.PRESENT
    assert judge(app_state(elsewhere=1), window_id=None).state == wp.OFF_SPACE
    assert judge(app_state(), window_id=None).state == wp.CLOSED
    assert judge(app_state(windows=[shown(title="Other")]), window_id=None).state == wp.UNKNOWN


def test_the_paused_states_are_the_seeable_again_ones():
    assert wp.PAUSED == {wp.MINIMIZED, wp.HIDDEN, wp.OFF_SPACE}


# -- asking: the worker and the window server -------------------------------------------------------------

class Worker:
    def __init__(self, reply=None, fail=None):
        self.reply, self.fail, self.asked = reply, fail, []

    async def request(self, cmd, *, timeout=None):
        self.asked.append(cmd)
        if self.fail:
            raise self.fail
        return self.reply


def test_asking_reads_the_app_by_pid_and_the_window_server_by_id():
    worker = Worker(app_state())
    seen = []
    v = asyncio.run(wp.of(worker, pid=812, app="Terminal", window_id=4711, title="Builds", frame=FRAME,
                          server=lambda wid: seen.append(wid) or record(onscreen=False)))
    assert worker.asked == [{"cmd": "app_state", "pid": 812}] and seen == [4711] and v.state == wp.OFF_SPACE


def test_a_worker_or_window_server_that_cannot_answer_is_no_evidence():
    assert asyncio.run(wp.of(Worker(fail=RuntimeError("gone")), pid=812, app="T", window_id=1)).state == wp.UNKNOWN

    def broken(_wid):
        raise OSError("no window server")
    assert asyncio.run(wp.of(Worker(app_state()), pid=812, app="T", window_id=1, server=broken)).state == wp.UNKNOWN


def test_without_a_pid_the_app_is_asked_by_name():
    worker = Worker(app_state(windows=[shown()]))
    asyncio.run(wp.of(worker, pid=None, app="Terminal", window_id=None, title="Builds"))
    assert worker.asked == [{"cmd": "app_state", "app": "Terminal"}]


# -- blank: a prompt, not a verdict -----------------------------------------------------------------------

def test_one_flat_colour_is_blank_and_a_picture_is_not():
    assert wp.blank(np.full((700, 900, 3), 30, np.uint8))
    picture = np.full((700, 900, 3), 30, np.uint8)
    picture[0, 0] = (31, 30, 30)                                # one sampled point differs
    assert not wp.blank(picture)
    assert wp.blank(np.zeros((0, 0, 3), np.uint8))


def test_the_grid_is_sized_by_its_knob(monkeypatch):
    picture = np.full((64, 64, 3), 9, np.uint8)
    picture[1, 1] = 0                                           # between the points of a coarse grid
    monkeypatch.setenv("JARVIS_WINDOW_BLANK_SAMPLES", "2")
    assert wp.blank(picture)
    monkeypatch.setenv("JARVIS_WINDOW_BLANK_SAMPLES", "64")
    assert not wp.blank(picture)


# -- the desktop watcher's window events -------------------------------------------------------------------

def test_a_watched_app_s_windows_are_reported_created_moved_minimised_restored_closed():
    from backend.ghost_hands import desktop_watcher as w
    assert w.WATCHED_WINDOW_EVENTS == {
        "AXWindowCreated": "window_created", "AXWindowMoved": "window_moved", "AXWindowResized": "window_moved",
        "AXWindowMiniaturized": "window_minimized", "AXWindowDeminiaturized": "window_restored",
        "AXUIElementDestroyed": "window_closed"}
    assert "AXUIElementDestroyed" not in w._APP_NOTIFICATIONS          # observed on each window, not the app
    assert set(w._APP_NOTIFICATIONS) == set(w.WATCHED_WINDOW_EVENTS) - {"AXUIElementDestroyed"}


def test_a_closed_window_is_said_as_it_was_last_known():
    from backend.ghost_hands.desktop_watcher import KnownWindows
    known = KnownWindows()
    a, b = object(), object()
    assert known.note(812, a, {"window": "Builds", "window_id": 1})
    assert not known.note(812, a, {"window": "Builds 2", "window_id": 1})   # refreshed, not new
    assert known.note(812, b, {"window": "Other", "window_id": 2})
    assert known.take(812, a) == {"window": "Builds 2", "window_id": 1}
    assert known.take(812, a) is None                                       # said once
    known.forget(812)
    assert known.count(812) == 0 and known.take(812, b) is None


def test_the_kernel_reads_the_new_window_events_like_the_others():
    for kind in (dw.WINDOW_MINIMIZED, dw.WINDOW_RESTORED, dw.WINDOW_CLOSED):
        state, detail = dw.apply(dw.DesktopState(app="Cursor", pid=99), {"event": kind, "app": "Terminal",
                                                                         "pid": 812, "window_id": 4711,
                                                                         "frame": FRAME})
        assert detail["pid"] == 812 and detail["window_id"] == 4711
        assert state.app == "Cursor"                                      # the front app is not changed by it
    assert dw.WINDOW_EVENTS == {dw.WINDOW_CREATED, dw.WINDOW_MOVED, dw.WINDOW_MINIMIZED, dw.WINDOW_RESTORED,
                                dw.WINDOW_CLOSED}


# -- the edges the mutation run found unpinned ------------------------------------------------------------

def test_a_minimised_window_is_matched_within_the_frame_tolerance_only(monkeypatch):
    monkeypatch.setenv("JARVIS_DESKTOP_FRAME_TOLERANCE_PX", "2")
    near = [1702, 102, 898, 698]
    two = [minimised(frame=near), minimised(frame=(0, 0, 9, 9))]        # the title alone cannot decide
    assert judge(app_state(windows=two)).state == wp.MINIMIZED
    far = [minimised(frame=[1703, 100, 900, 700]), minimised(frame=(0, 0, 9, 9))]
    assert judge(app_state(windows=far), server=lambda _w: record(onscreen=False)).state == wp.OFF_SPACE
    monkeypatch.setenv("JARVIS_DESKTOP_FRAME_TOLERANCE_PX", "nonsense")   # unreadable: the default
    assert judge(app_state(windows=two)).state == wp.MINIMIZED


def test_a_frame_match_needs_the_title_too_when_one_is_known():
    others = [minimised(title="Other"), minimised(frame=(0, 0, 9, 9), title="Other")]
    assert judge(app_state(windows=others), server=lambda _w: record(onscreen=False)).state == wp.OFF_SPACE
    assert judge(app_state(windows=others), title="").state == wp.MINIMIZED      # no title: the frame decides


def test_malformed_frames_match_nothing_and_say_no_frame():
    bad = [{"window": "X", "frame": [1, 2, 3], "minimized": True}, {"window": "X", "frame": "zz", "minimized": True}]
    assert judge(app_state(windows=bad), title="", server=lambda _w: record(onscreen=False)).state == wp.OFF_SPACE
    v = judge(app_state(windows=[{**shown(), "frame": [1, 2]}]))
    assert v.state == wp.PRESENT and v.frame is None


def test_a_reply_that_is_not_ok_is_no_evidence_even_with_facts():
    assert judge({**app_state(windows=[shown()]), "ok": False}).state == wp.UNKNOWN


def test_a_listed_window_marked_minimised_is_not_shown():
    listed = [{"window": "Builds", "frame": list(FRAME), "minimized": True, "window_id": 4711}]
    assert judge(app_state(windows=listed)).state == wp.MINIMIZED


def test_each_verdict_says_why_in_words():
    assert judge(app_state(hidden=True)).why == "the app was hidden"
    assert judge(app_state(), server=lambda _w: record(onscreen=False)).why == "the window is on another Space"
    assert judge(app_state(elsewhere=1), window_id=None).why == "its window is on another Space"
    assert judge(app_state(), window_id=None).why == "the app has no window left"
    assert "told apart" in judge(app_state(windows=[shown(title="Other")]), window_id=None).why
    assert judge("garbage").why == "the app's state could not be read"


def test_without_an_id_a_titled_window_is_present_with_its_id_and_frame():
    v = judge(app_state(windows=[shown(window_id=55, frame=(1, 2, 3, 4))]), window_id=None)
    assert v.window_id == 55 and v.frame == (1, 2, 3, 4)


def test_server_bounds_missing_a_side_read_as_zero():
    rec = record(onscreen=True)
    del rec["kCGWindowBounds"]["Height"]
    assert judge(app_state(ax="untrusted"), server=lambda _w: rec).frame == (1700, 100, 900, 0)


def test_the_window_server_is_asked_for_that_one_window(monkeypatch):
    import sys
    import types as t
    asked = []

    def listing(option, wid):
        asked.append((option, wid))
        return [{"kCGWindowNumber": 1, "kCGWindowIsOnscreen": True},
                {"kCGWindowNumber": wid, "kCGWindowIsOnscreen": False, "kCGWindowName": "Builds"}]
    fake = t.SimpleNamespace(kCGWindowListOptionIncludingWindow=8, CGWindowListCopyWindowInfo=listing)
    monkeypatch.setitem(sys.modules, "Quartz", fake)
    got = wp.server_record(4711)
    assert asked == [(8, 4711)] and got == {"kCGWindowNumber": 4711, "kCGWindowIsOnscreen": False,
                                             "kCGWindowName": "Builds"}
    fake.CGWindowListCopyWindowInfo = lambda option, wid: [{"kCGWindowNumber": 1}]
    assert wp.server_record(4711) is None
    fake.CGWindowListCopyWindowInfo = lambda option, wid: None
    assert wp.server_record(4711) is None


def test_blank_reads_its_knob_and_falls_back_when_unreadable(monkeypatch):
    picture = np.full((64, 64, 3), 9, np.uint8)
    picture[2, 2] = 0                                           # on the grid of the default (64 // 32 = 2)
    monkeypatch.setenv("JARVIS_WINDOW_BLANK_SAMPLES", "not a number")
    assert not wp.blank(picture)
    assert wp.blank(None)


def test_the_default_frame_tolerance_is_two_pixels(monkeypatch):
    monkeypatch.delenv("JARVIS_DESKTOP_FRAME_TOLERANCE_PX", raising=False)
    decoy = minimised(frame=(0, 0, 9, 9))
    assert judge(app_state(windows=[minimised(frame=[1702, 100, 900, 700]), decoy])).state == wp.MINIMIZED
    assert judge(app_state(windows=[minimised(frame=[1703, 100, 900, 700]), decoy]),
                 server=lambda _w: record(onscreen=False)).state == wp.OFF_SPACE


def test_a_reply_with_facts_and_no_ok_word_is_judged():
    reply = app_state(windows=[shown()])
    del reply["ok"]
    assert judge(reply).state == wp.PRESENT


def test_a_window_server_that_cannot_answer_says_so():
    def broken(_wid):
        raise OSError("no window server")
    v = asyncio.run(wp.of(Worker(app_state()), pid=812, app="T", window_id=1, server=broken))
    assert v.why == "the window server could not be asked"
