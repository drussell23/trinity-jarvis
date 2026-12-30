"""Starting sight loads no machine-learning library into the kernel (Memory Sovereign).

Until 2026-12-29 the first look built ``VisionIntelligenceHub``: five modules with no method to
take a frame or give an answer, and PyTorch, scikit-learn, transformers and sentence-transformers
with them (245 MB in a process that already held the old analyzer). Each case runs in a fresh
process, because in this one another test may have loaded them. No screen is captured: the
stream's own start and stop are stand-ins, and everything around them is real.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
HEAVY = ("torch", "sklearn", "transformers", "sentence_transformers")

_PROBE = """
import asyncio, json, os, sys
sys.path[:0] = [os.getcwd(), os.path.join(os.getcwd(), "backend")]
{before}
from backend.vision import lean_loop
from backend.vision.realtime import frame_pipeline
from backend.vision.vision_activator import VisionActivator
if sys.platform == "darwin":
    import backend.vision.macos_video_capture_advanced
calls = []

async def start(self):
    calls.append("start")

async def stop(self):
    calls.append("stop")
frame_pipeline.FramePipeline.start, frame_pipeline.FramePipeline.stop = start, stop

async def go():
    activator = VisionActivator()
    started = await activator.ensure_vision()
    subscribers = len(activator._frame_pipeline._frame_subscribers)
    await activator.shutdown()
    return started, subscribers
started, subscribers = asyncio.run(go())
print("ANSWER " + json.dumps(dict(started=started, subscribers=subscribers, calls=calls,
                                  heavy=[name for name in {heavy!r} if name in sys.modules])))
"""

#: What the kernel builds at every boot, before the first look.
_ANALYZER = """
from vision.claude_vision_analyzer_main import ClaudeVisionAnalyzer
ClaudeVisionAnalyzer("not-a-key")
"""


@pytest.mark.parametrize("before", ["", _ANALYZER], ids=["alone", "after the old analyzer"])
def test_starting_sight_loads_no_machine_learning_library(before: str) -> None:
    ran = subprocess.run([sys.executable, "-c", _PROBE.format(before=before, heavy=HEAVY)], cwd=str(REPO),
                         capture_output=True, text=True, timeout=300)
    answers = [line for line in ran.stdout.splitlines() if line.startswith("ANSWER ")]
    assert answers, ran.stderr[-2000:]
    # Started for real, nobody handed its frames, and none of the libraries came with it.
    assert json.loads(answers[-1][len("ANSWER "):]) == {
        "started": True, "subscribers": 0, "calls": ["start", "stop"], "heavy": []}
