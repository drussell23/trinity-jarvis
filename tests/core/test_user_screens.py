"""The user's screens keep their mode when JARVIS's own display comes and goes.

2026-11-16 20:01: launching BetterDisplay -- nothing else sent -- changed the
user's built-in screen from 1440x900 at 2x to 1920x1200 at 1x: macOS applied
the modes it had stored for the set "built-in + JARVIS GHOST". The user: "i
want the screen to stay the same even when it is using the BetterDisplay".
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Tuple


from backend.core import desktop_watch as dw
from backend.system import user_screens as us

BUILT_IN, GHOST, EXTERNAL = 1, 28, 5
RETINA: us.Mode = (1440, 900, 2.0)
LOW: us.Mode = (1920, 1200, 1.0)


def _display(display_id: int, name: str, mode: Optional[us.Mode], main: bool = False) -> Dict[str, Any]:
    width, height, scale = mode if mode is not None else (1920, 1080, None)
    return {"id": display_id, "name": name, "main": main, "frame": (0, 0, width, height),
            "visible": (0, 0, width, height), "scale": scale}


def _state(built_in: Optional[us.Mode] = RETINA, *, ghost: bool = False, external: bool = False) -> dw.DesktopState:
    displays = [_display(BUILT_IN, "Color LCD", built_in, main=True)]
    if ghost:
        displays.append(_display(GHOST, "JARVIS GHOST", (1920, 1080, 1.0)))
    if external:
        displays.append(_display(EXTERNAL, "DELL U2720Q", (2560, 1440, 2.0)))
    return dw.DesktopState(displays=tuple(displays))


class _World:
    """A keeper whose clock and CoreGraphics are the test's."""

    def __init__(self, *, accepts: bool = True) -> None:
        self.now, self.applied, self.accepts = 1000.0, [], accepts
        self.applied: List[Tuple[int, us.Mode]]

        async def apply(display_id: int, mode: us.Mode) -> bool:
            self.applied.append((display_id, mode))
            return self.accepts
        self.keeper = us.UserScreenKeeper(apply=apply, clock=lambda: self.now)

    def changed(self, previous: dw.DesktopState, state: dw.DesktopState, *, after: float = 0.1) -> None:
        self.now += after
        asyncio.run(self.keeper.on_event(dw.DesktopEvent(dw.DISPLAYS_CHANGED, state, previous)))


def test_the_users_screen_is_put_back_when_the_ghost_attaching_changed_it():
    world = _World()
    world.changed(_state(RETINA), _state(LOW, ghost=True))
    assert world.applied == [(BUILT_IN, RETINA)] and world.keeper.restored == 1


def test_it_is_put_back_whichever_change_macos_reports_first():
    """One reconfiguration arrives as several events, in no fixed order."""
    mode_first = _World()
    mode_first.changed(_state(RETINA), _state(LOW))                       # the mode, before the display
    assert mode_first.applied == []
    mode_first.changed(_state(LOW), _state(LOW, ghost=True))
    assert mode_first.applied == [(BUILT_IN, RETINA)]

    display_first = _World()
    display_first.changed(_state(RETINA), _state(RETINA, ghost=True))
    display_first.changed(_state(RETINA, ghost=True), _state(LOW, ghost=True))
    assert display_first.applied == [(BUILT_IN, RETINA)]


def test_the_ghost_detaching_is_kept_the_same_way():
    world = _World()
    world.changed(_state(RETINA, ghost=True), _state(LOW))
    assert world.applied == [(BUILT_IN, RETINA)]


def test_putting_it_back_is_done_once_not_on_its_own_echo():
    world = _World()
    world.changed(_state(RETINA), _state(LOW, ghost=True))
    world.changed(_state(LOW, ghost=True), _state(RETINA, ghost=True))    # macOS reporting the restore
    assert world.applied == [(BUILT_IN, RETINA)]


def test_a_mode_the_user_chose_is_theirs():
    world = _World()
    world.changed(_state(RETINA, ghost=True), _state(LOW, ghost=True))    # no display came or went
    assert world.applied == []
    # ...and it is what is kept from then on: the ghost leaving later must not undo it.
    world.changed(_state(LOW, ghost=True), _state(RETINA), after=us.settle_s() + 1)
    assert world.applied == [(BUILT_IN, LOW)]


def test_what_macos_does_for_the_users_own_monitor_is_left_alone():
    world = _World()
    world.changed(_state(RETINA), _state(LOW, external=True))
    world.changed(_state(RETINA), _state(LOW, ghost=True, external=True), after=us.settle_s() + 1)   # both at once
    assert world.applied == []


def test_a_change_after_the_reconfiguration_settled_is_not_undone():
    world = _World()
    world.changed(_state(RETINA), _state(RETINA, ghost=True))
    world.changed(_state(RETINA, ghost=True), _state(LOW, ghost=True), after=us.settle_s() + 1)
    assert world.applied == []


def test_a_mode_that_was_not_reported_is_never_assumed():
    world = _World()
    world.changed(_state(None), _state(LOW, ghost=True))                  # before: scale unknown
    world.changed(_state(RETINA), _state(None, ghost=True), after=us.settle_s() + 1)   # after: scale unknown
    assert world.applied == []


def test_screens_asleep_is_not_the_ghost_leaving():
    asleep = dw.DesktopState(displays=())
    assert us.only_jarviss_display_came_or_went(_state(RETINA, ghost=True), asleep) is False
    assert us.only_jarviss_display_came_or_went(_state(RETINA), _state(RETINA, ghost=True)) is True
    assert us.only_jarviss_display_came_or_went(_state(RETINA), _state(RETINA)) is False
    assert us.only_jarviss_display_came_or_went(None, _state(RETINA, ghost=True)) is False


def test_a_mode_macos_refuses_is_said_and_tried_again_on_the_next_report(caplog):
    world = _World(accepts=False)
    with caplog.at_level("WARNING"):
        world.changed(_state(RETINA), _state(LOW, ghost=True))
    assert world.keeper.restored == 0 and "could not be put back" in caplog.text
    world.accepts = True
    world.changed(_state(LOW, ghost=True), _state(LOW, ghost=True))
    assert world.applied == [(BUILT_IN, RETINA)] * 2 and world.keeper.restored == 1


def test_other_events_and_a_broken_one_never_raise():
    world = _World()
    asyncio.run(world.keeper.on_event(dw.DesktopEvent(dw.APP_ACTIVATED, _state(LOW, ghost=True), _state(RETINA))))
    asyncio.run(world.keeper.on_event(dw.DesktopEvent(dw.DISPLAYS_CHANGED, _state(LOW, ghost=True), None)))
    asyncio.run(world.keeper.on_event(object()))
    assert world.applied == []


def test_arming_is_off_where_the_watch_cannot_run_and_never_for_a_switched_off_keeper(monkeypatch):
    us.reset_for_tests()
    keeper = us.get_user_screen_keeper()
    assert asyncio.run(keeper.arm()) is False and not keeper.armed      # tests run with the watch off
    monkeypatch.setenv("JARVIS_KEEP_USER_SCREENS", "false")
    assert asyncio.run(us.UserScreenKeeper().arm()) is False
    us.reset_for_tests()


def test_the_manager_arms_the_keeper_for_an_action_and_never_for_a_read(monkeypatch):
    """A read must not start the desktop watch; anything that may attach the
    ghost display has the user's modes known first."""
    from backend.system import phantom_hardware_manager as phm

    armed: List[str] = []

    class _Keeper:
        async def arm(self) -> bool:
            armed.append("armed")
            return True
    monkeypatch.setattr(us, "get_user_screen_keeper", lambda: _Keeper())
    manager = phm.PhantomHardwareManager.__new__(phm.PhantomHardwareManager)
    manager._cli_ready = True
    asyncio.run(manager._ensure_cli_ready(launch=False))
    assert armed == []
    asyncio.run(manager._ensure_cli_ready(launch=True))
    assert armed == ["armed"]


# -- JARVIS's display shares no border with a user's screen ----------------------------------------
#
# 2026-11-18: the ghost stood at (-1920, 0), the whole left edge of the built-in screen, with no
# JARVIS running. The pointer slid onto it: "the cursor vanished and i couldn't find it at all".

SCREEN: us.Frame = (0, 0, 1440, 900)
MONITOR: us.Frame = (1440, 0, 2560, 1440)
BESIDE: us.Frame = (-1920, 0, 1920, 1080)              # where macOS had put it


def _arranged(ghost: Optional[us.Frame], *, monitor: bool = False, screen: us.Frame = SCREEN) -> dw.DesktopState:
    displays: List[Dict[str, Any]] = [{"id": BUILT_IN, "name": "Color LCD", "main": True, "frame": screen,
                                       "visible": screen, "scale": 2.0}]
    if monitor:
        displays.append({"id": EXTERNAL, "name": "DELL U2720Q", "main": False, "frame": MONITOR,
                         "visible": MONITOR, "scale": 2.0})
    if ghost is not None:
        displays.append({"id": GHOST, "name": "JARVIS GHOST", "main": False, "frame": ghost, "visible": ghost,
                         "scale": 1.0})
    return dw.DesktopState(displays=tuple(displays))


class _Desk:
    """A keeper whose CoreGraphics is the test's: *lands* says where macOS
    puts the display for each origin asked (default: where it was asked)."""

    def __init__(self, monkeypatch: Any, *, accepts: bool = True, lands: Any = None) -> None:
        monkeypatch.setenv("JARVIS_GHOST_DISPLAY_KEEP_APART", "true")
        monkeypatch.delenv("JARVIS_GHOST_DISPLAY_CORNER", raising=False)
        self.moves: List[Tuple[int, us.Origin]] = []
        self.accepts, self.lands = accepts, lands

        async def place(display_id: int, origin: us.Origin) -> bool:
            self.moves.append((display_id, origin))
            return self.accepts
        self.keeper = us.UserScreenKeeper(place=place)

    def reported(self, state: dw.DesktopState, previous: Optional[dw.DesktopState] = None) -> None:
        asyncio.run(self.keeper.on_event(dw.DesktopEvent(dw.DISPLAYS_CHANGED, state, previous)))


def _borders(frame: us.Frame, *users: us.Frame) -> int:
    return max(us.shared_border(frame, user) for user in users)


def test_a_border_is_where_two_displays_overlap_edge_to_edge():
    assert us.shared_border(BESIDE, SCREEN) == 900                       # the whole left edge
    assert us.shared_border((1440, 450, 1920, 1080), SCREEN) == 450       # half the right edge
    assert us.shared_border((0, 900, 1920, 1080), SCREEN) == 1440         # under it
    assert us.shared_border((200, -1080, 600, 1080), SCREEN) == 600       # above it, narrower
    assert us.shared_border((1440, 900, 1920, 1080), SCREEN) == 0         # a corner only
    assert us.shared_border((-1920, -1080, 1920, 1080), SCREEN) == 0      # the opposite corner
    assert us.shared_border((1500, 0, 1920, 1080), SCREEN) == 0           # apart
    assert us.shared_border(SCREEN, BESIDE) == us.shared_border(BESIDE, SCREEN)


def test_every_corner_offered_touches_a_screen_and_borders_none():
    for users in ([SCREEN], [SCREEN, MONITOR], [SCREEN, (0, -1440, 2560, 1440)]):
        origins = us.corner_origins((1920, 1080), users)
        assert origins
        for x, y in origins:
            placed = (x, y, 1920, 1080)
            assert _borders(placed, *users) == 0
            assert not any(us._overlap(placed, user) for user in users)
            corners = {(ux + dx, uy + dy) for ux, uy, uw, uh in users for dx in (0, uw) for dy in (0, uh)}
            assert corners & {(x + dx, y + dy) for dx in (0, 1920) for dy in (0, 1080)}   # it touches one
    assert us.corner_origins((1920, 1080), []) == []


def test_the_corner_farthest_from_where_the_main_screen_begins_is_first_unless_one_is_named():
    assert us.corner_origins((1920, 1080), [SCREEN]) == [(1440, 900), (1440, -1080), (-1920, 900), (-1920, -1080)]
    assert us.corner_origins((1920, 1080), [SCREEN], first="top-left")[0] == (-1920, -1080)
    # A second screen to the right takes the built-in's right corners: none of them is offered.
    with_monitor = us.corner_origins((1920, 1080), [SCREEN, MONITOR])
    assert (1440, 900) not in with_monitor and with_monitor[0] == (4000, 1440)


def test_the_corner_named_by_the_operator_is_read_and_a_typo_names_none(monkeypatch):
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_CORNER", "Top-Right")
    assert us.preferred_corner() == "top-right"
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_CORNER", "middle")
    assert us.preferred_corner() == ""


def test_the_ghost_beside_the_users_screen_is_moved_to_a_corner_once(monkeypatch, caplog):
    desk = _Desk(monkeypatch)
    with caplog.at_level("INFO"):
        desk.reported(_arranged(BESIDE), _arranged(None))
    assert desk.moves == [(GHOST, (1440, 900))] and desk.keeper.placed == 1
    assert "900 points of border" in caplog.text
    desk.reported(_arranged((1440, 900, 1920, 1080)), _arranged(BESIDE))     # macOS reports it there
    assert desk.moves == [(GHOST, (1440, 900))]


def test_a_ghost_already_at_a_corner_or_apart_is_left_alone(monkeypatch):
    desk = _Desk(monkeypatch)
    desk.reported(_arranged((1440, 900, 1920, 1080)))
    desk.reported(_arranged((-1920, -1080, 1920, 1080)))
    desk.reported(_arranged(None))
    assert desk.moves == []


def test_a_corner_macos_did_not_keep_is_not_asked_for_again_and_none_left_is_said_once(monkeypatch, caplog):
    desk = _Desk(monkeypatch)
    with caplog.at_level("WARNING"):
        for _ in range(7):                                    # macOS puts it back beside the screen each time
            desk.reported(_arranged(BESIDE))
    assert [origin for _, origin in desk.moves] == us.corner_origins((1920, 1080), [SCREEN])
    assert caplog.text.count("kept it there at every corner") == 1


def test_a_corner_that_held_and_was_lost_later_is_asked_for_again(monkeypatch):
    desk = _Desk(monkeypatch)
    desk.reported(_arranged(BESIDE))
    desk.reported(_arranged((1440, 900, 1920, 1080)))         # held
    desk.reported(_arranged(BESIDE))                          # another attach put it back
    assert desk.moves == [(GHOST, (1440, 900))] * 2


def test_a_move_macos_refuses_is_said_and_the_next_corner_is_asked_for(monkeypatch, caplog):
    desk = _Desk(monkeypatch, accepts=False)
    with caplog.at_level("WARNING"):
        desk.reported(_arranged(BESIDE))
        desk.reported(_arranged(BESIDE))
    assert [origin for _, origin in desk.moves] == [(1440, 900), (1440, -1080)]
    assert desk.keeper.placed == 0 and caplog.text.count("could not be moved") == 2


def test_only_jarviss_display_is_moved_never_a_screen_of_the_users(monkeypatch):
    desk = _Desk(monkeypatch)
    desk.reported(_arranged(None, monitor=True))              # the user's two screens share a border: theirs
    assert desk.moves == []
    desk.reported(_arranged((0, 900, 1920, 1080), monitor=True))
    assert [display for display, _ in desk.moves] == [GHOST]
    x, y = desk.moves[0][1]
    assert _borders((x, y, 1920, 1080), SCREEN, MONITOR) == 0


def test_the_arrangement_is_judged_for_the_users_screens_as_they_are(monkeypatch):
    """The user moved their screens: the corners already asked for belong to
    the old arrangement."""
    desk = _Desk(monkeypatch)
    desk.reported(_arranged(BESIDE))
    moved: us.Frame = (0, 0, 1728, 1117)
    desk.reported(_arranged((-1920, 0, 1920, 1080), screen=moved))
    assert desk.moves == [(GHOST, (1440, 900)), (GHOST, (1728, 1117))]


def test_switched_off_nothing_is_moved_and_an_unreported_frame_is_never_assumed(monkeypatch):
    desk = _Desk(monkeypatch)
    state = _arranged(BESIDE)
    state.displays[1]["frame"] = None
    desk.reported(state)
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_KEEP_APART", "false")
    desk.reported(_arranged(BESIDE))
    assert desk.moves == []


def test_a_report_that_arrives_while_a_move_is_in_flight_is_judged_after_it(monkeypatch):
    """macOS reports the new arrangement before the call that made it
    returns: it is read once the move has, never beside it."""
    desk = _Desk(monkeypatch)
    running: List[int] = []
    most: List[int] = []

    async def place(display_id: int, origin: us.Origin) -> bool:
        running.append(1)
        most.append(len(running))
        desk.moves.append((display_id, origin))
        if len(desk.moves) == 1:                              # mid-move: macOS says it put the display back
            await desk.keeper.on_event(dw.DesktopEvent(dw.DISPLAYS_CHANGED, _arranged(BESIDE), None))
        running.pop()
        return True
    desk.keeper._place = place
    desk.reported(_arranged(BESIDE))
    assert [origin for _, origin in desk.moves] == [(1440, 900), (1440, -1080)] and max(most) == 1


def test_arming_judges_the_display_that_is_already_there(monkeypatch):
    """BetterDisplay restores the ghost at login, wherever macOS last had it:
    it is judged when the keeper starts, not at the next change."""
    desk = _Desk(monkeypatch)

    class _Watch:
        live, state = True, _arranged(BESIDE)

        def start(self) -> bool:
            return True

        def subscribe(self, callback: Any) -> Any:
            return lambda: None
    monkeypatch.setattr(dw, "get_desktop_watch", lambda: _Watch())
    assert asyncio.run(desk.keeper.arm()) is True
    assert desk.moves == [(GHOST, (1440, 900))]


def test_the_move_is_made_permanently_and_only_where_macos_accepts_each_step(monkeypatch):
    import sys
    import types

    calls: List[Tuple[Any, ...]] = []
    quartz = types.SimpleNamespace(
        kCGConfigurePermanently=2,
        CGBeginDisplayConfiguration=lambda _none: (0, "config"),
        CGConfigureDisplayOrigin=lambda config, display, x, y: calls.append(("origin", config, display, x, y)) or 0,
        CGCompleteDisplayConfiguration=lambda config, how: calls.append(("complete", config, how)) or 0,
        CGCancelDisplayConfiguration=lambda config: calls.append(("cancel", config)) or 0)
    monkeypatch.setitem(sys.modules, "Quartz", quartz)
    assert us._place_with_coregraphics(GHOST, (1440, 900)) is True
    assert calls == [("origin", "config", GHOST, 1440, 900), ("complete", "config", 2)]
    quartz.CGConfigureDisplayOrigin = lambda config, display, x, y: 1001
    calls.clear()
    assert us._place_with_coregraphics(GHOST, (1440, 900)) is False and calls == [("cancel", "config")]
    quartz.CGBeginDisplayConfiguration = lambda _none: (1, None)
    assert us._place_with_coregraphics(GHOST, (1440, 900)) is False
