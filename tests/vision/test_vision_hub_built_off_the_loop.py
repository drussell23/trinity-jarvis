"""The vision intelligence hub is imported and built off the event loop.

2026-11-28 12:34:45, live: the first "what's on my screen" held the loop
0.56 s importing ``vision_intelligence_hub`` (its constructor imports five
modules) inside ``VisionActivator.ensure_vision``.
"""
from __future__ import annotations

import asyncio
import sys
import threading
import types

from backend.vision import vision_activator as va


def test_the_hub_is_imported_and_constructed_on_a_worker_thread(monkeypatch):
    built_on = []

    class Hub:
        def __init__(self) -> None:
            built_on.append(threading.current_thread())

        def on_frame(self, *a, **k) -> None:
            pass

    class Pipeline:
        def __init__(self, **kw) -> None:
            self.subscribers = []

        async def start(self) -> None:
            pass

        def subscribe(self, fn) -> None:
            self.subscribers.append(fn)

    hub_module = types.ModuleType("backend.vision.intelligence.vision_intelligence_hub")
    hub_module.VisionIntelligenceHub = Hub
    monkeypatch.setitem(sys.modules, "backend.vision.intelligence.vision_intelligence_hub", hub_module)
    pipe_module = types.ModuleType("backend.vision.realtime.frame_pipeline")
    pipe_module.FramePipeline = Pipeline
    monkeypatch.setitem(sys.modules, "backend.vision.realtime.frame_pipeline", pipe_module)

    async def go():
        activator = va.VisionActivator()
        loop_thread = threading.current_thread()
        await activator.ensure_vision()
        return activator, loop_thread
    activator, loop_thread = asyncio.run(go())
    assert built_on and built_on[0] is not loop_thread
    assert isinstance(activator._intel_hub, Hub)
    assert activator._frame_pipeline.subscribers == [activator._intel_hub.on_frame]


def test_the_activator_no_longer_imports_the_hub_inline():
    import ast
    from pathlib import Path
    tree = ast.parse(Path(va.__file__).read_text(encoding="utf-8"))
    inline = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
              and (n.module or "").endswith("vision_intelligence_hub")]
    assert inline == []
