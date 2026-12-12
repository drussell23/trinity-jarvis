"""Where windows are, without a window manager: macOS's window server and the displays, yabai optional.

Live session 2026-11-27 (reports/2026-11-27-live-session-problems.md):
- L2: yabai was not loaded, so every leased window read UNKNOWN and Notes
  could not come back from JARVIS's display; the desktop truth listed no
  windows at all.
- L3: that UNKNOWN was said as "the screens may be asleep", and the planner
  chased caffeinate for ten rounds.

Now the truth lists windows from the window server (CGWindowList) when the
window manager cannot, each on the display its frame is on and no Space
guessed; a leased window's place is read the same way; and what cannot be
told is a closed reason, said as what it is.

No window server or display is touched: the listing and the displays are stand-ins.
"""
from __future__ import annotations

import asyncio
import types

import pytest

from backend.core import desktop_truth as dt
from backend.core import ghost_placement as gp
from backend.vision import ghost_persistence_manager as gpm

USER = dt.Display(id=1, name="Built-in", is_ghost=False, main=True, frame=(0, 0, 1440, 900),
                  visible=(0, 25, 1440, 875))
GHOST = dt.Display(id=21, name="JARVIS GHOST", is_ghost=True, main=False, frame=(1440, 0, 1920, 1080),
                   visible=(1440, 0, 1920, 1080))


def win(number, x, y, w=800, h=600, *, layer=0, onscreen=True, owner="Notes", pid=812, title="Groceries"):
    info = {"kCGWindowNumber": number, "kCGWindowLayer": layer, "kCGWindowOwnerName": owner,
            "kCGWindowOwnerPID": pid, "kCGWindowBounds": {"X": x, "Y": y, "Width": w, "Height": h},
            "kCGWindowIsOnscreen": onscreen}
    if title is not None:
        info["kCGWindowName"] = title
    return info


# ------------------------------------------------------------------ which display a frame is on
@pytest.mark.parametrize("frame, expected", [
    ((100, 100, 400, 300), USER), ((1500, 50, 400, 300), GHOST),
    ((1300, 100, 400, 300), GHOST),                                   # straddling: the centre decides
    ((-300, 100, 400, 300), USER),                                    # centre off both: the larger overlap
    ((5000, 5000, 10, 10), None), (None, None), ((), None), ((1, 2, 3), None),
])
def test_a_frame_is_on_the_display_that_holds_its_centre_else_the_one_it_overlaps_most(frame, expected):
    assert dt.display_containing(frame, (USER, GHOST)) == expected


def test_a_display_whose_frame_is_unknown_holds_nothing():
    blind = dt.Display(id=5, name="?", is_ghost=False, main=False, frame=None, visible=None)
    assert dt.display_containing((10, 10, 5, 5), (blind,)) is None


@pytest.mark.parametrize("record, frame", [
    ({"kCGWindowBounds": {"X": 1.4, "Y": 2.6, "Width": 300, "Height": 200}}, (1, 3, 300, 200)),
    ({"kCGWindowBounds": {"X": 1}}, None), ({}, None), (None, None),
    ({"kCGWindowBounds": {"X": "a", "Y": 0, "Width": 1, "Height": 1}}, None),
])
def test_a_window_server_record_gives_its_bounds_or_nothing(record, frame):
    assert dt.server_frame(record) == frame


# ------------------------------------------------------------------ the window server's list
def test_the_window_server_lists_apps_windows_each_on_its_display_and_no_space_is_guessed(monkeypatch):
    monkeypatch.setattr(dt, "_protected", lambda bundle: bundle == "com.1password.1password")
    listing = [win(1, 100, 100), win(2, 1500, 100, onscreen=False, title=None),
               win(3, 0, 0, layer=25, owner="Dock"), win(4, 10, 10, w=0), win(5, 200, 200, pid=99, title="Vault"),
               {"kCGWindowLayer": 0}]
    windows = dt.server_windows((USER, GHOST), {99: "com.1password.1password"}, listing=lambda: listing)
    assert [w.id for w in windows] == [1, 2, 5]                       # not the Dock, a 0-wide one, or no number
    first, second, vault = windows
    assert (first.display_id, first.reachable, first.space, first.title, first.app, first.pid) == (
        1, True, None, "Groceries", "Notes", 812)
    assert first.frame == (100, 100, 800, 600) and first.minimized is False
    assert (second.display_id, second.reachable, second.title) == (21, False, None)
    assert vault.title is None                                         # a protected app's title is withheld


def test_a_window_off_every_display_is_listed_with_no_display():
    windows = dt.server_windows((USER,), {}, listing=lambda: [win(9, 9000, 9000)])
    assert windows[0].display_id is None


class Watch:
    live = True

    def __init__(self, state):
        self.state = state

    def subscribe(self, callback):
        pass


class State:
    displays = [{"id": 1, "name": "Built-in", "main": True, "frame": [0, 0, 1440, 900], "visible": [0, 25, 1440, 875]},
                {"id": 21, "name": "JARVIS GHOST", "main": False, "frame": [1440, 0, 1920, 1080],
                 "visible": [1440, 0, 1920, 1080]}]
    screens_asleep = False
    running = [{"pid": 812, "bundle": "com.apple.notes"}]

    @staticmethod
    def is_jarviss(display):
        return display.get("name") == "JARVIS GHOST"


def truth_with(yabai, monkeypatch, listing):
    real = dt.server_windows
    monkeypatch.setattr(dt, "server_windows", lambda displays, bundles: real(displays, bundles, listing=listing))

    async def ask(*args, timeout=None):
        return yabai(args)

    async def restart(*a, **k):
        return None
    source = dt.DesktopTruthSource(ask=ask, watch=Watch(State()), restart=restart)
    monkeypatch.setattr(source, "_heal", lambda status: asyncio.sleep(0))
    return asyncio.run(source._build(source._generation))


def test_with_the_window_manager_down_the_truth_lists_the_window_servers_windows(monkeypatch):
    truth = truth_with(lambda args: dt.YabaiReply(dt.UNREACHABLE, error="refused"), monkeypatch,
                       lambda: [win(1, 1500, 100), win(2, 100, 100)])
    assert [(w.id, w.display_id, w.space) for w in truth.windows] == [(1, 21, None), (2, 1, None)]
    assert truth.ghost().id == 21
    assert any("window server" in why and "which Space is not" in why for why in truth.unknown)


def test_a_window_server_that_cannot_be_read_is_said_and_lists_nothing(monkeypatch):
    def broken():
        raise RuntimeError("no window server")
    truth = truth_with(lambda args: dt.YabaiReply(dt.UNREACHABLE, error="refused"), monkeypatch, broken)
    assert truth.windows == () and any("could not be read" in why for why in truth.unknown)


def test_with_the_window_manager_answering_its_windows_are_used_and_the_server_is_not_asked(monkeypatch):
    asked = []

    def listing():
        asked.append(1)
        return []

    def yabai(args):
        if "--windows" in args:
            return dt.YabaiReply(dt.OK, [{"id": 7, "app": "Notes", "space": 3, "display": 1, "is-visible": True,
                                          "pid": 812, "frame": {"x": 1, "y": 2, "w": 3, "h": 4}}])
        if "--displays" in args:
            return dt.YabaiReply(dt.OK, [{"id": 1, "index": 1, "spaces": [3]}, {"id": 21, "index": 2, "spaces": [9]}])
        return dt.YabaiReply(dt.OK, [{"index": 3, "display": 1, "is-visible": True}])
    truth = truth_with(yabai, monkeypatch, listing)
    assert [(w.id, w.space, w.display_id) for w in truth.windows] == [(7, 3, 1)] and asked == []


# ------------------------------------------------------------------ what a placement says when it cannot tell
def test_every_reason_a_place_cannot_be_told_is_a_placement_error_said_plainly():
    reasons = {gpm.WINDOW_SERVER_UNREADABLE, gpm.DISPLAYS_UNKNOWN, gpm.WINDOW_BOUNDS_UNKNOWN, gpm.OFF_EVERY_DISPLAY}
    assert {e.value for e in gp.PlacementError} == reasons
    for error in gp.PlacementError:
        assert error.said and "asleep" not in error.said


@pytest.mark.parametrize("why", sorted({gpm.WINDOW_SERVER_UNREADABLE, gpm.DISPLAYS_UNKNOWN,
                                         gpm.WINDOW_BOUNDS_UNKNOWN, gpm.OFF_EVERY_DISPLAY}))
def test_bringing_back_a_window_whose_place_cannot_be_told_says_why_and_never_asleep(monkeypatch, why):
    from backend.core import desktop_open, desktop_watch
    from backend.vision import ghost_persistence_manager

    record = types.SimpleNamespace(app_name="Notes", original_x=0, original_y=0, original_width=800,
                                   original_height=600)

    class Manager:
        async def get_all_window_states(self):
            return {"7": record}

        async def where(self, wid):
            return gpm.UNKNOWN, why

    class Desk:
        live = True
        state = types.SimpleNamespace(displays=[{"id": 1}], is_jarviss=lambda d: False)

    monkeypatch.setattr(ghost_persistence_manager, "get_persistence_manager", lambda: Manager())
    monkeypatch.setattr(desktop_watch, "get_desktop_watch", lambda: Desk())
    monkeypatch.setattr(desktop_open, "target_display", lambda state, s2: {"id": 1})

    async def truth(timeout=None):
        return dt.DesktopTruth()
    monkeypatch.setattr(dt, "bounded_truth", truth)
    monkeypatch.setattr(gp, "_seen_on", lambda actuator, display: None)
    outcomes = asyncio.run(gp.hand_back("Notes", actuator=object()))
    assert len(outcomes) == 1 and outcomes[0].ended == gp.REFUSED and outcomes[0].error == gp.PlacementError(why)
    assert gp.PlacementError(why).said in outcomes[0].summary and "asleep" not in outcomes[0].summary


# ------------------------------------------------------------------ the spatial context without yabai (L2)
def _manager(available):
    from backend.core import computer_use_bridge as cub
    manager = cub.SpatialAwarenessManager.__new__(cub.SpatialAwarenessManager)
    manager._context_cache, manager._cache_timestamp, manager._cache_ttl = None, 0.0, 5.0
    manager._app_location_cache = {}
    manager._yabai_detector = types.SimpleNamespace(is_available=lambda: available)
    return manager


def _desktop(monkeypatch, truth, front_window_id=2, live=True):
    from backend.core import desktop_watch

    async def bounded(timeout=None):
        return truth
    monkeypatch.setattr(dt, "bounded_truth", bounded)
    state = types.SimpleNamespace(window_id=front_window_id, app="Notes")
    monkeypatch.setattr(desktop_watch, "get_desktop_watch", lambda: types.SimpleNamespace(live=live, state=state))


TRUTH = dt.DesktopTruth(displays=(USER, GHOST), windows=(
    dt.Window(id=1, app="Safari", title="News", space=None, display_id=1, reachable=True, frame=(0, 0, 800, 600)),
    dt.Window(id=2, app="Notes", title="Groceries", space=None, display_id=21, reachable=True),
    dt.Window(id=3, app="Notes", title=None, space=None, display_id=21, reachable=False, minimized=True),
    dt.Window(id=4, app="Notes", title="sheet", space=None, display_id=21, reachable=True, root=False)))


def test_without_yabai_the_context_comes_from_the_window_server_and_no_space_is_guessed(monkeypatch):
    _desktop(monkeypatch, TRUTH)
    context = asyncio.run(_manager(False).get_current_context(force_refresh=True))
    assert context.current_space_id is None and context.total_spaces == 0 and context.app_locations == {}
    assert [(w.window_id, w.app_name, w.display_id, w.space_id) for w in context.spaces[0].windows] == [
        (1, "Safari", 1, None), (2, "Notes", 21, None), (3, "Notes", 21, None)]      # not the attached sheet
    assert context.total_windows == 3 and context.spaces[0].windows[0].frame == {"x": 0, "y": 0, "w": 800, "h": 600}
    assert (context.focused_app, context.focused_window.window_id, context.current_display_id) == ("Notes", 2, 21)
    third = context.spaces[0].windows[2]
    assert (third.title, third.is_visible, third.is_minimized) == ("", False, True)
    assert context.get_context_prompt().startswith("Current Space: unknown (no window manager is answering)")
    assert context.find_app("safari") == (None, 1)


def test_yabai_that_answers_no_spaces_falls_back_too(monkeypatch):
    _desktop(monkeypatch, TRUTH)
    manager = _manager(True)

    async def nothing(query):
        return None
    manager._run_yabai_query = nothing
    assert asyncio.run(manager.get_current_context(force_refresh=True)).focused_app == "Notes"


def test_with_no_watcher_the_front_app_is_not_made_up(monkeypatch):
    _desktop(monkeypatch, TRUTH, live=False)
    context = asyncio.run(_manager(False).get_current_context(force_refresh=True))
    assert context.focused_window is None and context.focused_app == "" and context.current_display_id is None


@pytest.mark.parametrize("truth", [None, dt.DesktopTruth()])
def test_with_nothing_read_there_is_no_context(monkeypatch, truth):
    _desktop(monkeypatch, truth)
    assert asyncio.run(_manager(False).get_current_context(force_refresh=True)) is None


def test_the_spatial_agent_reports_the_context_without_yabai(monkeypatch):
    from backend.neural_mesh.agents import spatial_awareness_agent as saa
    _desktop(monkeypatch, TRUTH)
    manager = _manager(False)
    agent = saa.SpatialAwarenessAgent.__new__(saa.SpatialAwarenessAgent)
    agent._context_queries, agent._last_context, agent._last_context_time = 0, None, 0.0
    agent.config = types.SimpleNamespace(context_cache_ttl_seconds=0)
    agent._proprioception = {"get_current_context": lambda: manager.get_current_context(force_refresh=True)}
    agent.knowledge_graph = None                          # nothing is stored
    result = asyncio.run(agent._get_spatial_context())
    assert result["proprioception_active"] is True and result["current_space_id"] is None
    assert result["focused_app"] == "Notes" and result["focused_window"]["display_id"] == 21


def test_the_one_unknown_space_is_the_focused_visible_one_and_the_context_is_cached(monkeypatch):
    read = []

    async def bounded(timeout=None):
        read.append(1)
        return TRUTH
    _desktop(monkeypatch, TRUTH)
    monkeypatch.setattr(dt, "bounded_truth", bounded)
    manager = _manager(False)
    first = asyncio.run(manager.get_current_context(force_refresh=True))
    assert (first.spaces[0].is_focused, first.spaces[0].is_visible) == (True, True)
    again = asyncio.run(manager.get_current_context())
    assert again is first and read == [1]                                  # within its time: not read again


# ------------------------------------------------------------------ the edges (gaps the first mutation run left)
@pytest.mark.parametrize("frame, expected", [
    ((1100, 100, 800, 300), GHOST),          # centre 1500 vs a fifth 1260: only the centre puts it on JARVIS's
    ((1040, 100, 800, 300), GHOST),          # centre exactly on the boundary, x=1440: the right-hand display's
    ((1039, 100, 800, 300), USER),           # a point left of it: the left-hand display's
    ((100, -300, 400, 600), USER),           # centre exactly on the top edge (y=0): still on it
    ((100, 750, 400, 300), USER),            # centre y=900 is past the user's bottom edge: overlap decides
    ((5000, 5000, 10, 10), None),            # overlaps nothing: no display, never the first one by default
])
def test_the_centre_and_the_edges_decide_exactly(frame, expected):
    assert dt.display_containing(frame, (USER, GHOST)) == expected


def test_windows_without_a_layer_or_one_point_wide_are_still_windows():
    listing = [{k: v for k, v in win(1, 100, 100).items() if k != "kCGWindowLayer"},
               win(2, 100, 100, w=1, h=1), win(3, 100, 100, h=0)]
    assert [w.id for w in dt.server_windows((USER,), {}, listing=lambda: listing)] == [1, 2]


def test_what_the_user_is_told_for_each_reason_a_place_is_unknown():
    assert {why.value: why.said for why in gp.PlacementError} == {
        "window_server_unreadable": "macOS's window server could not be asked where it is",
        "displays_unknown": "which display is which is not being reported right now",
        "window_bounds_unknown": "macOS gave no position for it",
        "off_every_display": "its position is on none of the displays"}


TOP = dt.Display(id=2, name="top", is_ghost=False, main=True, frame=(0, 0, 1440, 900), visible=(0, 0, 1440, 900))
BOTTOM = dt.Display(id=3, name="bottom", is_ghost=False, main=False, frame=(0, 900, 1440, 900),
                    visible=(0, 900, 1440, 900))


@pytest.mark.parametrize("frame, displays, expected", [
    ((100, 500, 400, 800), (TOP, BOTTOM), BOTTOM),       # stacked: centre y=900 is the lower display's
    ((-10, -10.5, 10.4, 11), (USER,), USER),              # off every display by its centre, 0.2 pt^2 over one
    ((5000, 100, 10, 10), (USER,), None),                 # level with a display, beside it: no overlap
    ((100, 5000, 10, 10), (USER,), None),                 # in line with it, below it: no overlap
])
def test_a_display_is_chosen_on_both_axes_and_by_any_real_overlap(frame, displays, expected):
    assert dt.display_containing(frame, displays) == expected
