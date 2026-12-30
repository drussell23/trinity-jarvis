"""The visual pipeline runs on Windows (2026-10-19).

It was skipped on every Windows boot: it required Ghost Display (a macOS
virtual display) to be "complete", and Ghost Display is macOS-only. Lifting
that gate alone would have reported "Visual Pipeline ready" with no frames:
every FramePipeline backend (SCK, its SHM bridge, `screencapture`) is
macOS's, and VisionCortex's fallback is the analyzer's `screencapture` loop.
Now the frame pipeline captures the current Windows desktop through the
desktop agent (PrintWindow), the kernel starts the agent when it is not
running, and VisionCortex reads the main display's one stream where capture
is native (it owned a second pipeline until Memory Sovereign's change 10).
"""
from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

import numpy as np
import pytest

from backend.vision.realtime import frame_pipeline as fp
from backend.vision.windows_desktop import agent


# ------------------------------------------------------------ the predicate
def test_native_capture_is_the_windows_desktop_agent(monkeypatch):
    monkeypatch.setattr(fp.sys, "platform", "win32")
    assert fp.FramePipeline.native_capture_available() is True
    monkeypatch.setattr(fp.sys, "platform", "darwin")
    assert fp.FramePipeline.native_capture_available() is False


# ------------------------------------------------------ the capture backend
class _Capture:
    def __init__(self, ok=True, error=None):
        self.ok, self.error, self.detail = ok, error, ""

    def to_array(self):
        return np.full((4, 6, 3), 7, dtype=np.uint8)


class _Provider:
    def __init__(self, script):
        self.script = list(script)
        self.captured = []

    async def enumerate_all_spaces_async(self, include_display_info=True):
        return [{"space_id": 1, "is_current": False}, {"space_id": 2, "is_current": True}]

    async def capture_space_async(self, space_id, max_dim=None):
        self.captured.append((space_id, max_dim))
        return self.script.pop(0) if self.script else _Capture()


def _run_pipeline(monkeypatch, provider, *, agent_up=True, cycles=3):
    import backend.vision.windows_desktop.provider as prov
    ensured = []

    async def ensure(timeout_s=None):
        ensured.append(True)
        return agent_up

    monkeypatch.setattr(agent, "ensure_agent", ensure)
    monkeypatch.setattr(prov, "WindowsDesktopProvider", lambda: provider)
    monkeypatch.setenv("VISION_WINDOWS_CAPTURE_FPS", "50")
    monkeypatch.setenv("VISION_WINDOWS_CAPTURE_MAX_DIM", "640")
    pipeline = fp.FramePipeline(use_sck=True, motion_detect=False)

    async def main():
        pipeline._running = True
        task = asyncio.ensure_future(pipeline._windows_desktop_capture_loop())
        await asyncio.sleep(cycles / 50.0 + 0.1)
        pipeline._running = False
        await asyncio.wait_for(task, timeout=2)

    asyncio.run(main())
    return pipeline, ensured


def test_frames_of_the_current_desktop_are_enqueued(monkeypatch):
    provider = _Provider([])
    pipeline, _ = _run_pipeline(monkeypatch, provider)
    assert provider.captured and all(c == (2, 640) for c in provider.captured)  # the current desktop
    frame = pipeline.latest_frame
    assert frame is not None and (frame.width, frame.height) == (6, 4)
    assert frame.scale_factor == 1.0


def test_an_agent_that_goes_away_is_started_again(monkeypatch):
    provider = _Provider([_Capture(ok=False, error="agent_unreachable")])
    _, ensured = _run_pipeline(monkeypatch, provider)
    assert len(ensured) >= 2            # once to begin, once when it went away


def test_no_agent_means_no_frames_and_no_pretence(monkeypatch):
    provider = _Provider([])
    pipeline, _ = _run_pipeline(monkeypatch, provider, agent_up=False)
    assert provider.captured == [] and pipeline.latest_frame is None


def test_auto_selects_the_windows_backend_on_windows(monkeypatch):
    monkeypatch.setattr(fp.sys, "platform", "win32")
    monkeypatch.delenv("VISION_CAPTURE_BACKEND", raising=False)
    chosen = []

    async def windows(self):
        chosen.append("windows")

    async def shm(self):
        chosen.append("shm")

    monkeypatch.setattr(fp.FramePipeline, "_windows_desktop_capture_loop", windows)
    monkeypatch.setattr(fp.FramePipeline, "_shm_capture_loop", shm)
    asyncio.run(fp.FramePipeline(use_sck=True)._sck_capture_loop())
    assert chosen == ["windows"]


# ------------------------------------------------------------ the agent
def _agent(monkeypatch, *, healthy_after=None, platform="win32"):
    """healthy_after: None = never healthy; n = healthy from the n-th probe on."""
    probes = {"n": 0}
    spawned = []

    async def healthy(provider=None):
        probes["n"] += 1
        return healthy_after is not None and probes["n"] >= healthy_after

    monkeypatch.setattr(agent, "agent_healthy", healthy)
    monkeypatch.setattr(agent, "_spawn", lambda: spawned.append(True) or 4242)
    monkeypatch.setattr(agent.sys, "platform", platform)
    monkeypatch.setattr(agent, "_start_lock", None)
    monkeypatch.setenv("JARVIS_DESKTOP_AGENT_POLL_S", "0.05")
    return spawned


def test_a_running_agent_is_used_as_is(monkeypatch):
    spawned = _agent(monkeypatch, healthy_after=1)
    assert asyncio.run(agent.ensure_agent()) is True and spawned == []


def test_a_missing_agent_is_started_and_waited_for(monkeypatch):
    spawned = _agent(monkeypatch, healthy_after=4)
    assert asyncio.run(agent.ensure_agent(timeout_s=2)) is True and spawned == [True]


def test_an_agent_that_never_answers_is_reported(monkeypatch):
    spawned = _agent(monkeypatch, healthy_after=None)
    assert asyncio.run(agent.ensure_agent(timeout_s=0.3)) is False and spawned == [True]


def test_wsl_cannot_start_the_agent(monkeypatch):
    spawned = _agent(monkeypatch, healthy_after=None, platform="linux")
    assert asyncio.run(agent.ensure_agent()) is False and spawned == []


def test_concurrent_callers_share_one_start(monkeypatch):
    spawned = _agent(monkeypatch, healthy_after=6)

    async def main():
        return await asyncio.gather(*(agent.ensure_agent(timeout_s=2) for _ in range(3)))

    assert asyncio.run(main()) == [True, True, True] and spawned == [True]


# ------------------------------------------------------------- VisionCortex
def test_vision_cortex_starts_no_pipeline_where_capture_is_native(monkeypatch):
    """It reads the stream its one owner runs, held by its perception loop
    (tests/vision/realtime/test_vision_cortex_one_stream.py)."""
    from backend.vision.realtime import vision_cortex as vc
    events = []

    async def start(self):
        events.append("start")

    async def stop(self):
        events.append("stop")

    monkeypatch.setattr(fp.FramePipeline, "native_capture_available", staticmethod(lambda: True))
    monkeypatch.setattr(fp.FramePipeline, "start", start)
    monkeypatch.setattr(fp.FramePipeline, "stop", stop)
    monkeypatch.setitem(sys.modules, "backend.vision.continuous_screen_analyzer", None)

    cortex = vc.VisionCortex()

    async def main():
        await cortex._discover_subsystems()
        assert cortex._reads_main_stream and cortex._frame_pipeline is None
        cortex._running = True
        await cortex.shutdown()

    asyncio.run(main())
    assert events == []
    assert cortex._frame_pipeline is None


# ------------------------------------------------------------ the kernel
def _kernel_src() -> str:
    return Path("unified_supervisor.py").read_text(encoding="utf-8")


def test_capture_is_granted_where_no_os_permission_gates_it():
    src = _kernel_src()
    start = src.index("    async def _check_startup_permissions(self)")
    body = src[start:start + 1500]
    assert 'if sys.platform != "darwin":' in body
    assert "self._screen_recording_granted = True" in body.split("return", 1)[0]


def test_the_gate_accepts_the_native_desktop_and_brings_up_the_agent():
    src = _kernel_src()
    start = src.index("    async def _initialize_visual_pipeline(self)")
    body = src[start:start + 4000]
    assert "_native_display = FramePipeline.native_capture_available()" in body
    assert "if not await ensure_agent():" in body
    assert 'if ghost_display_status != "complete" and not _native_display:' in body


def test_vision_cortex_defaults_to_the_operators_ambient_policy():
    """Whether JARVIS watches the screen unasked is the ambient policy's
    (backend.core.ambient_context, JARVIS_AMBIENT_MODE) on every host -- a
    host that wants continuous awareness (a Windows desktop) says so there.
    It used to default to the on-demand vision loop's flag, which turned
    continuous capture and spoken observations on with it (2026-11-14)."""
    src = _kernel_src()
    start = src.index('if _get_env_bool("JARVIS_VISION_CORTEX_ENABLED",')
    assert "continuous_vision_allowed()" in src[start:start + 200]
    assert "JARVIS_VISION_LOOP_ENABLED" not in src[start:start + 200]


def test_the_agents_dependencies_are_part_of_the_body_environment():
    from backend.core import body_environment as be
    files = [p.name + ":" + p.parent.name for p in
             be._closure(Path("backend/requirements-windows.txt").resolve())]
    assert "requirements-windows.txt:windows_desktop" in files
