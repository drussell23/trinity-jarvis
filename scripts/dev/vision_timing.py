#!/usr/bin/env python3
"""Where a vision task's time goes: looking, the model, acting, settling.

Runs the real vision loop (backend/vision/lean_loop.py) with a stopwatch
around its parts, and changes nothing in it.

    python3 scripts/dev/vision_timing.py                        # looks only: never clicks or types
    python3 scripts/dev/vision_timing.py --task "open Finder"   # a REAL task: it uses the Mac

Either way screenshots go to whichever vision model JARVIS is set up to use
(printed at the end), so close anything private first. The report holds
timings and action names, never what was on the screen.

Stages are exclusive: time inside a part that is itself timed is counted
there and nowhere else, so a run's stages add up to its total.
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import functools
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CAPTURE, WINDOWS, CONTROLS = "take the picture", "list the windows", "read the controls"
PREPARE, MIND, CLAUDE = "prepare the prompt", "wait for the model (J-Prime's choice)", "wait for the model (Claude)"
ACT, SETTLE, OTHER = "click / type", "wait for the screen to settle", "everything else"

_open: "contextvars.ContextVar[Optional[Dict[str, float]]]" = contextvars.ContextVar("vision_timing", default=None)


class Stopwatch:
    """Exclusive time per stage, per turn. Turn 0 is what came before the first."""

    def __init__(self, clock: Callable[[], float] = time.perf_counter) -> None:
        self.clock = clock
        self.turns: List[Dict[str, Any]] = []
        self.models: Dict[str, int] = {}
        self._undo: List[Callable[[], None]] = []
        self.next_turn()

    def next_turn(self) -> None:
        self.turns.append({"start": self.clock(), "stages": {}, "actions": []})

    def wrap(self, owner: Any, name: str, stage: str, *, seen: Optional[Callable[..., None]] = None,
             before: Optional[Callable[[], None]] = None) -> None:
        """Time the coroutine function *owner.name* as *stage*. *seen* is handed its answer and arguments."""
        real = getattr(owner, name)

        @functools.wraps(real)
        async def timed(*args: Any, **kwargs: Any) -> Any:
            if before is not None:
                before()
            stages = self.turns[-1]["stages"]
            parent, mine = _open.get(), {"inner": 0.0}
            token, start = _open.set(mine), self.clock()
            try:
                answer = await real(*args, **kwargs)
            finally:
                spent = self.clock() - start
                _open.reset(token)
                if parent is not None:
                    parent["inner"] += spent
                stages[stage] = stages.get(stage, 0.0) + spent - mine["inner"]
            if seen is not None:
                seen(answer, *args, **kwargs)
            return answer

        setattr(owner, name, timed)
        self._undo.append(lambda: setattr(owner, name, real))

    def restore(self) -> None:
        while self._undo:
            self._undo.pop()()

    def report(self) -> Dict[str, Any]:
        end, turns = self.clock(), []
        for i, turn in enumerate(self.turns):
            until = self.turns[i + 1]["start"] if i + 1 < len(self.turns) else end
            whole = until - turn["start"]
            stages = dict(turn["stages"])
            stages[OTHER] = stages.get(OTHER, 0.0) + max(0.0, whole - sum(stages.values()))
            turns.append({"turn": i, "seconds": round(whole, 4), "actions": turn["actions"],
                          "stages": {k: round(v, 4) for k, v in stages.items()}})
        return {"models": self.models, "turns": turns}


def attach(watch: Stopwatch) -> None:
    """The stopwatch on the vision loop's own parts."""
    from backend.core import cursor_free, voice_brain_lane
    from backend.vision.lean_loop import LeanVisionLoop
    from backend.vision.local_vision_client import get_local_vision_client
    from backend.vision.loop_step import StepRunner

    def model(answer: Any, *_a: Any, **_k: Any) -> None:
        name = str(getattr(answer, "model", "") or "unnamed") + ("" if getattr(answer, "ok", True) else " (failed)")
        watch.models[name] = watch.models.get(name, 0) + 1

    def action(_answer: Any, *_a: Any, **kwargs: Any) -> None:
        watch.turns[-1]["actions"].append(str(kwargs.get("action") or "?"))

    watch.wrap(LeanVisionLoop, "_capture_cu_png", CAPTURE)
    watch.wrap(cursor_free, "look", WINDOWS)
    watch.wrap(cursor_free, "view", CONTROLS)
    watch.wrap(LeanVisionLoop, "_agentic_think", PREPARE)
    watch.wrap(type(get_local_vision_client()), "chat", MIND, seen=model)
    watch.wrap(LeanVisionLoop, "_agentic_ask_claude", CLAUDE)
    watch.wrap(voice_brain_lane, "claude_request", CLAUDE, seen=model)
    watch.wrap(LeanVisionLoop, "_execute_cu_action", ACT)
    watch.wrap(cursor_free, "press", ACT)
    watch.wrap(StepRunner, "_settled", SETTLE)
    watch.wrap(StepRunner, "act", OTHER, seen=action)
    watch.wrap(StepRunner, "begin_turn", OTHER, before=watch.next_turn)


async def look_only(watch: Stopwatch, looks: int) -> Dict[str, Any]:
    """*looks* pictures, each shown to the model. Its answer is never acted on."""
    from backend.core import task_budget
    from backend.vision.lean_loop import LeanVisionLoop
    from backend.vision.loop_step import StepRunner

    loop, answered = LeanVisionLoop.get_instance(), 0
    steps = StepRunner(loop)
    with task_budget.task_scope(profile="vision_task"):
        for _ in range(looks):
            looked, _verdict = await steps.begin_turn()
            if looked is None or not looked.png:
                return {"success": False, "result": "no picture: allow Screen Recording for this terminal app"}
            # Turn 2: the first turn also sends what JARVIS remembers about the user.
            said = await loop._agentic_think("Say in one line what app is in front.", [(looked.png, "")], [], 2)
            answered += said is not None
    return {"success": answered == looks, "result": f"the model answered {answered} of {looks} looks"}


async def measure(task: str, looks: int) -> Dict[str, Any]:
    from backend.vision.lean_loop import LeanVisionLoop
    from backend.vision.vision_activator import VisionActivator

    began = time.perf_counter()
    stream = await VisionActivator.get_instance().ensure_vision()
    ready = time.perf_counter() - began
    watch = Stopwatch()
    attach(watch)
    try:
        result = await (LeanVisionLoop.get_instance().run(task) if task else look_only(watch, looks))
    finally:
        watch.restore()
        report = watch.report()
        await VisionActivator.get_instance().shutdown()
    return {"mode": "task" if task else "look only", "platform": sys.platform, "live_stream": bool(stream),
            "stream_start_s": round(ready, 3), "success": bool(result.get("success")),
            "ended": str(result.get("stopped") or result.get("result") or "")[:200] if not task or not result.get(
                "success") else "done", **report}


def table(report: Dict[str, Any]) -> str:
    turns = [t for t in report["turns"] if t["turn"] > 0]
    if not turns:
        return "No turn was taken: " + report.get("ended", "")
    total = sum(t["seconds"] for t in turns) or 1e-9
    names = sorted({s for t in turns for s in t["stages"]},
                   key=lambda s: -sum(t["stages"].get(s, 0.0) for t in turns))
    lines = [f"{'stage':<40}{'typical turn':>14}{'slowest':>10}{'share':>8}"]
    for name in names:
        each = [t["stages"].get(name, 0.0) for t in turns]
        lines.append(f"{name:<40}{statistics.median(each):>13.2f}s{max(each):>9.2f}s{sum(each) / total:>8.0%}")
    whole = [t["seconds"] for t in turns]
    lines.append(f"{'WHOLE TURN':<40}{statistics.median(whole):>13.2f}s{max(whole):>9.2f}s{'':>8}")
    lines += ["", f"{len(turns)} turn(s), {total:.1f}s in all; live stream: {'yes' if report['live_stream'] else 'NO'} "
              f"(ready in {report['stream_start_s']:.2f}s)",
              "model(s): " + (", ".join(f"{m} x{n}" for m, n in report["models"].items()) or "none answered"),
              "ended: " + report["ended"]]
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Time each part of JARVIS's vision loop.")
    parser.add_argument("--task", default="", help="a real task to carry out (it clicks and types)")
    parser.add_argument("--looks", type=int, default=5, help="without --task: how many looks (default 5)")
    parser.add_argument("--out", default=os.path.join(tempfile.gettempdir(), "jarvis-vision-timing.json"))
    parser.add_argument("--yes", action="store_true", help="do not ask first")
    args = parser.parse_args(argv)
    if sys.platform != "darwin":
        print("Run this on the Mac: the capture stream and the hands it times are macOS's.")
        return 2
    if not args.yes:
        what = f"JARVIS will carry out: {args.task!r}, clicking and typing." if args.task else "Nothing will be clicked."
        if input(f"Screenshots go to JARVIS's vision model. {what} Go on? [y/N] ").strip().lower() not in ("y", "yes"):
            return 1
    from backend.core.env_bootstrap import load_env_once
    load_env_once()                                      # before the loop reads its settings
    report = asyncio.run(measure(args.task, max(1, args.looks)))
    fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as out:
        json.dump(report, out, indent=1)
    print("\n" + table(report) + f"\nsaved: {args.out}")
    return 0 if report["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
