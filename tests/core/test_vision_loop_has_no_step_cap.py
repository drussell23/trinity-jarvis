"""A vision task is never stopped for being long, and the stopwatch around it adds up."""
from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.vision import lean_loop, loop_state, loop_step

_SPEC = importlib.util.spec_from_file_location(
    "vision_timing", Path(__file__).resolve().parents[2] / "scripts" / "dev" / "vision_timing.py")
vision_timing = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(vision_timing)


class Steps:
    halt_at = 0

    def __init__(self, loop) -> None:
        self.turn = 0

    async def begin_turn(self):
        self.turn += 1
        halt = self.turn == self.halt_at
        return SimpleNamespace(png=f"png{self.turn}"), loop_state.Verdict(
            loop_state.HALT if halt else loop_state.GO, "stuck" if halt else "")

    async def act(self, **_kw):
        return SimpleNamespace(ok=True, said="", verification="success", refused=False, modality="pointer")

    def history(self) -> str:
        return ""


@pytest.fixture
def loop(monkeypatch):
    made = lean_loop.LeanVisionLoop()
    made.frames_seen = []

    async def think(goal, frames, action_log, turn, **_kw):
        made.frames_seen.append([png for png, _ in frames])
        return {"goal_achieved": turn == made.done_at, "confidence": 1.0, "reasoning": "r",
                "next_action": {"action": "left_click", "coordinate": [turn, turn]}}

    async def quiet(*_a, **_kw):
        return None

    monkeypatch.setattr(loop_step, "StepRunner", Steps)
    monkeypatch.setattr(made, "_agentic_think", think)
    monkeypatch.setattr(made, "_narrate_action", quiet)
    monkeypatch.setattr(made, "_write_scene_cache", lambda *a: None)
    monkeypatch.setattr(made, "_get_scene_context", lambda: "")
    return made


def test_by_default_a_task_runs_past_the_old_caps_until_it_is_done(loop) -> None:
    assert lean_loop._CU_MAX_TURNS == 0 and lean_loop._OVERALL_TIMEOUT_S == 0
    loop.done_at = 75
    result = asyncio.run(loop._run("a long task"))
    assert result["success"] and result["turns"] == 75
    assert loop.frames_seen[-1][-3:] == ["png73", "png74", "png75"]
    assert not any(loop.frames_seen[-1][:-3])                       # older pictures were let go


def test_a_picture_is_captioned_with_the_act_it_followed_and_old_ones_are_let_go() -> None:
    frames = []
    lean_loop._remember_look(frames, "png1", [])
    lean_loop._remember_look(frames, "png2", [{"action": "type", "result": "error: no"},
                                              {"action": "left_click", "result": "success"}])
    lean_loop._remember_look(frames, "png3", [{}])
    lean_loop._remember_look(frames, "png4", [{"action": "wait", "result": "success"}])
    lean_loop._remember_look(frames, "png5", [{"action": "key", "result": "success"}])
    assert frames == [("", ""), ("", "After: left_click → success"),      # its caption stays
                      ("png3", "After: ? → ?"), ("png4", "After: wait → success"),
                      ("png5", "After: key → success")]


def test_a_stuck_task_still_halts(loop, monkeypatch) -> None:
    monkeypatch.setattr(Steps, "halt_at", 30)
    loop.done_at = 0
    result = asyncio.run(loop._run("a stuck task"))
    assert (result["success"], result["stopped"], result["turns"]) == (False, "loop_stagnated", 30)


def test_a_cap_the_operator_sets_is_kept(loop, monkeypatch) -> None:
    monkeypatch.setattr(lean_loop, "_CU_MAX_TURNS", 4)
    loop.done_at = 0
    result = asyncio.run(loop._run("a capped task"))
    assert result["turns"] == 4 and "exhausted" in result["result"]


def test_stages_are_exclusive_add_up_and_the_parts_are_put_back() -> None:
    now = [0.0]

    class Parts:
        async def inner(self):
            now[0] += 2.0

        async def outer(self):
            now[0] += 1.0
            await self.inner()

    real = Parts.outer
    watch = vision_timing.Stopwatch(clock=lambda: now[0])
    watch.wrap(Parts, "inner", "in")
    watch.wrap(Parts, "outer", "out", before=watch.next_turn)

    async def go():
        await Parts().outer()
        now[0] += 0.5
        await Parts().outer()
    asyncio.run(go())
    watch.restore()
    turns = watch.report()["turns"][1:]
    assert turns[0]["stages"] == {"in": 2.0, "out": 1.0, vision_timing.OTHER: 0.5}
    assert [t["seconds"] for t in turns] == [3.5, 3.0]
    assert Parts.outer is real


def test_every_part_the_stopwatch_times_exists() -> None:
    watch = vision_timing.Stopwatch()
    try:
        vision_timing.attach(watch)
    finally:
        watch.restore()
