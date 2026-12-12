"""What JARVIS opens for the user is where the user can see it (2026-11-13:
Notes opened on JARVIS's own virtual display; the hands, the eyes and the
user all looked for it on the user's screen)."""
from __future__ import annotations

import asyncio

from backend.core import desktop_open as d
from backend.core import desktop_watch as dw

MAIN = {"id": 1, "name": "Built-in Retina Display", "frame": [0, 0, 1440, 900], "visible": [0, 30, 1440, 799],
        "main": True}
GHOST = {"id": 7, "name": "JARVIS_GHOST", "frame": [1440, 0, 2560, 1440], "visible": [1440, 0, 2560, 1440],
         "main": False}
SIDE = {"id": 2, "name": "DELL U2720Q", "frame": [-1920, 0, 1920, 1080], "visible": [-1920, 25, 1920, 1055],
        "main": False}


def state(app, frame, displays=(MAIN, GHOST), pid=5, wid=9, window="W"):
    s, _ = dw.apply(None, {"event": "state", "app": app, "pid": pid, "bundle": f"com.x.{app.lower()}",
                           "window": window, "window_id": wid, "frame": frame, "displays": list(displays)})
    return s


# ---------------------------------------------------------------- whose display
def test_jarviss_own_display_is_not_the_users():
    s = state("Notes", [2000, 300, 800, 600], displays=(MAIN, GHOST, SIDE))
    assert [x["name"] for x in s.user_displays()] == ["Built-in Retina Display", "DELL U2720Q"]
    assert s.on_user_display([2000, 300, 800, 600]) is False            # on the ghost display
    assert s.on_user_display([100, 100, 800, 600]) is True
    assert s.on_user_display([-1000, 100, 800, 600]) is True             # the user's other screen
    assert s.on_user_display([5000, 5000, 100, 100]) is False            # off every display
    assert state("Notes", None).on_user_display(None) is None
    assert state("Notes", [1, 1, 1, 1], displays=()).on_user_display([1, 1, 1, 1]) is None


def test_a_display_change_carries_the_new_displays():
    s = state("Notes", [0, 0, 10, 10], displays=(MAIN,))
    s2, _ = dw.apply(s, {"event": "displays_changed", "displays": [MAIN, GHOST]})
    assert len(s2.displays) == 2 and s2.app == "Notes"


# ---------------------------------------------------------------- opening, then placing
class World:
    def __init__(self, monkeypatch, before, after_events, place_reply=None):
        self.watch = dw.DesktopWatch()
        self.watch.state, self.watch._live = before, True
        monkeypatch.setattr(self.watch, "start", lambda: True)
        monkeypatch.setattr(dw, "_WATCH", self.watch)
        self.after = list(after_events)
        self.placed = []
        self.asked = []
        reply = place_reply
        opened = self.after[-1] if self.after else None

        class Actuator:
            async def request(inner, cmd, **_k):
                if cmd["cmd"] == "app_state":           # what the app is showing: not told here, so the
                    return {"ok": False, "error": "no stand-in"}    # window itself is asked for (as before)
                if cmd["cmd"] == "ax_window":           # where the app's window is, asked directly
                    self.asked.append(cmd)
                    if opened is None:
                        return {"ok": False, "error": "it has no window"}
                    return {"ok": True, "pid": opened.pid, "window": opened.window, "window_id": opened.window_id,
                            "frame": list(opened.frame) if opened.frame else None}
                self.placed.append(cmd)
                return reply if reply is not None else {"ok": True, "frame": cmd["frame"]}
        from backend.ghost_hands import silent_actuator as sa
        monkeypatch.setattr(sa.SilentActuator, "get_instance", classmethod(lambda cls: Actuator()))
        monkeypatch.setenv("JARVIS_OPEN_WINDOW_WAIT_S", "1")
        self.yabai = []

        async def no_yabai(args, *, act=False):           # this host's window manager: none
            self.yabai.append(args)
            return None
        monkeypatch.setattr(d, "_yabai", no_yabai)
        self.ran = []

        async def run(argv, timeout):                     # LaunchServices: a stand-in, never the real `open`
            self.ran.append(list(argv))
            return 0, ""
        monkeypatch.setattr(d, "_run", run)

    async def open(self, app=""):
        async def opener():
            for s in self.after:                      # the app comes forward as it opens
                asyncio.get_running_loop().call_later(
                    0.02, lambda s=s: (setattr(self.watch, "state", s),
                                       self.watch._deliver(dw.DesktopEvent(dw.APP_ACTIVATED, s, None))))
            return d.OpenOutcome(True, "app", app or "Notes", app or "Notes", "open -a")
        return await d._opened_where_seen_macos(opener(), app)


def test_a_window_opened_on_jarviss_display_is_moved_to_the_users(monkeypatch):
    before = state("Terminal", [0, 30, 1440, 799], pid=1, wid=1)
    world = World(monkeypatch, before, [state("Notes", [1800, 200, 1432, 790])])
    out = asyncio.run(world.open("Notes"))
    assert out.in_front is True and out.window == "W"
    [cmd] = [c for c in world.placed if c["cmd"] == "ax_place"]
    assert cmd["pid"] == 5
    x, y, w, h = cmd["frame"]
    assert (w, h) == (1432, 790) and 0 <= x and x + w <= 1440 and 30 <= y and y + h <= 30 + 799


def test_a_window_too_big_for_the_users_display_is_fitted_to_its_visible_area(monkeypatch):
    before = state("Terminal", [0, 30, 1440, 799], pid=1, wid=1)
    world = World(monkeypatch, before, [state("Notes", [1600, 0, 2400, 1400])])
    asyncio.run(world.open("Notes"))
    assert [c for c in world.placed if c["cmd"] == "ax_place"][0]["frame"] == [0, 30, 1440, 799]


def test_it_goes_to_the_display_the_user_was_working_on(monkeypatch):
    before = state("Terminal", [-1800, 100, 1000, 700], displays=(MAIN, GHOST, SIDE), pid=1, wid=1)
    world = World(monkeypatch, before, [state("Notes", [2000, 200, 800, 600], displays=(MAIN, GHOST, SIDE))])
    asyncio.run(world.open("Notes"))
    x, y, w, h = [c for c in world.placed if c["cmd"] == "ax_place"][0]["frame"]
    assert -1920 <= x and x + w <= 0                                     # on the side display


def test_a_window_already_on_the_users_display_is_left_where_it_is(monkeypatch):
    world = World(monkeypatch, state("Terminal", [0, 30, 700, 700], pid=1, wid=1),
                  [state("Notes", [4, 35, 1432, 790])])
    out = asyncio.run(world.open("Notes"))
    assert out.in_front is True and not world.placed and not world.yabai


def test_a_window_that_cannot_be_moved_is_reported_out_of_sight(monkeypatch):
    world = World(monkeypatch, state("Terminal", [0, 30, 700, 700], pid=1, wid=1),
                  [state("Notes", [1800, 200, 800, 600])], place_reply={"ok": False, "error": "refused"})
    out = asyncio.run(world.open("Notes"))
    assert out.in_front is False and world.placed
    assert "could not be brought to the front" in out.describe()      # never "Opened" as if seen


def test_nothing_seen_in_front_leaves_the_opens_own_word(monkeypatch):
    world = World(monkeypatch, state("Terminal", [0, 30, 700, 700], pid=1, wid=1), [])
    out = asyncio.run(world.open("Notes"))
    assert out.ok and out.in_front is None and not world.placed


def test_without_the_watch_nothing_changes(monkeypatch):
    monkeypatch.setenv("JARVIS_DESKTOP_WATCH_ENABLED", "false")
    dw.reset_for_tests()

    class Untold:                                       # ...and the app cannot be asked what it shows
        async def request(self, cmd, **_k):
            return {"ok": False, "error": "no stand-in"}
    from backend.ghost_hands import silent_actuator as sa
    monkeypatch.setattr(sa.SilentActuator, "get_instance", classmethod(lambda cls: Untold()))

    async def opener():
        return d.OpenOutcome(True, "app", "Notes", "Notes", "open -a")
    out = asyncio.run(d._opened_where_seen_macos(opener(), "Notes"))
    assert out.ok and out.in_front is None


def test_the_hands_and_the_watcher_choose_the_same_window():
    """One rule for which window is the app's (never a hidden helper)."""
    import inspect
    from backend.ghost_hands import cgevent_worker, desktop_watcher
    assert "from backend.ghost_hands.ax_windows import window_of" in inspect.getsource(cgevent_worker)
    assert "from backend.ghost_hands.ax_windows import describe" in inspect.getsource(desktop_watcher)
    assert "from backend.ghost_hands.ax_windows import describe" in inspect.getsource(cgevent_worker)



# ---------------------------------------------------------------- through the window manager that owns it
def _yabai_world(monkeypatch, *, tiles=True, display_move_ok=True, seen_after_move=True, retile_sends_back=False):
    """yabai on this host: it tiles the window (or not), and moves it to a
    display (or refuses: the display shows a full-screen app)."""
    calls = []
    where = {"display": 2, "floating": not tiles}
    watch = dw.DesktopWatch()
    watch._live = True
    monkeypatch.setattr(dw, "_WATCH", watch)
    monkeypatch.setenv("JARVIS_OPEN_WINDOW_WAIT_S", "0.5")
    placed_frame = [10, 40, 800, 600]

    async def yabai(args, *, act=False):
        calls.append(args)
        if args[:3] == ["-m", "query", "--windows"]:
            return '{"is-floating": %s, "is-native-fullscreen": false, "display": %d, "is-visible": true}' % (
                "true" if where["floating"] else "false", where["display"])
        if args[-2:] == ["--toggle", "float"]:
            where["floating"] = not where["floating"]
            if not where["floating"] and retile_sends_back:
                where["display"] = 2                          # re-tiled into its old Space
            return ""
        if args[:3] == ["-m", "query", "--displays"]:
            return '[{"id": 1, "index": 1}, {"id": 7, "index": 2}]'
        if "--display" in args:
            if not display_move_ok:
                return None                                   # "can not move window to a macOS fullscreen space!"
            if seen_after_move:
                asyncio.get_running_loop().call_later(0.02, lambda: watch._deliver(dw.DesktopEvent(
                    dw.WINDOW_CHANGED, setattr(watch, "state", state("Notes", placed_frame)) or watch.state, None)))
            return ""
        return ""
    monkeypatch.setattr(d, "_yabai", yabai)
    ax = []

    class Actuator:
        async def request(self, cmd, **_k):
            ax.append(cmd)
            if cmd["cmd"] == "ax_place":
                where["display"] = 1                          # moved onto the user's display
            return {"ok": True, "frame": placed_frame}
    from backend.ghost_hands import silent_actuator as sa
    monkeypatch.setattr(sa.SilentActuator, "get_instance", classmethod(lambda cls: Actuator()))
    shown = []

    async def run(argv, timeout):
        shown.append(argv)
        return 0, ""
    monkeypatch.setattr(d, "_run", run)
    return calls, ax, shown


def test_a_window_yabai_tiles_is_moved_by_yabai_and_brought_into_sight(monkeypatch):
    calls, ax, shown = _yabai_world(monkeypatch)
    stray = state("Notes", [1800, 200, 1432, 790])
    frame = asyncio.run(d.place_window(stray, None))
    assert frame == [10, 40, 800, 600] and not ax                       # yabai moved it, not Accessibility
    assert ["-m", "window", "9", "--display", "1"] in calls
    assert ["-m", "window", "9", "--focus"] in calls                   # its Space shown


def test_behind_a_full_screen_app_yabai_lets_go_it_is_moved_then_tiled_again(monkeypatch):
    calls, ax, _ = _yabai_world(monkeypatch, display_move_ok=False)
    frame = asyncio.run(d.place_window(state("Notes", [1800, 200, 1432, 790]), None))
    assert frame == [10, 40, 800, 600] and [c["cmd"] for c in ax] == ["ax_place"]
    floats = [c for c in calls if c[-2:] == ["--toggle", "float"]]
    assert len(floats) == 2                                            # let go, then tiled again: layout kept


def test_a_window_re_tiled_back_into_its_old_space_is_kept_floating_where_it_is_seen(monkeypatch):
    calls, ax, _ = _yabai_world(monkeypatch, display_move_ok=False, retile_sends_back=True)
    frame = asyncio.run(d.place_window(state("Notes", [1800, 200, 1432, 790]), None))
    assert frame == [10, 40, 800, 600]
    assert [c["cmd"] for c in ax] == ["ax_place", "ax_place"]          # moved again after the re-tile sent it back
    assert len([c for c in calls if c[-2:] == ["--toggle", "float"]]) == 3


def test_a_window_yabai_does_not_tile_is_moved_through_accessibility(monkeypatch):
    calls, ax, _ = _yabai_world(monkeypatch, tiles=False)
    frame = asyncio.run(d.place_window(state("Notes", [1800, 200, 1432, 790]), None))
    assert frame and [c["cmd"] for c in ax] == ["ax_place"] and not [c for c in calls if "--display" in c]


def test_a_move_that_does_not_end_on_the_users_display_is_no_success(monkeypatch):
    calls, ax, _ = _yabai_world(monkeypatch, seen_after_move=False, display_move_ok=True)
    from backend.ghost_hands import silent_actuator as sa

    class Back:
        async def request(self, cmd, **_k):
            return {"ok": True, "frame": [1500, 100, 800, 600]}           # still on the ghost display
    monkeypatch.setattr(sa.SilentActuator, "get_instance", classmethod(lambda cls: Back()))
    assert asyncio.run(d.place_window(state("Notes", [1800, 200, 1432, 790]), None)) is None



def test_a_named_apps_window_is_asked_for_not_waited_for(monkeypatch):
    """Opening Notes while it was already in front on the ghost display
    brought FINDER forward; waiting for Notes to come to the front ran out
    its 10 s (2026-11-13). Its window is asked for directly."""
    monkeypatch.setenv("JARVIS_OPEN_WINDOW_WAIT_S", "5")
    world = World(monkeypatch, state("Notes", [1800, 200, 1432, 790], pid=5, wid=9),
                  [state("Notes", [1800, 200, 1432, 790])])
    world.after = [state("Finder", [0, 0, 4000, 1440], pid=2, wid=None)]     # what macOS brings forward
    import time
    t0 = time.monotonic()
    out = asyncio.run(world.open("Notes"))
    assert time.monotonic() - t0 < 2 and out.in_front is True
    assert world.asked == [{"cmd": "ax_window", "app": "Notes"}]
    assert [c for c in world.placed if c["cmd"] == "ax_place"][0]["pid"] == 5
    assert world.ran == [["open", "-b", "com.x.notes"]]       # no yabai: shown through LaunchServices


def test_an_open_with_no_known_app_waits_for_what_comes_forward(monkeypatch):
    world = World(monkeypatch, state("Terminal", [0, 30, 700, 700], pid=1, wid=1),
                  [state("Safari", [1800, 200, 900, 700], pid=7, wid=70)])
    out = asyncio.run(world.open(""))
    assert out.in_front is True and not world.asked
    assert [c for c in world.placed if c["cmd"] == "ax_place"][0]["pid"] == 7
    assert world.ran == [["open", "-b", "com.x.safari"]]
