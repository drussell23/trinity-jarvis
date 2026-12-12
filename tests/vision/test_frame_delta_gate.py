"""The vision model is asked again only when the screen changed since the
frame it last described (backend/vision/frame_delta.py).

Before: ``_needs_full_analysis`` re-ran the model every
VISION_FULL_ANALYSIS_INTERVAL seconds on an unchanged screen, and the only
frame diff (24x24 mean, 10 % threshold, previous frame only) could not see a
new chat line -- so the timer did all the work and every static screen cost a
GPU request beside the 30B.
"""

from __future__ import annotations

import asyncio
import threading

import numpy as np
import pytest
from PIL import Image

from backend.vision.frame_delta import DeltaConfig, FrameDeltaGate

W, H = 1440, 900


def _config(**over) -> DeltaConfig:
    base = dict(signature_cells=160, cell_noise=0.04, change_fraction=0.004,
                volatility_halflife=8.0, volatile_rate=0.6, retry_max_s=300.0)
    base.update(over)
    return DeltaConfig(**base)


def _desktop(seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    frame = np.full((H, W, 3), 40, dtype=np.uint8)
    # Blocky "UI": windows and text-ish bars of varied brightness.
    for _ in range(60):
        x, y = rng.integers(0, W - 200), rng.integers(0, H - 40)
        w, h = rng.integers(40, 200), rng.integers(8, 40)
        frame[y:y + h, x:x + w] = rng.integers(0, 255, 3)
    return frame


def _paint(frame: np.ndarray, x: int, y: int, w: int, h: int, value: int) -> np.ndarray:
    out = frame.copy()
    out[y:y + h, x:x + w] = value
    return out


def test_first_frame_is_worth_a_look_and_a_static_screen_never_again():
    gate = FrameDeltaGate(_config())
    frame = _desktop()
    first = gate.observe(frame)
    assert first.worth_analysis and not first.changed
    gate.mark_analyzed(first)
    for _ in range(20):
        again = gate.observe(frame.copy())
        assert not again.worth_analysis and not again.changed
        assert again.fingerprint == first.fingerprint


def test_a_new_chat_line_is_seen():
    gate = FrameDeltaGate(_config())
    frame = _desktop()
    gate.mark_analyzed(gate.observe(frame))
    # One 600x22 px line of text appearing (~1 % of the screen).
    line = gate.observe(_paint(frame, 300, 600, 600, 22, 230))
    assert line.changed and line.worth_analysis


def test_a_blinking_cursor_is_noise():
    gate = FrameDeltaGate(_config())
    frame = _desktop()
    gate.mark_analyzed(gate.observe(frame))
    cursor = gate.observe(_paint(frame, 700, 300, 2, 18, 255))
    assert not cursor.worth_analysis


def test_slow_change_accumulates_against_the_analyzed_frame():
    gate = FrameDeltaGate(_config())
    frame = _desktop()
    gate.mark_analyzed(gate.observe(frame))
    typed, worth_at = frame, None
    for i in range(40):  # one "word" per frame along a line
        typed = _paint(typed, 100 + i * 30, 820, 24, 16, 250)
        delta = gate.observe(typed)
        assert delta.frame_change < delta.threshold, "each step alone is below the gate"
        if delta.worth_analysis:
            worth_at = i
            break
    assert worth_at is not None, "accumulated typing never reached the model"
    assert worth_at > 0


def test_a_playing_video_becomes_ambient_and_stops_triggering():
    gate = FrameDeltaGate(_config())
    frame = _desktop()
    gate.mark_analyzed(gate.observe(frame))
    rng = np.random.default_rng(1)

    def scene():
        # Video content is coherent at block scale, not per-pixel noise.
        coarse = rng.integers(0, 255, (6, 10, 3), dtype=np.uint8)
        return np.repeat(np.repeat(coarse, 50, axis=0), 50, axis=1)

    results = []
    for _ in range(30):
        video = frame.copy()
        video[100:400, 900:1400] = scene()
        delta = gate.observe(video)
        if delta.worth_analysis:
            gate.mark_analyzed(delta)
        results.append(delta)
    assert results[0].changed
    assert not results[-1].changed and not results[-1].worth_analysis
    assert results[-1].volatile_fraction > 0.05
    # The rest of the screen is still watched while the video plays.
    video = frame.copy()
    video[100:400, 900:1400] = scene()
    dialog = gate.observe(_paint(video, 100, 500, 400, 200, 250))
    assert dialog.changed and dialog.worth_analysis


def test_resolution_change_is_worth_a_look():
    gate = FrameDeltaGate(_config())
    gate.mark_analyzed(gate.observe(_desktop()))
    assert gate.observe(np.zeros((1080, 1920, 3), dtype=np.uint8)).worth_analysis


def test_pil_and_array_frames_agree_and_non_images_are_no_evidence():
    gate = FrameDeltaGate(_config())
    frame = _desktop()
    a = gate.observe(frame)
    b = gate.observe(Image.fromarray(frame))
    assert a.fingerprint == b.fingerprint and not b.changed
    assert gate.observe(b"not an image") is None
    assert gate.observe(np.zeros((0, 0), dtype=np.uint8)) is None


def test_tunables_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("VISION_DELTA_CHANGE_FRACTION", "0.02")
    monkeypatch.setenv("VISION_DELTA_CELL_NOISE", "garbage")
    cfg = DeltaConfig.from_env()
    assert cfg.change_fraction == 0.02
    assert cfg.cell_noise == 0.04


# ---------------------------------------------------------------------------
# The analyzer asks the model only when the gate says so, off the loop
# ---------------------------------------------------------------------------

class _CountingHandler:
    def __init__(self) -> None:
        self.describes = 0

    async def capture_screen(self):
        return None

    async def describe_screen(self, params):
        self.describes += 1
        return {"success": True, "description": f"screen #{self.describes}", "data": {}}


def _analyzer(monkeypatch):
    pytest.importorskip("psutil")
    from backend.vision.continuous_screen_analyzer import MemoryAwareScreenAnalyzer

    handler = _CountingHandler()
    analyzer = MemoryAwareScreenAnalyzer(handler)
    analyzer._delta_gate = FrameDeltaGate(_config())

    async def memory_ok(_mb):
        return True, None

    analyzer._check_analysis_memory = memory_ok
    analyzer.config["cache_duration_seconds"] = 1e-6
    return analyzer, handler


def test_static_screen_asks_the_model_once_even_after_the_interval(monkeypatch):
    analyzer, handler = _analyzer(monkeypatch)
    monkeypatch.setenv("VISION_FULL_ANALYSIS_INTERVAL", "0")
    image = Image.fromarray(_desktop())

    async def run():
        for t in range(6):
            await analyzer.inject_frame(image.copy(), float(t))

    asyncio.run(run())
    assert handler.describes == 1
    stats = analyzer.get_event_stats()["frame_delta"]
    assert stats["observed"] == 6 and stats["analyzed"] == 1 and stats["culled"] == 5


def test_a_changed_screen_asks_again(monkeypatch):
    analyzer, handler = _analyzer(monkeypatch)
    frame = _desktop()

    async def run():
        await analyzer.inject_frame(Image.fromarray(frame), 0.0)
        await analyzer.inject_frame(Image.fromarray(frame), 1.0)
        await analyzer.inject_frame(Image.fromarray(_paint(frame, 200, 200, 500, 300, 250)), 2.0)

    asyncio.run(run())
    assert handler.describes == 2


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_a_failed_analysis_holds_the_gate_back_with_doubling_retries(monkeypatch):
    """Before: a failed analysis left the frame pending, so every frame asked
    again -- the live log showed the dead lane asked every 5-9 s forever."""
    from backend.vision import frame_delta

    clock = _Clock()
    monkeypatch.setattr(frame_delta.time, "monotonic", clock)
    analyzer, handler = _analyzer(monkeypatch)
    asked_at = []

    async def failing_three_times(params):
        asked_at.append(clock.now)
        handler.describes += 1
        if handler.describes <= 3:
            return {"success": False, "error": "vision_lane_unavailable"}
        return {"success": True, "description": "a desktop", "data": {}}

    handler.describe_screen = failing_three_times
    image = Image.fromarray(_desktop())

    async def run():
        for t in range(10):
            clock.now = float(t)
            await analyzer.inject_frame(image.copy(), float(t))

    asyncio.run(run())
    # Frames arrive 1 s apart: fail at 0 (no interval measured yet, no hold),
    # at 1 (hold 2 s), at 3 (hold 4 s); succeed at 7; the static screen after
    # that is never asked again.
    assert asked_at == [0.0, 1.0, 3.0, 7.0]
    stats = analyzer.get_event_stats()["frame_delta"]
    assert stats["failed"] == 3 and stats["analyzed"] == 1
    assert stats["consecutive_failures"] == 0
    # A failure is not an analysis: the state holds the one success only.
    assert analyzer.current_screen_state["last_analysis"] == "a desktop"


def test_the_hold_is_capped_and_a_success_clears_it():
    gate = FrameDeltaGate(_config(retry_max_s=5.0))
    frame = _desktop()
    gate.observe(frame, now=0.0)
    gate.observe(frame, now=2.0)  # measured interval: 2 s
    holds = [gate.mark_failed(now=2.0) for _ in range(4)]
    assert holds == [2.0, 4.0, 5.0, 5.0]
    held = gate.observe(frame, now=3.0)
    assert held.held and not held.worth_analysis
    gate.mark_analyzed(held)
    assert not gate.observe(_paint(frame, 0, 0, 400, 400, 250), now=3.5).held


def test_the_model_describes_the_frame_phase_one_captured(monkeypatch):
    """Before: Phase 2 dropped the injected frame and asked the handler to
    capture again, through a capture chain with no backend on this host."""
    analyzer, handler = _analyzer(monkeypatch)
    seen = []

    async def describe(params):
        seen.append(params.get("screenshot"))
        return {"success": True, "description": "a desktop", "data": {}}

    handler.describe_screen = describe
    image = Image.fromarray(_desktop())
    asyncio.run(analyzer.inject_frame(image, 0.0))
    assert len(seen) == 1 and seen[0] is image


def test_the_delta_runs_off_the_event_loop(monkeypatch):
    from backend.core import async_offload

    if not async_offload.offload_enabled():
        pytest.skip("offload disabled in this environment")
    analyzer, _ = _analyzer(monkeypatch)
    threads = []
    real = analyzer._delta_gate.observe

    def spy(frame):
        threads.append(threading.get_ident())
        return real(frame)

    analyzer._delta_gate.observe = spy

    async def run():
        await analyzer.inject_frame(Image.fromarray(_desktop()), 0.0)
        return threading.get_ident()

    loop_thread = asyncio.run(run())
    assert threads and loop_thread not in threads
