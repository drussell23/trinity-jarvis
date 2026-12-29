"""VisionCortex, enabled, starts no second main-display stream (Memory Sovereign, change 10).

Where the frame pipeline has a native capture backend (Windows) the cortex started a pipeline
of its own beside the one VisionActivator owns. Its perception loop now holds the owner's
stream as a lease: one stream however many read it, stopped by "stop looking" like every other
reader and read again after "look again".

Every stream is a fake: nothing is captured, and no screen or cursor is touched. No analyzer
and no monitor are there, so enabling the cortex starts nothing else.
"""
from __future__ import annotations

import ast
import asyncio
import logging
import sys
import time
import types
from pathlib import Path
from typing import Any, Callable, List, Optional

import pytest

from backend.core import leases, policy_file
from backend.vision import vision_activator as va
from backend.vision.realtime import frame_pipeline as fp
from backend.vision.realtime import vision_cortex as vc
from tests.support import ast_contract


class Pipe:
    """A frame pipeline that captures nothing."""
    made: List["Pipe"] = []
    native = True
    start_fails = ""

    def __init__(self, **kw: Any) -> None:
        self.kw = kw
        self.failure: Optional[str] = None
        self.failure_terminal = False
        self.latest_frame = None
        self.is_running = False
        self.started = self.stopped = 0
        Pipe.made.append(self)

    @staticmethod
    def native_capture_available() -> bool:
        return Pipe.native

    async def start(self) -> None:
        if Pipe.start_fails:
            raise RuntimeError(Pipe.start_fails)
        self.started += 1
        self.is_running = True

    async def stop(self) -> None:
        self.stopped += 1
        self.is_running = False

    def subscribe(self, fn: Any) -> None:
        pass


class Hub:
    def on_frame(self, *a: Any) -> None:
        pass


@pytest.fixture
def owner(monkeypatch):
    """The main display's one owner (VisionActivator) over fake pipelines, on a host whose
    capture is native; the cortex's loop turns without its wait."""
    real = policy_file.section
    declared = dict(real("vision_loop"))
    declared["main_display"] = {"linger_s": 0.0}
    monkeypatch.setattr(policy_file, "section", lambda name: dict(declared) if name == "vision_loop" else real(name))
    hub = types.ModuleType("backend.vision.intelligence.vision_intelligence_hub")
    hub.VisionIntelligenceHub = Hub
    monkeypatch.setitem(sys.modules, hub.__name__, hub)
    for absent in ("backend.vision.continuous_screen_analyzer", "backend.vision.multi_space_monitor"):
        monkeypatch.setitem(sys.modules, absent, None)
    monkeypatch.setattr(fp, "FramePipeline", Pipe)
    monkeypatch.setattr(vc, "_NORMAL_INTERVAL", 0.001)
    Pipe.made, Pipe.native, Pipe.start_fails = [], True, ""
    leases.SIGHT.reset_for_tests()
    activator = va.VisionActivator()
    monkeypatch.setattr(va.VisionActivator, "_instance", activator)
    yield activator
    leases.SIGHT.reset_for_tests()
    vc.VisionCortex.set_instance(None)


def _enabled() -> Any:
    """A cortex, and what each turn of its loop read from (None: nothing)."""
    cortex = vc.VisionCortex()
    turns: List[Any] = []

    async def cycle() -> None:
        turns.append(cortex._frame_pipeline)
    cortex._run_one_perception_cycle = cycle
    return cortex, turns


async def _until(predicate: Callable[[], bool], budget_s: float = 5.0) -> None:
    from backend.core.adaptive_poll import until

    async def met() -> Optional[bool]:
        return True if predicate() else None
    assert await until(met, budget_s=budget_s, first_pause_s=0.005), "never happened"


def test_enabling_the_cortex_starts_no_stream_of_its_own(owner) -> None:
    async def go():
        cortex, turns = _enabled()
        await cortex.awaken()
        try:
            await _until(lambda: len(turns) >= 3)
            held = owner._leases.readers(), list(Pipe.made), owner._frame_pipeline
        finally:
            await cortex.shutdown()
        await _until(lambda: Pipe.made[0].stopped == 1)
        return held, turns, cortex
    (readers, made, owned), turns, cortex = asyncio.run(go())
    assert readers == {va.MAIN: 1}                                    # the loop is one reader, turn after turn
    assert len(made) == len(Pipe.made) == 1 and made[0] is owned      # the owner's stream, and no other
    assert made[0].started == 1 and all(read is owned for read in turns[:3])
    assert cortex._frame_pipeline is None and owner.is_active is False    # let go with the cortex; the owner stopped it


def test_a_look_beside_the_cortex_reads_the_same_stream(owner) -> None:
    async def go():
        cortex, turns = _enabled()
        await cortex.awaken()
        try:
            await _until(lambda: len(turns) >= 1)

            async def look():
                assert await owner.ensure_vision() is True
                return owner._leases.readers()
            during = await asyncio.ensure_future(look())
            await _until(lambda: owner._leases.readers() == {va.MAIN: 1})
            return during, len(Pipe.made), Pipe.made[0].stopped
        finally:
            await cortex.shutdown()
    during, made, stopped = asyncio.run(go())
    assert during == {va.MAIN: 2} and made == 1 and stopped == 0      # two readers, one stream, kept for the cortex


def test_stop_looking_stops_the_cortex_reading_and_look_again_resumes_it(owner, caplog) -> None:
    async def go():
        cortex, turns = _enabled()
        await cortex.awaken()
        try:
            await _until(lambda: len(turns) >= 1)
            await leases.revoke_all_sight_leases("stop_looking")
            stopped_at = len(turns)
            await _until(lambda: len(turns) >= stopped_at + 3)
            paused = turns[stopped_at:], len(Pipe.made), Pipe.made[0].stopped
            assert leases.resume_sight() is True
            await _until(lambda: len(Pipe.made) == 2 and cortex._frame_pipeline is Pipe.made[1])
            return paused
        finally:
            await cortex.shutdown()
    with caplog.at_level(logging.INFO, logger=vc.logger.name):
        read, made, stopped = asyncio.run(go())
    assert len(read) >= 3 and all(pipe is None for pipe in read)      # nothing read, and nothing started, while stopped
    assert made == 1 and stopped == 1
    said = [r for r in caplog.records if "is not read" in r.getMessage()]
    assert len(said) == 1 and said[0].levelno == logging.INFO and "SightPaused" in said[0].getMessage()


def test_a_stream_that_cannot_start_is_said_once_and_asked_for_again(owner, caplog) -> None:
    Pipe.start_fails = "the desktop agent is not running"

    async def go():
        cortex, turns = _enabled()
        await cortex.awaken()
        try:
            await _until(lambda: len(turns) >= 3)
            failed = list(turns)
            Pipe.start_fails = ""
            await _until(lambda: cortex._frame_pipeline is not None)
            return failed, cortex._frame_pipeline
        finally:
            await cortex.shutdown()
    with caplog.at_level(logging.INFO, logger=vc.logger.name):
        read, now = asyncio.run(go())
    assert all(pipe is None for pipe in read)
    assert now is Pipe.made[-1] and now.started == 1 and [p.started for p in Pipe.made[:-1]] == [0] * (len(Pipe.made) - 1)
    said = [r for r in caplog.records if "is not read" in r.getMessage()]
    assert len(said) == 1 and said[0].levelno == logging.WARNING
    assert "the desktop agent is not running" in said[0].getMessage()


def test_where_capture_is_not_native_the_cortex_holds_no_stream(owner) -> None:
    Pipe.native = False

    async def go():
        cortex, _turns = _enabled()
        await cortex.awaken()
        try:
            return cortex._reads_main_stream, cortex._perception_task
        finally:
            await cortex.shutdown()
    assert asyncio.run(go()) == (False, None) and Pipe.made == [] and owner.is_active is False


def test_a_stopped_streams_last_frame_is_not_the_screen() -> None:
    cortex = vc.VisionCortex()
    try:
        frame = types.SimpleNamespace(timestamp=time.time(), data=None)
        cortex._frame_pipeline = types.SimpleNamespace(latest_frame=frame, is_running=True)
        assert cortex._newest_frame() is frame
        cortex._frame_pipeline.is_running = False
        assert cortex._newest_frame() is None and cortex.latest_screen() is None
    finally:
        vc.VisionCortex.set_instance(None)


def test_the_cortex_builds_and_starts_no_pipeline() -> None:
    tree = ast_contract.parse_module(Path(vc.__file__))
    ast_contract.assert_no_call_to(tree, "FramePipeline")
    ast_contract.assert_no_call_to(tree, "start")
    holds = ast_contract.function_named(tree, "_hold_main_stream")
    assert [ast.unparse(call.func) for call in ast_contract.calls_to(holds, "stream")] == [
        "VisionActivator.get_instance().stream"]
