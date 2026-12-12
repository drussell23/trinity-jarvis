"""No Space is made up, and no capture of the Space in view stands for another.

2026-11-15 (the operator's decision: "completely delete all fallback paths that
capture the active Space and mislabel it as another Space, as well as any
coordinate-based Space guessing"). macOS draws no hidden Space -- a window
there can be neither captured nor read (measured on macOS 26.6, SIP on) -- so
each path below either looks at a Space that is in view, goes there and
confirms arriving, or says it cannot. Every test fakes yabai; none touches
the real desktop.
"""
from __future__ import annotations

import asyncio
import inspect
import types
from typing import Any, Dict, List, Optional

import pytest

from backend.core import desktop_truth as dt


def truth(in_view: Optional[int] = 4, spaces=(1, 2, 3, 4, 5)):
    return dt.DesktopTruth(displays=(dt.Display(id=1, name="Built-in", is_ghost=False, main=True, frame=None,
                                                visible=None, index=1, spaces=tuple(spaces), space_in_view=in_view),))


# -- the capture engine -------------------------------------------------------------------------------

def test_the_engine_reads_spaces_from_the_truth_and_says_unknown_when_it_cannot(monkeypatch):
    from backend.vision import multi_space_capture_engine as mce

    engine = mce.MultiSpaceCaptureEngine.__new__(mce.MultiSpaceCaptureEngine)

    async def known(timeout=None):
        return truth()

    async def unknown(timeout=None):
        return None
    monkeypatch.setattr(dt, "bounded_truth", known)
    assert asyncio.run(engine.get_current_space()) == 4
    assert asyncio.run(engine.enumerate_spaces()) == [1, 2, 3, 4, 5]
    monkeypatch.setattr(dt, "bounded_truth", unknown)
    assert asyncio.run(engine.get_current_space()) is None          # never "Space 1"
    assert asyncio.run(engine.enumerate_spaces()) == []              # never "one Space"


def test_a_space_not_in_view_is_only_reached_by_going_there():
    from backend.vision import multi_space_capture_engine as mce

    src = inspect.getsource(mce)
    assert "_capture_with_cg_windows" not in src                     # "captures ANY space without switching": impossible
    assert "current_space_id = 1" not in src


def test_the_analyzer_returns_nothing_rather_than_the_space_in_view():
    from backend.vision import claude_vision_analyzer_main as cva

    src = inspect.getsource(cva.ClaudeVisionAnalyzer._capture_multi_space)
    assert "_capture_macos_screencapture" not in src


def test_other_callers_ask_the_engine_and_never_fall_back_to_the_current_space():
    from backend.api import vision_command_handler as vch
    from backend.vision import intelligent_orchestrator as io

    for fn in (vch.VisionCommandHandler._capture_space_screenshot, io.IntelligentOrchestrator._capture_space_by_id):
        src = inspect.getsource(fn)
        assert "capture_all_spaces" in src and "capture_screen(multi_space=False)" not in src
        assert "key code" not in src and "sleep(" not in src


# -- the screenshot capture's methods -------------------------------------------------------------------

def test_a_screen_capture_stands_only_for_the_space_in_view(monkeypatch):
    from backend.vision import reliable_screenshot_capture as rsc

    monkeypatch.setattr(dt, "spaces_in_view_sync", lambda: [4, 6])
    rsc.ReliableScreenshotCapture._require_in_view(4)
    with pytest.raises(Exception, match="not in view"):
        rsc.ReliableScreenshotCapture._require_in_view(2)
    monkeypatch.setattr(dt, "spaces_in_view_sync", lambda: None)
    with pytest.raises(Exception, match="unknown"):
        rsc.ReliableScreenshotCapture._require_in_view(4)
    for name in ("_capture_appkit_screen", "_capture_screencapture_cli"):
        assert "self._require_in_view(space_id)" in inspect.getsource(getattr(rsc.ReliableScreenshotCapture, name))
    assert not hasattr(rsc.ReliableScreenshotCapture, "_capture_window_server")      # pressed Ctrl+1 for any Space


def test_its_spaces_and_their_windows_come_from_yabai(monkeypatch):
    from backend.vision import reliable_screenshot_capture as rsc

    cap = rsc.ReliableScreenshotCapture.__new__(rsc.ReliableScreenshotCapture)
    monkeypatch.setattr(dt, "yabai_ask_sync", lambda *a, **k: dt.YabaiReply(dt.UNREACHABLE))
    assert cap._detect_available_spaces() == [] and cap._get_windows_for_space(3) == []   # never [1, 2, 3, 4]
    monkeypatch.setattr(dt, "yabai_ask_sync", lambda *a, **k: dt.YabaiReply(dt.OK, [{"index": 2}, {"index": 1}])
                        if "--spaces" in a else dt.YabaiReply(dt.OK, [{"id": 7}]))
    monkeypatch.setattr(rsc, "CGWindowListCopyWindowInfo",
                        lambda *a: [{"kCGWindowNumber": 7, "kCGWindowLayer": 0}, {"kCGWindowNumber": 8, "kCGWindowLayer": 0}])
    assert cap._detect_available_spaces() == [1, 2]
    assert [w["kCGWindowNumber"] for w in cap._get_windows_for_space(3)] == [7]


def test_a_window_is_captured_as_itself_not_as_its_bounds():
    from backend.context_intelligence.managers import window_capture_manager as wcm

    src = inspect.getsource(wcm.WindowCaptureManager._capture_single_window)
    assert "screencapture -x -R" not in src and '"-R"' not in src and '"-l", str(int(window_id))' in src


# -- the window detector ---------------------------------------------------------------------------------

def test_without_yabai_the_detector_says_spaces_are_unknown(monkeypatch):
    from backend.vision import multi_space_window_detector as mswd
    from backend.vision import yabai_space_detector as ysd

    det = mswd.MultiSpaceWindowDetector.__new__(mswd.MultiSpaceWindowDetector)
    det.space_windows_map, det.windows_cache, det.current_space_uuid = {}, {}, None
    monkeypatch.setattr(ysd, "get_yabai_detector", lambda *a, **k: types.SimpleNamespace(is_available=lambda: False))
    w = mswd.EnhancedWindowInfo(window_id=1, app_name="Terminal", window_title="zsh", process_id=1, space_id=2)
    monkeypatch.setattr(det, "_get_enhanced_windows", lambda: [w])
    out = det.get_all_windows_across_spaces()
    assert out["spaces_known"] is False and out["spaces_list"] == [] and out["current_space"]["id"] is None
    assert w.space_id is None                                        # not "Space 2" for a terminal
    for gone in ("_estimate_spaces_from_windows", "_estimate_window_space", "_map_windows_to_spaces",
                 "_update_current_space", "_get_space_info"):
        assert not hasattr(mswd.MultiSpaceWindowDetector, gone)


# -- switching: one navigator, every step confirmed ----------------------------------------------------------

def test_the_switcher_no_longer_guesses():
    """(Its behaviour: tests/test_minimal_space_switcher.py.)"""
    from backend.vision import minimal_space_switcher as mss

    src = inspect.getsource(mss)
    assert "click at" not in src and "workspaces-swoosh-animation-off" not in src and "current_space = 1" not in src


def _detector():
    from backend.vision import yabai_space_detector as ysd
    return ysd.YabaiSpaceDetector.__new__(ysd.YabaiSpaceDetector)


def test_the_navigator_confirms_each_step_and_refuses_what_it_cannot_reach(monkeypatch):
    from backend.core import adaptive_poll

    state: Dict[str, Any] = {"index": 2, "moves": 0, "effect": True}
    spaces = [{"index": i, "display": 1} for i in (1, 2, 3, 4)] + [{"index": 6, "display": 2}]

    async def ask(*args, timeout=None):
        if args[:3] == ("query", "--spaces", "--space"):
            return dt.YabaiReply(dt.OK, {"index": state["index"]})
        if args[:2] == ("query", "--spaces"):
            return dt.YabaiReply(dt.OK, spaces)
        return dt.YabaiReply(dt.FAILED, error="cannot focus space due to an error with the scripting-addition.")

    class Proc:
        async def wait(self):
            state["moves"] += 1
            if state["effect"]:
                state["index"] += 1
            return 0

    async def exec_(*a, **k):
        return Proc()
    monkeypatch.setattr(dt, "yabai_ask", ask)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", exec_)
    monkeypatch.setenv("JARVIS_SPACE_STEP_BUDGET_S", "0.2")
    det = _detector()
    assert asyncio.run(det._switch_to_space_sip_compliant_async(4)) == (True, "relative_traversal")
    assert state["moves"] == 2
    assert asyncio.run(det._switch_to_space_sip_compliant_async(6))[1] == "space_on_another_display"
    state.update(index=1, effect=False)
    assert asyncio.run(det._switch_to_space_sip_compliant_async(3))[1] == "step_had_no_effect"
    state["index"] = None

    async def blind(*args, timeout=None):
        return dt.YabaiReply(dt.NO_ACTIVE_DISPLAY, [])
    monkeypatch.setattr(dt, "yabai_ask", blind)
    assert asyncio.run(det._get_active_space_index_async()) is None                # never "1"
    assert asyncio.run(det._switch_to_space_sip_compliant_async(3))[1] == "current_space_unknown"


# -- switching to an app ------------------------------------------------------------------------------------

def test_switching_to_an_app_reports_what_happened_not_what_was_hoped(monkeypatch):
    from backend.core import computer_use_bridge as cub

    bridge = cub.SpatialAwarenessManager.__new__(cub.SpatialAwarenessManager)
    said: List[str] = []

    async def narrate(text):
        said.append(text)

    async def command(cmd):
        return True

    async def never(window_id):
        return None
    ctx = types.SimpleNamespace(current_space_id=4, find_app=lambda app: (5, 11), focused_window=None)

    async def context(force_refresh=False):
        return ctx
    bridge._app_location_cache = {}
    monkeypatch.setattr(bridge, "get_current_context", context, raising=False)
    monkeypatch.setattr(bridge, "_narrate", narrate, raising=False)
    monkeypatch.setattr(bridge, "_run_yabai_command", command, raising=False)
    monkeypatch.setattr(bridge, "_confirm_focused", never, raising=False)
    # yabai's tier of the switch (``_switch_with_yabai``: the system's own
    # means come first -- tests/core/test_native_focus_and_yabai_health.py).
    import time

    op = asyncio.run(bridge._switch_with_yabai("Code", True, time.time()))
    assert op.result is cub.SwitchResult.FAILED and not any("now active" in s for s in said)

    async def arrived(window_id):
        return 5
    monkeypatch.setattr(bridge, "_confirm_focused", arrived, raising=False)
    op = asyncio.run(bridge._switch_with_yabai("Code", True, time.time()))
    assert op.result is cub.SwitchResult.SWITCHED_SPACE and (op.from_space, op.to_space) == (4, 5)
    assert op.transport == "yabai"

    async def no_context(force_refresh=False):
        return None
    monkeypatch.setattr(bridge, "get_current_context", no_context, raising=False)
    assert asyncio.run(bridge._switch_with_yabai("Code", True, time.time())) is None   # it cannot say: no tier

    # The whole switch, when the app cannot be asked and yabai cannot say:
    # the one opener's word, and never a made-up "Space 1".
    from backend.core import app_readiness, desktop_open, desktop_truth

    async def unknown(app="", **_k):
        return app_readiness.Readiness(app_readiness.UNKNOWN)

    async def health(*, fresh=False):
        return desktop_truth.YabaiHealth(desktop_truth.RUNNING_HEALTHY, "/opt/homebrew/bin/yabai")

    async def open_app(name, *, background=False):
        return desktop_open.OpenOutcome(True, "app", name, name, "open -a")
    monkeypatch.setattr(app_readiness, "observe", unknown)
    monkeypatch.setattr(desktop_truth, "yabai_health", health)
    monkeypatch.setattr(desktop_open, "open_app", open_app)
    op = asyncio.run(bridge.switch_to_app_smart("Code"))
    assert op.result is cub.SwitchResult.SUCCESS and op.transport == "open"
    assert (op.from_space, op.to_space) == (None, None)               # never a made-up "Space 1"
