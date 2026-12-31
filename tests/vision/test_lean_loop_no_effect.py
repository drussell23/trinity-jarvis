"""The ONE vision loop: it stops spending turns on actions that change
nothing, never repeats what is done for good, and every entry point that
acts on the screen for a goal uses it (0b-2b part 2b).

Live, 2026-11: clicking a sponsored thumbnail that does not navigate, the
model nudged the same no-op click a few pixels each turn for all 20 turns
(77 s). And the task runner ran JARVIS-CU, then started the whole goal again
in this loop when JARVIS-CU fell short -- able to do a second time what had
already been done.

The screen is a stand-in state drawn into pictures; the models and the
worker are stand-ins. Nothing reaches the desktop or a provider.
"""
from __future__ import annotations

import ast
import asyncio
import base64
import io
import pathlib
import sys
from types import SimpleNamespace

import pytest

from backend.core import cursor_free
from backend.vision import lean_loop
from backend.vision import loop_state as ls
from backend.vision import loop_step
from backend.vision.lean_loop import LeanVisionLoop
from tests.support.painted_stand_in import recorded

REPO = pathlib.Path(__file__).resolve().parents[2]
SETTINGS = {"stall_repeats": 3, "cycle_repeats": 2, "frame_grid": [33, 32], "same_frame_max_fraction": 0.005,
            "menu_bar_fallback_pt": 0, "busy_settle_max_s": 0.2, "busy_poll_first_s": 0.01,
            "settle_max_s": 0.1}
EFFECTS = {"read_only_actions": ["screenshot", "wait", "scroll"], "side_effect_keys": ["return"],
           "max_declared_repeats": 10,
           "side_effect_words": ["send"],
           # a failed step's retries (backend/vision/causal_ledger.py, #71041): generous here
           "max_failed_attempts": 5, "max_failures": 50}
WINDOW = [{"pid": 812, "window_id": 1, "layer": 0, "alpha": 1.0, "frame": [0, 0, 320, 200]}]


def picture(state: int) -> str:
    from PIL import Image, ImageDraw
    image = Image.new("RGB", (320, 200), (240, 240, 240))
    draw = ImageDraw.Draw(image)
    for i in range(state):
        draw.rectangle((10 + 30 * i, 20, 35 + 30 * i, 120), fill=(20, 40, 200))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return base64.b64encode(recorded(buffer.getvalue())).decode()


@pytest.fixture(autouse=True)
def no_black_box_of_the_real_desktop(monkeypatch):
    """The black box reads the real front app; a test of it says so itself."""
    from backend.vision import black_box
    monkeypatch.setattr(black_box, "enabled", lambda: False)


@pytest.fixture
def screen(monkeypatch):
    """A loop whose screen is a state; its actions change it as told."""
    loop = LeanVisionLoop.__new__(LeanVisionLoop)
    loop._cu_scale = (1.0, 1.0)
    loop.cu_display = (320, 200)
    world = {"state": 0, "done": [], "changes": set(), "thoughts": [], "answers": []}

    async def capture():
        loop._seen = WINDOW
        return picture(world["state"])

    async def execute(action, params):
        world["done"].append((action, dict(params)))
        if action in world["changes"]:
            world["state"] += 1
        return True, None

    async def think(goal, frames, action_log, turn, scene_context="", history="", hint=""):
        world["thoughts"].append({"history": history, "hint": hint})
        return world["answers"].pop(0) if world["answers"] else {"goal_achieved": False, "next_action": None}

    async def view(*, pid=None, app="", actuator=None):
        return None
    loop._capture_cu_screenshot = capture
    loop._execute_cu_action = execute
    loop._agentic_think = think
    loop._get_scene_context = lambda: ""
    loop._narrate_action = lambda *a, **k: asyncio.sleep(0)
    loop._write_scene_cache = lambda *a, **k: None
    monkeypatch.setattr(cursor_free, "view", view)
    monkeypatch.setattr(lean_loop, "_budget_stop", lambda turn, log: None)
    return loop, world


def runner(loop):
    return loop_step.StepRunner(loop, settings=SETTINGS, effects=EFFECTS)


def click(target, x=700, y=400):
    return {"goal_achieved": False, "reasoning": "r",
            "next_action": {"action": "left_click", "coordinate": [x, y], "target": target}}


# ------------------------------------------------------------------ the agentic turns
def test_a_no_op_click_nudged_each_turn_gets_one_pivot_then_the_loop_stops(screen):
    loop, world = screen
    world["answers"] = [click("first video", 700 + t, 400 - t) for t in range(10)]
    out = asyncio.run(loop._loop_agentic("play the first video", runner(loop)))
    assert out["stopped"] == "loop_stagnated" and out["success"] is False
    assert out["result"].startswith(ls.LOOP_STAGNATED)
    # The click; the same click again on the unchanged screen is refused with
    # its reason, never sent blind (a failed step is not retried the same way,
    # tests/core/test_hands_failure_breaker.py) -- and the loop stops.
    assert len(world["done"]) == 1
    blocked = [a for a in out["action_log"] if str(a["result"]).startswith("blocked")]
    assert blocked and "not retried the same way" in blocked[0]["result"]
    assert world["thoughts"][1]["hint"].startswith("NOT PROGRESSING") and "by pointer" in world["thoughts"][1]["hint"]
    assert "s1 (turn 1) left_click 'first video'" in world["thoughts"][1]["history"]


def test_a_send_that_took_effect_is_never_sent_again_by_a_later_turn(screen):
    loop, world = screen
    world["changes"] = {"left_click"}
    world["answers"] = [click("Send"), click("Send"), {"goal_achieved": False, "next_action": None}]
    out = asyncio.run(loop._loop_agentic("reply to Ana", runner(loop)))
    assert len(world["done"]) == 1
    blocked = [a for a in out["action_log"] if str(a["result"]).startswith("blocked")]
    assert len(blocked) == 1 and "not done twice: s1" in blocked[0]["result"]
    assert "DONE FOR GOOD" in world["thoughts"][-1]["history"]


def test_the_prompt_carries_the_tasks_record_and_the_pivot_whichever_model_reads_it():
    loop = LeanVisionLoop.__new__(LeanVisionLoop)
    content = loop._build_agentic_content("g", [("AAAA", "")], [], 2, history="  s1 (turn 1) left_click 'Send'",
                                          hint="NOT PROGRESSING: the screen has not changed.")
    text = content[-1]["text"]
    assert "ACTION HISTORY:\n  s1 (turn 1) left_click 'Send'" in text and "NOT PROGRESSING" in text
    plain = loop._build_agentic_content("g", [("AAAA", "")], [], 2)[-1]["text"]
    assert "NOT PROGRESSING" not in plain and "first turn" in plain


# ------------------------------------------------------------------ the native computer tool
def _tool_use(action, **params):
    return SimpleNamespace(type="tool_use", id=f"t{action}{len(params)}", name="computer",
                           input={"action": action, **params})


def _cu(monkeypatch, responses):
    from backend.core import voice_brain_lane
    sent = []

    async def request(job, payload, **kw):
        sent.append([dict(m) if isinstance(m, dict) else m for m in payload["messages"]])
        return SimpleNamespace(content=responses.pop(0) if responses else [SimpleNamespace(type="text", text="done")])
    monkeypatch.setattr(voice_brain_lane, "claude_request", request)
    return sent


def test_the_computer_tool_is_judged_the_same_way(screen, monkeypatch):
    loop, world = screen
    sent = _cu(monkeypatch, [[_tool_use("left_click", coordinate=[10, 10])] for _ in range(6)])
    out = asyncio.run(loop._loop_computer_use("press the thing", runner(loop)))
    assert out["stopped"] == "loop_stagnated"
    pivots = [block for messages in sent for m in messages if m.get("role") == "user" and isinstance(m["content"], list)
              for block in m["content"] if block.get("type") == "text" and "NOT PROGRESSING" in block.get("text", "")]
    assert pivots, "the pivot is told to the model before the loop stops"


def test_the_computer_tool_is_refused_a_second_send(screen, monkeypatch):
    loop, world = screen
    world["changes"] = {"key"}
    sent = _cu(monkeypatch, [[_tool_use("key", text="Return")], [_tool_use("key", text="Return")]])
    out = asyncio.run(loop._loop_computer_use("send it", runner(loop)))
    assert [a for a, _ in world["done"]] == ["key"]
    results = [block for m in sent[-1] if m.get("role") == "user" and isinstance(m["content"], list)
               for block in m["content"] if block.get("type") == "tool_result"]
    assert results[-1]["is_error"] is True and "Not done: not done twice: s1" in results[-1]["content"]
    assert out["action_log"][-1]["result"].startswith("blocked")


# ------------------------------------------------------------------ keys, and the screen's size
def test_keys_go_to_the_app_in_front_through_cursor_free_never_the_real_keyboard(monkeypatch):
    pressed = []

    async def key(combo, *, pid=None, actuator=None):
        pressed.append((combo, pid))
        return {"ok": True}
    monkeypatch.setattr(cursor_free, "key", key)
    loop = LeanVisionLoop.__new__(LeanVisionLoop)
    loop._seen = WINDOW
    loop._cu_scale = (1.0, 1.0)
    assert asyncio.run(loop._execute_cu_action("key", {"text": "cmd+s"})) == (True, None)
    assert pressed == [("cmd+s", 812)]
    ok, said = asyncio.run(loop._execute_cu_action("hold_key", {"text": "shift", "duration": 1}))
    assert not ok and "real keyboard" in said
    source = inspect_source("_cu_key")
    assert "pyautogui" not in source and "BackgroundActuator" not in inspect_source("_execute_cu_action")


def inspect_source(name):
    import inspect
    return inspect.getsource(getattr(LeanVisionLoop, name))


def test_the_screen_is_measured_in_points_so_a_retina_click_is_not_twice_as_far(monkeypatch):
    fake = SimpleNamespace(CGMainDisplayID=lambda: 1,
                           CGDisplayBounds=lambda d: SimpleNamespace(size=SimpleNamespace(width=1512, height=982)))
    monkeypatch.setitem(sys.modules, "Quartz", fake)
    monkeypatch.setattr(lean_loop.sys, "platform", "darwin")
    loop = LeanVisionLoop.__new__(LeanVisionLoop)
    loop._screen_size = None
    assert loop._get_logical_screen_size() == (1512, 982)


# ------------------------------------------------------------------ one loop, every entry point
def test_a_loop_result_is_counted_the_same_for_every_caller():
    summary = lean_loop.task_summary({"success": False, "result": "loop_stagnated: x", "action_log": [
        {"result": "success", "modality": "ax_press"}, {"result": "blocked: y", "modality": "pointer"},
        {"result": "success", "modality": "pointer"}]}, 2.345)
    assert (summary["steps_completed"], summary["steps_total"]) == (2, 3)
    assert summary["layers_used"] == {"ax_press": 1, "pointer": 2} and summary["elapsed_s"] == 2.35
    assert summary["error"] == "loop_stagnated: x"
    assert lean_loop.task_summary({"success": True, "action_log": []})["error"] is None


def test_jarvis_cu_is_gone_and_nothing_imports_it():
    for rel in ("backend/vision/jarvis_cu.py", "backend/vision/cu_step_executor.py",
                "backend/vision/cu_task_planner.py", "backend/vision/cu_retry_handler.py"):
        assert not (REPO / rel).exists(), rel
    import subprocess
    names = ("jarvis_cu", "cu_step_executor", "cu_task_planner", "cu_retry_handler")
    patterns = [arg for name in names for arg in ("-e", f"backend.vision.{name} import", "-e", f"backend.vision import {name}",
                                                  "-e", f"import backend.vision.{name}", "-e", f"vision.{name} import")]
    found = subprocess.run(["git", "grep", "-n", "-F", *patterns, "--", "backend", "brainstem", "unified_supervisor.py"],
                           cwd=REPO, capture_output=True, text=True)
    assert found.returncode == 1 and found.stdout == "", found.stdout          # 1: git grep found nothing


def test_the_task_runner_starts_the_goal_once_in_the_one_loop():
    source = (REPO / "backend/core/runtime_task_orchestrator.py").read_text(encoding="utf-8")
    assert "run_goal" not in source and "JARVIS_CU_ENABLED" not in source
    assert "ensure_vision()" in source and "lean.run(goal)" in source


def test_the_hud_router_asks_the_one_loop_and_counts_its_steps(monkeypatch):
    from backend.hud import voice_command_router as vcr
    from backend.vision import vision_activator

    class Loop:
        async def run(self, goal):
            return {"success": True, "result": "Goal achieved", "action_log": [{"result": "success"}]}

    async def ensure(self):
        return True
    monkeypatch.setattr(LeanVisionLoop, "get_instance", classmethod(lambda cls: Loop()))
    monkeypatch.setattr(vision_activator.VisionActivator, "ensure_vision", ensure)
    router = vcr.VoiceCommandRouter.__new__(vcr.VoiceCommandRouter)
    result = asyncio.run(router._execute_vision("open Notes", None))
    assert result.success and (result.steps_completed, result.steps_total) == (1, 1) and result.error is None


def test_the_huds_key_tool_presses_through_cursor_free_and_says_a_refusal(monkeypatch):
    from backend.hud import tool_definitions as td
    asked = []

    async def key(combo, *, pid=None, actuator=None):
        asked.append(combo)
        return {"ok": False, "error": "the screen is locked (or that cannot be told), so nothing was pressed"}
    monkeypatch.setattr(cursor_free, "key", key)
    call = SimpleNamespace(call_id="c1", name="press_key", args={"key": "cmd,s"})
    result = asyncio.run(td._exec_press_key(call))
    assert asked == ["cmd+s"] and result.success is False and "locked" in result.error
    fn = ast.parse(inspect.getsource(td._exec_press_key)).body[0]
    calls = {ast.unparse(n.func) for n in ast.walk(fn) if isinstance(n, ast.Call)}
    assert "cursor_free.key" in calls and not {c for c in calls if "subprocess" in c or "osascript" in c}


import inspect  # noqa: E402  (used by the tests above)


def test_the_capture_pipeline_is_started_only_when_the_loop_will_run(monkeypatch):
    """A test (or an operator) that switches the loop off starts no screen capture."""
    from unittest.mock import AsyncMock, MagicMock

    from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator
    from backend.vision import vision_activator
    started = []

    async def ensure(self):
        started.append(1)
        return True
    monkeypatch.setattr(vision_activator.VisionActivator, "ensure_vision", ensure)
    monkeypatch.setenv("VISION_LEAN_ENABLED", "false")
    rto = RuntimeTaskOrchestrator.__new__(RuntimeTaskOrchestrator)
    rto._prime = MagicMock()
    rto._resolve_open_target = AsyncMock(return_value={})
    rto.logger = MagicMock()
    asyncio.run(rto._dispatch_to_vision("look at the screen", {}))
    assert started == []


def test_press_return_twice_in_one_command_and_again_in_the_next(screen):
    """The user's own repeat is done as asked; a separate later command is a
    new task with its own record -- never blocked by the last one's."""
    loop, world = screen
    world["changes"] = {"key"}

    def ret():
        return {"goal_achieved": False, "reasoning": "r",
                "next_action": {"action": "key", "text": "Return", "target": "", "times": 2}}
    world["answers"] = [ret(), ret(), ret(), {"goal_achieved": False, "next_action": None}]
    out = asyncio.run(loop._loop_agentic("press Return twice", runner(loop)))
    results = [a["result"] for a in out["action_log"]]
    assert [a for a, _ in world["done"]] == ["key", "key"]
    assert results[:2] == ["success", "success"] and results[2].startswith("blocked: not done twice")
    world["answers"] = [{"goal_achieved": False, "reasoning": "r",
                         "next_action": {"action": "key", "text": "Return", "target": ""}},
                        {"goal_achieved": False, "next_action": None}]
    asyncio.run(loop._loop_agentic("press Return again", runner(loop)))
    assert [a for a, _ in world["done"]] == ["key", "key", "key"]


def test_the_model_is_told_how_to_say_a_repeat_the_user_asked_for():
    prompt = LeanVisionLoop.__new__(LeanVisionLoop)._build_agentic_system_prompt()
    assert '"times": 1' in prompt and "how many times the USER asked" in prompt
