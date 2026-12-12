"""A window moves to another display through the one placement path
(live-session problem 4).

2026-11-24 22:13: "move the TextEdit window that I'm seeing to your virtual
display". No action could do it, so the planner wrote Python/Quartz shell
commands eight times -- each failing -- until the task's budget ran out.
The machinery existed (``ghost_placement``: leased moves to JARVIS's display
and back, the window manager that owns a window, a confirmation by asking
the app); the planner had no action for it. ``move_window`` is that action,
for any display: the user's other screen, or JARVIS's own.

Nothing here moves a real window: the desktop, the worker and yabai are
stand-ins.
"""
from __future__ import annotations

import asyncio
import types
from typing import Any, Dict, List

import pytest

from backend.core import desktop_truth as dt
from backend.core import desktop_watch as dw
from backend.core import ghost_placement as gp
from backend.core.own_hardware import ghost_display_name

BUILT_IN = {"id": 1, "name": "Built-in Retina Display", "main": True, "frame": [0, 0, 1500, 1000],
            "visible": [0, 25, 1500, 975]}
LG = {"id": 3, "name": "LG HDR 4K", "main": False, "frame": [1500, 0, 3000, 2000], "visible": [1500, 0, 3000, 2000]}
GHOST = {"id": 2, "name": ghost_display_name(), "main": False, "frame": [9000, 0, 1920, 1080],
         "visible": [9000, 0, 1920, 1080]}


class Worker:
    """The CGEvent worker: TextEdit's windows, where the app says they are."""

    def __init__(self, windows: Dict[int, Dict[str, Any]], *, moves: bool = True) -> None:
        self.windows, self.moves = windows, moves
        self.sent: List[Dict[str, Any]] = []

    async def request(self, cmd, *, timeout=None):
        self.sent.append(dict(cmd))
        if cmd["cmd"] == "ax_window":
            if cmd.get("all"):
                return {"ok": True, "pid": 88, "windows": [{"window_id": wid, **w} for wid, w in self.windows.items()]}
            wid = cmd.get("window_id", next(iter(self.windows)))
            w = self.windows.get(wid)
            return {"ok": True, "pid": 88, "window_id": wid, **w} if w else {"ok": False}
        if cmd["cmd"] == "ax_place":
            wid = cmd.get("window_id")
            if self.moves and wid in self.windows:
                self.windows[wid]["frame"] = [int(v) for v in cmd["frame"]]
            return {"ok": True, "frame": list(self.windows[wid]["frame"])} if wid in self.windows else {"ok": False}
        return {"ok": True}


@pytest.fixture
def desk(monkeypatch):
    from backend.ghost_hands.silent_actuator import SilentActuator

    worker = Worker({501: {"window": "Untitled", "frame": [100, 125, 750, 475]},
                     502: {"window": "notes.txt", "frame": [200, 225, 600, 400]}})
    truths: List[Any] = [dt.DesktopTruth()]

    async def bounded(timeout=None):
        return truths[0]

    async def yabai(*args, **_):
        return dt.YabaiReply(status=dt.OK, data={"is-floating": True})
    monkeypatch.setattr(SilentActuator, "get_instance", lambda: worker)
    watch = types.SimpleNamespace(live=True, state=dw.DesktopState(displays=(BUILT_IN, LG, GHOST), running=()))
    monkeypatch.setattr(dw, "get_desktop_watch", lambda: watch)
    monkeypatch.setattr(dt, "bounded_truth", bounded)
    monkeypatch.setattr(dt, "yabai_ask", yabai)
    monkeypatch.setenv("JARVIS_GHOST_PLACE_CONFIRM_S", "0.2")
    return types.SimpleNamespace(worker=worker, watch=watch, truths=truths)


def move(**kw):
    return asyncio.run(gp.to_display("TextEdit", **kw))


# ---------------------------------------------------------------- between the user's displays
def test_a_window_moves_to_the_users_other_display_in_proportion_and_is_confirmed_there(desk):
    out = move(display="LG")
    assert out.ended == gp.PLACED and out.window_id == 501
    assert out.summary == 'TextEdit is on "LG HDR 4K" now'
    # In proportion, visible area to visible area: 100 of 1500 across is 200 of
    # 3000; 100 of 975 down (below the menu bar) is 205 of 2000; half as wide.
    assert desk.worker.windows[501]["frame"] == out.frame == [1700, 205, 1500, 974]
    [place] = [c for c in desk.worker.sent if c["cmd"] == "ax_place"]
    assert place["window_id"] == 501 and place["pid"] == 88


def test_a_window_already_there_is_said_so_and_not_moved(desk):
    out = move(display="Built-in Retina Display")
    assert out.ended == gp.ALREADY and not [c for c in desk.worker.sent if c["cmd"] == "ax_place"]


def test_a_move_that_did_not_land_is_a_failure_never_a_claim(desk):
    desk.worker.moves = False
    out = move(display="LG HDR 4K")
    assert out.ended == gp.FAILED and "did not end on" in out.summary


def test_the_window_is_chosen_by_its_title(desk):
    out = move(display="LG", window="notes")
    assert out.ok and out.window_id == 502
    [place] = [c for c in desk.worker.sent if c["cmd"] == "ax_place"]
    assert place["pid"] == 88 and place["window_id"] == 502                     # its process, from the listing
    none = move(display="LG", window="report")
    assert none.ended == gp.FAILED and '"Untitled"' in none.summary and '"notes.txt"' in none.summary
    desk.worker.windows[503] = {"window": "notes.txt", "frame": [0, 25, 100, 100]}
    several = move(display="LG", window="notes.txt")
    assert several.ended == gp.FAILED and "say which one" in several.summary


# ---------------------------------------------------------------- which display
def test_a_display_is_named_as_the_desktop_lists_it_and_never_guessed(desk):
    state = desk.watch.state
    assert gp.display_named(state, "lg")[0] == LG
    assert gp.display_named(state, "built in")[0] == BUILT_IN
    none, why = gp.display_named(state, "projector")
    assert none is None and '"Built-in Retina Display" (main)' in why and '"LG HDR 4K"' in why
    assert "my own display" in why
    assert gp.display_named(state, "retina display")[0] == BUILT_IN        # the one whose name has those words
    assert gp.display_named(state, ghost_display_name())[0] is None        # JARVIS's is not one of the user's


def test_one_place_must_be_said(desk):
    assert move().ended == gp.REFUSED
    assert move(display="LG", jarvis=True).ended == gp.REFUSED
    assert move(display="projector").ended == gp.REFUSED


def test_two_displays_a_name_could_be_are_asked_about(desk):
    desk.watch.state = dw.DesktopState(displays=(BUILT_IN, LG, {**LG, "id": 4, "name": "LG UltraFine"}, GHOST),
                                       running=())
    out = move(display="LG")
    assert out.ended == gp.REFUSED and "say which one" in out.summary


# ---------------------------------------------------------------- JARVIS's own display, both ways
def test_to_jarvis_display_goes_the_leased_way_with_the_users_word_as_consent(desk, monkeypatch):
    asked = {}

    async def to_ghost(app, *, consent=None, pid=None, window=None, target=None, actuator=None):
        asked.update(app=app, consent=consent, pid=pid, window=window["window_id"])
        return gp.Placement(gp.PLACED, app, f"{app} is on my display", pid, window["window_id"], [9000, 0, 1, 1])
    monkeypatch.setattr(gp, "to_ghost", to_ghost)
    out = move(jarvis=True)
    assert out.ok and asked == {"app": "TextEdit", "consent": gp.NAMED, "pid": 88, "window": 501}


def test_from_jarvis_display_to_a_named_one_of_theirs_is_handed_back_there(desk, monkeypatch):
    desk.worker.windows[501]["frame"] = [9100, 100, 800, 500]
    asked = {}

    async def hand_back(app=None, *, window_id=None, actuator=None, to=None):
        asked.update(app=app, window_id=window_id, to=to)
        return [gp.Placement(gp.PLACED, app, f"{app} is back on your screen", 88, window_id, [1, 2, 3, 4]),
                gp.Placement(gp.FAILED, app, "dialog stayed", 88, 777, serves=window_id)]
    monkeypatch.setattr(gp, "hand_back", hand_back)
    out = move(display="LG")
    assert asked == {"app": "TextEdit", "window_id": 501, "to": LG}
    assert out.ok and out.summary == 'TextEdit is on "LG HDR 4K" now'


def test_hand_back_goes_to_the_display_it_is_given(desk, monkeypatch):
    from backend.vision import ghost_persistence_manager as gpm
    desk.worker.windows[501]["frame"] = [9100, 100, 800, 500]

    class Manager:
        async def get_all_window_states(self):
            return {501: types.SimpleNamespace(app_name="TextEdit", original_x=100, original_y=125,
                                               original_width=750, original_height=475)}

        async def where_is(self, wid):
            return gpm.ON_GHOST

        async def where(self, wid):
            from backend.vision import ghost_persistence_manager as _gpm
            found = await self.where_is(wid)
            return found, (_gpm.DISPLAYS_UNKNOWN if found == _gpm.UNKNOWN else "")

        async def record_return(self, wid):
            return True
    monkeypatch.setattr(gpm, "get_persistence_manager", lambda: Manager())
    [back] = asyncio.run(gp.hand_back("TextEdit", window_id=501, to=LG))
    assert back.ended == gp.PLACED and dw.DesktopState(displays=(BUILT_IN, LG, GHOST)).display_of(
        tuple(back.frame)) == LG
    desk.worker.windows[501]["frame"] = [9100, 100, 800, 500]
    [default] = asyncio.run(gp.hand_back("TextEdit", window_id=501, to=GHOST))     # never "back" onto JARVIS's
    assert default.ended == gp.PLACED and dw.DesktopState(displays=(BUILT_IN, LG, GHOST)).display_of(
        tuple(default.frame)) == BUILT_IN                                         # the user's own, as by default


# ---------------------------------------------------------------- what cannot be done
def test_a_window_on_a_space_not_in_view_is_refused_and_the_screen_never_switched(desk):
    desk.truths[0] = dt.DesktopTruth(windows=(dt.Window(id=501, app="TextEdit", title="Untitled", space=4,
                                                        display_id=1, reachable=False),))
    out = move(display="LG")
    assert out.ended == gp.REFUSED and "Space 4" in out.summary and "window of my own" not in out.summary
    assert not [c for c in desk.worker.sent if c["cmd"] == "ax_place"]


def test_without_the_desktop_watched_nothing_is_moved(desk):
    desk.watch.live = False
    assert move(display="LG").ended == gp.REFUSED


def test_a_dialog_that_stayed_behind_is_said(desk, monkeypatch):
    async def dependents(truth, wid, leased, app, here, dest, state, seen):
        return [gp.Placement(gp.FAILED, app, 'TextEdit\'s dialog stayed on "Built-in Retina Display"', 88, 777,
                             serves=wid)]
    monkeypatch.setattr(gp, "_dependents_back", dependents)
    out = move(display="LG")
    assert out.ok and out.summary.endswith('but TextEdit\'s dialog stayed on "Built-in Retina Display"')


def test_a_dependent_left_on_one_of_the_users_displays_is_said_by_its_name():
    state = dw.DesktopState(displays=(BUILT_IN, LG, GHOST))
    assert gp._display_said(state, BUILT_IN) == '"Built-in Retina Display"'
    assert gp._display_said(state, GHOST) == "my display" and gp._display_said(state, None) == "my display"


# ---------------------------------------------------------------- the planner's action
def test_the_planner_has_move_window_and_a_shell_refusal_points_at_it():
    from backend.core import input_takeover
    from backend.core.action_contract import declared_actions
    from backend.core.agent_bindings import binding_for_capability, effect_of
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator

    contract = declared_actions(RuntimeTaskOrchestrator)["move_window"]
    assert set(contract.schema()["properties"]) == {"app_name", "display", "jarvis_display", "window"}
    assert contract.one_of == ("display", "jarvis_display") and contract.names == {"app_name": "app",
                                                                                   "window": "window"}
    assert "never a shell command" in contract.summary
    bound = binding_for_capability("move_window")
    assert bound is not None and bound.route == "move_window" and effect_of("move_window") == "acts"
    assert RuntimeTaskOrchestrator._DESKTOP_ROUTES["move_window"] == "_dispatch_to_move_window"
    assert "move_window" in input_takeover.REDIRECT


def test_the_planners_step_reaches_the_placement_with_its_arguments(monkeypatch):
    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator
    asked = {}

    async def to_display(app, *, display=None, jarvis=False, window=None, actuator=None):
        asked.update(app=app, display=display, jarvis=jarvis, window=window)
        return gp.Placement(gp.PLACED, app, f"{app} is on my display", 88, 501)
    monkeypatch.setattr(gp, "to_display", to_display)
    step = {"args": {"app_name": "TextEdit", "jarvis_display": True}}
    out = asyncio.run(RuntimeTaskOrchestrator._dispatch_to_move_window(object.__new__(RuntimeTaskOrchestrator),
                                                                        "move it", step))
    assert asked == {"app": "TextEdit", "display": None, "jarvis": True, "window": None}
    asyncio.run(RuntimeTaskOrchestrator._dispatch_to_move_window(
        object.__new__(RuntimeTaskOrchestrator), "move it",
        {"args": {"app_name": "TextEdit", "display": " LG ", "jarvis_display": "false", "window": " notes "}}))
    assert asked == {"app": "TextEdit", "display": "LG", "jarvis": False, "window": "notes"}   # only a real true
    assert out == {"success": True, "result": "TextEdit is on my display", "app": "TextEdit",
                   "ended": gp.PLACED, "window_id": 501}
    nothing = asyncio.run(RuntimeTaskOrchestrator._dispatch_to_move_window(
        object.__new__(RuntimeTaskOrchestrator), "move it", {"args": {}}))
    assert nothing["success"] is False


def test_a_window_the_window_server_cannot_name_is_not_moved(desk, monkeypatch):
    async def window(actuator, app, pid, window_id=None):
        return {"ok": True, "pid": 88, "window_id": None, "frame": [100, 125, 750, 475]}
    monkeypatch.setattr(gp, "_window", window)
    out = move(display="LG")
    assert out.ended == gp.FAILED and not [c for c in desk.worker.sent if c["cmd"] == "ax_place"]


def test_the_confirmation_is_the_app_putting_its_window_on_that_display(desk):
    state = dw.DesktopState(displays=(BUILT_IN, LG, GHOST), app="TextEdit", pid=88, window_id=501)
    on_lg = gp._seen_on(desk.worker, LG)
    assert asyncio.run(on_lg(state)) is None                                    # still on the Built-in
    desk.worker.windows[501]["frame"] = [1600, 100, 800, 600]
    assert asyncio.run(on_lg(state)) == [1600, 100, 800, 600]
