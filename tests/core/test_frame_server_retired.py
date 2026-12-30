"""The frame server is gone; the loop's capture starts the in-process stream through its one owner.

Ferrari PR2-3 (reports/ferrari-pr2-audit-2026-11-25.md §5a). ``lean_loop``'s
capture tier 2 spawned ``frame_server.py``, a second capture process that
wrote JPEGs to a shared folder; under launchd its child lacked the Screen
Recording grant anyway, and it was the desktop engine's last import of O+V.
Tier 2 now starts the main display's stream -- the one tier 1 reads -- through
``VisionActivator.ensure_vision``, then reads the ring again once its first
frame is there, asked on evidence (``adaptive_poll.until``) and bounded by
``vision_loop.stream_start``.

No real stream, display or capture is touched: the activator and the ring
reader are stood in for.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path

import threading

import pytest

from backend.core import policy_file

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def loop(monkeypatch):
    from backend.vision import lean_loop
    runner = lean_loop.LeanVisionLoop.__new__(lean_loop.LeanVisionLoop)
    runner._capture_source = ""
    runner._shm_lock = threading.Lock()            # as __init__ makes it: the one SHM reader, one read at a time
    return runner


class Activator:
    def __init__(self, starts=True):
        self.starts, self.asked, self.reads = starts, 0, 0

    async def ensure_vision(self):
        self.asked += 1
        return self.starts

    def reading(self):
        """Each in-process read of the stream is the task's lease use."""
        self.reads += 1


@pytest.fixture
def activator(monkeypatch):
    from backend.vision import vision_activator
    found = Activator()
    monkeypatch.setattr(vision_activator.VisionActivator, "get_instance", staticmethod(lambda: found))
    return found


def frames(loop, monkeypatch, answers):
    """The ring reader answering *answers* in turn (then the last one)."""
    asked = []

    def read():
        asked.append(1)
        return answers.pop(0) if len(answers) > 1 else answers[0]
    monkeypatch.setattr(loop, "_try_shm_direct", read)
    return asked


@pytest.fixture
def stream_policy(monkeypatch):
    real = policy_file.section

    def section(name, values={"first_frame_wait_s": 1.0, "first_ask_s": 0.01}):
        found = dict(real(name))
        if name == "vision_loop":
            found["stream_start"] = dict(values)
        return found
    monkeypatch.setattr(policy_file, "section", section)
    return section


# ------------------------------------------------------------------ the tier
def test_with_no_live_stream_its_owner_starts_it_and_its_first_frame_is_read(loop, activator, stream_policy,
                                                                            monkeypatch):
    asked = frames(loop, monkeypatch, [None, None, "frame-png"])
    assert asyncio.run(loop._start_stream_and_read()) == "frame-png"
    assert activator.asked == 1 and len(asked) == 3                    # asked again until the frame came


def test_the_cascade_names_where_the_frame_came_from_and_never_starts_a_live_stream(loop, activator, stream_policy,
                                                                                   monkeypatch):
    import sys
    if sys.platform == "win32":
        pytest.skip("the macOS cascade")
    frames(loop, monkeypatch, ["live-frame"])
    assert asyncio.run(loop._capture_cu_png()) == "live-frame"
    assert loop._capture_source == "shm_direct" and activator.asked == 0   # tier 1: nothing started
    answers = [None, "started-frame"]

    def read():
        return answers.pop(0) if len(answers) > 1 else answers[0]
    monkeypatch.setattr(loop, "_try_shm_direct", read)
    assert asyncio.run(loop._capture_cu_png()) == "started-frame"
    assert loop._capture_source == "stream_started" and activator.asked == 1
    assert activator.reads >= 1                                      # the read used the task's lease


def test_a_stream_that_cannot_start_falls_to_screencapture(loop, stream_policy, monkeypatch, caplog):
    import sys
    from backend.vision import vision_activator
    refused = Activator(starts=False)
    monkeypatch.setattr(vision_activator.VisionActivator, "get_instance", staticmethod(lambda: refused))
    frames(loop, monkeypatch, [None])

    async def fallback():
        return "screencapture-frame"
    monkeypatch.setattr(loop, "_screencapture_fallback", fallback)
    caplog.set_level(logging.INFO, logger="backend.vision.lean_loop")
    assert asyncio.run(loop._start_stream_and_read()) is None
    assert any("could not be started" in r.getMessage() for r in caplog.records)
    if sys.platform != "win32":
        assert asyncio.run(loop._capture_cu_png()) == "screencapture-frame"
        assert loop._capture_source == "screencapture"


def test_a_stream_that_gives_no_frame_in_time_is_said_and_not_waited_past_its_bound(loop, activator, monkeypatch,
                                                                                    stream_policy, caplog):
    import time
    asked = frames(loop, monkeypatch, [None])
    monkeypatch.setattr(policy_file, "section", lambda name, real=policy_file.section: (
        {**stream_policy(name, {"first_frame_wait_s": 0.2, "first_ask_s": 0.02})} if name == "vision_loop" else {}))
    caplog.set_level(logging.INFO, logger="backend.vision.lean_loop")
    began = time.monotonic()
    assert asyncio.run(loop._start_stream_and_read()) is None
    took = time.monotonic() - began
    assert 0.15 <= took < 1.5 and len(asked) >= 2
    assert any("no frame within 0.2s" in r.getMessage() for r in caplog.records)


@pytest.mark.parametrize("values", [{}, {"first_frame_wait_s": 1.0}, {"first_frame_wait_s": 0, "first_ask_s": 0.1},
                                    {"first_frame_wait_s": "x", "first_ask_s": 0.1},
                                    {"first_frame_wait_s": 1.0, "first_ask_s": -1}])
def test_without_its_bound_in_the_policy_nothing_is_started_for_a_capture(loop, activator, monkeypatch, values,
                                                                         stream_policy, caplog):
    monkeypatch.setattr(policy_file, "section", lambda name: stream_policy(name, values))
    frames(loop, monkeypatch, ["never-read"])
    caplog.set_level(logging.WARNING, logger="backend.vision.lean_loop")
    assert asyncio.run(loop._start_stream_and_read()) is None
    assert activator.asked == 0
    assert any("stream_start" in r.getMessage() and "not in the policy" in r.getMessage() for r in caplog.records)


def test_the_shipped_policy_bounds_the_stream_start_and_has_no_frame_server():
    vision = policy_file.section("vision_loop")
    declared = vision["stream_start"]
    assert float(declared["first_frame_wait_s"]) > 0 and float(declared["first_ask_s"]) > 0
    assert "frame_server" not in vision


# ------------------------------------------------------------------ gone, and nothing left pointing at it
def test_the_frame_server_and_its_launcher_are_gone_and_the_loop_keeps_nothing_of_them():
    from backend.vision import lean_loop
    assert not (REPO / "backend/vision/frame_server.py").exists() and not (REPO / "scripts/ferrari.sh").exists()
    for name in ("_try_frame_server_capture", "_ensure_frame_server"):
        assert not hasattr(lean_loop.LeanVisionLoop, name), name
    source = (REPO / "backend/vision/lean_loop.py").read_text(encoding="utf-8")
    assert "_frame_server_proc" not in source and "_frame_server_ready" not in source
    assert "spawn_off_loop" not in source and "readline_off_loop" not in source


def test_the_desktop_engine_imports_nothing_from_o_v_any_more():
    """The last fenced edge was the frame server's worker lifeline: the
    engine's fence (tests/host_paths.py ENGINE_OV_IMPORTS) is empty."""
    from tests import host_paths as hp
    assert hp.ENGINE_OV_IMPORTS == {}
