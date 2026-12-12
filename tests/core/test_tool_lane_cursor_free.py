"""One vision loop, and a computer-use tool lane that never takes the pointer.

Three files took the user's cursor with pyautogui: a realtime
VisionActionLoop (and its action executor), the Claude computer-use connector
(3,237 lines), and the Open Interpreter "refinements" tools. pyautogui is not
installed, so they never loaded -- which was the only thing between the user
and a second vision loop driving their real pointer. The loop and the
connector are gone; the refinements' tools act through the seams every other
part of JARVIS uses. Every test here fakes the seams.
"""
from __future__ import annotations

import asyncio
import importlib
import inspect
from pathlib import Path
from typing import Any, Dict, List

import numpy as np
import pytest

from backend.core import cursor_free
from backend.intelligence import computer_use_refinements as cur

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def seam(monkeypatch) -> Dict[str, Any]:
    state: Dict[str, Any] = {"asked": [], "answer": {"ok": True, "how": "posted"}}

    def record(name: str) -> Any:
        async def fn(*args: Any, **kwargs: Any) -> Dict[str, Any]:
            state["asked"].append((name, args, kwargs))
            return dict(state["answer"])
        return fn
    for name in ("click", "scroll"):
        monkeypatch.setattr(cursor_free, name, record(name))
    return state


# -- the refinements' tools -----------------------------------------------------------------------------

def test_the_mouse_tool_acts_through_the_seam_and_never_moves_the_pointer(seam):
    mouse = cur.MouseTool()
    assert asyncio.run(mouse.execute(action="click", x=10, y=20, button="right", clicks=2)).error is None
    assert asyncio.run(mouse.execute(action="scroll", x=10, y=20, scroll_amount=-3)).error is None
    assert seam["asked"] == [("click", ((10, 20),), {"button": "right", "count": 2}), ("scroll", ((10, 20),), {"dy": -3})]
    assert "pointer is yours" in asyncio.run(mouse.execute(action="move", x=1, y=2)).error
    assert "needs x and y" in asyncio.run(mouse.execute(action="click")).error          # "wherever the pointer is"
    assert asyncio.run(mouse.execute(action="drag", x=1, y=2)).error                    # no start: refused
    assert len(seam["asked"]) == 2
    seam["answer"] = {"ok": False, "error": "the screen is locked (or that cannot be told), so nothing was clicked"}
    assert "locked" in asyncio.run(mouse.execute(action="click", x=1, y=2)).error


def test_the_keyboard_tool_uses_the_workers_keyboard_and_never_leaves_a_key_held(monkeypatch):
    from backend.ghost_hands import silent_actuator

    said: List[tuple] = []

    class Hands:
        async def key(self, name: str, modifiers: Any = None) -> bool:
            said.append(("key", name, modifiers))
            return True

        async def type_text(self, text: str) -> bool:
            said.append(("type", text))
            return True
    monkeypatch.setattr(silent_actuator.SilentActuator, "get_instance", classmethod(lambda cls: Hands()))
    keyboard = cur.KeyboardTool()
    assert asyncio.run(keyboard.execute(action="type", text="hello")).error is None
    assert asyncio.run(keyboard.execute(action="press", keys=["command", "shift", "t"])).error is None
    assert said == [("type", "hello"), ("key", "t", ["cmd", "shift"])]
    for held in ("keydown", "keyup"):
        assert "held across calls" in asyncio.run(keyboard.execute(action=held, keys=["shift"])).error
    assert len(said) == 2


def test_the_screenshot_tool_is_the_existing_capture(monkeypatch):
    from backend.core_contexts.tools import screen

    async def capture() -> Any:
        return type("Frame", (), {"data": np.zeros((4, 6, 3), dtype=np.uint8)})()
    monkeypatch.setattr(screen, "capture_screen", capture)
    shot = asyncio.run(cur.ScreenshotTool().execute())
    assert shot.error is None and shot.base64_image

    async def none() -> Any:
        return None
    monkeypatch.setattr(screen, "capture_screen", none)
    assert "could not be captured" in asyncio.run(cur.ScreenshotTool().execute()).error


def test_the_pointer_in_a_corner_aborts_nothing_and_a_stop_is_asked_for():
    """pyautogui's fail-safe, for a tool that drove the real pointer. Here the
    pointer is only ever the user's: going to the Apple menu or a Hot Corner
    must not abort unrelated work."""
    safety = cur.SafetyMonitor()

    async def run() -> None:
        await safety.start_monitoring()
        assert safety._monitor_task is None and not safety.should_exit()
        safety.request_exit()
        assert safety.should_exit() and await safety.wait_for_exit(timeout=0.1)
        await safety.stop_monitoring()
    asyncio.run(run())
    assert not hasattr(cur.ComputerUseConfig(), "exit_on_corner")


def test_the_screen_is_measured_by_the_display_server(monkeypatch):
    from backend.core import native_display

    monkeypatch.setattr(native_display, "main_display_size", lambda: (1440, 900))
    extractor = cur.CoordinateExtractor()
    assert asyncio.run(extractor.calibrate()) and extractor.screen_size == (1440, 900)


# -- one vision loop ------------------------------------------------------------------------------------

@pytest.mark.parametrize("gone", ["backend.vision.realtime.vision_action_loop", "backend.vision.realtime.action_executor",
                                  "backend.vision.realtime.vision_router", "backend.vision.realtime.fusion",
                                  "backend.vision.realtime.metrics", "backend.vision.realtime.states",
                                  "backend.display.computer_use_connector",
                                  "backend.autonomy.claude_computer_use_connector"])
def test_the_second_loop_and_the_old_connector_are_gone(gone):
    with pytest.raises(ImportError):
        importlib.import_module(gone)


@pytest.mark.parametrize("route", ["unified_supervisor.py", "backend/vision/lean_loop.py",
                                   "backend/core/runtime_task_orchestrator.py", "backend/api/unified_command_processor.py",
                                   "backend/vision/realtime/vision_cortex.py", "backend/core_contexts/tools/screen.py",
                                   "backend/core/agentic_task_runner.py", "backend/autonomy/agent_runtime.py"])
def test_nothing_starts_asks_for_or_bridges_to_them(route):
    source = (ROOT / route).read_text(encoding="utf-8")
    for old in ("vision_action_loop import", "VisionActionLoop(", "VisionActionLoop.get_instance",
                "VisionActionLoop.set_instance", "computer_use_connector import", "_bridge_val_state",
                "_try_val_frame_pipeline", "_emit_val_metric"):
        assert old not in source, (route, old)


def test_the_computer_use_tool_says_it_cannot_act_rather_than_pretend():
    from backend.autonomy import computer_use_tool as cut

    tool = cut.ComputerUseTool.__new__(cut.ComputerUseTool)
    tool._total_goals = tool._successful_goals = tool._failed_goals = 0
    result = asyncio.run(tool._execute("open the settings"))
    assert result.success is False and result.status == "unavailable" and "lean vision loop" in result.error
    assert tool._failed_goals == 1


def test_the_claude_screen_description_asks_the_spending_switch_first():
    """It reached Claude through the old connector, which never imported, so
    it never ran; it must not start running past the paid-lane switch."""
    source = (ROOT / "backend/api/unified_command_processor.py").read_text(encoding="utf-8")
    fallback = source[source.index('logger.warning("[vision] J-Prime vision unavailable: %s'):]
    fallback = fallback[:fallback.index('source = "claude_fallback"')]
    # It goes through the one paid-call seam, which asks the switches before
    # anything else (tests/core/test_seam_batch_0b1.py: Claude switched off
    # sends nothing) -- and builds no Anthropic client of its own.
    assert "voice_brain_lane.claude_message(" in fallback and "import anthropic" not in fallback
