"""The sight benchmark's level 0 (capture): its plan, its cost readings, its rows, its ring listener.

No screen is captured and no window is opened: the ring is written by
``RingWriter`` (the stream's own commit), in this process.
"""
from __future__ import annotations

import asyncio
import importlib
import itertools
import os
from collections import namedtuple

import numpy as np
import pytest

from scripts.benchmarks.sight import level0, rows, settings
from scripts.benchmarks.sight.settings import Refused
from tests import native_products

Usage = namedtuple("Usage", "footprint cpu_ns wakeups")
_SEQ = itertools.count()
W, H = 32, 16
CASE = level0.Case("typing", 30, True, "dark", {"seconds": 2, "characters_per_s": 8})


# ------------------------------------------------------------------ the plan
def test_the_plan_is_every_scene_and_pace_at_every_rate_with_idle_frames_skipped_and_not():
    cases = level0.plan(["static", "video"], [15, 60], "dark")
    assert len(cases) == (1 + 2) * 2 * 2                 # video is one scene per pace (30 and 60)
    assert {(c.scene, c.scene_settings.get("frames_per_s")) for c in cases} == {
        ("static", None), ("video", 30), ("video", 60)}
    assert {(c.fps, c.skip_idle) for c in cases} == {(15, True), (15, False), (60, True), (60, False)}
    video = next(c for c in cases if c.scene == "video")
    assert video.named() == {"fps": video.fps, "skip_idle": video.skip_idle, "theme": "dark",
                             "scene_fps": video.scene_settings["frames_per_s"]}


def test_a_plan_with_an_unknown_scene_or_theme_is_refused():
    with pytest.raises(Refused, match="no scene 'film'"):
        level0.plan(["film"], [30], "dark")
    with pytest.raises(Refused, match="no theme 'sepia'"):
        level0.plan(["static"], [30], "sepia")


# ------------------------------------------------------------------ what a case cost
class Reader:
    """Process usage that moves on each time it is read."""

    def __init__(self, paths, readable):
        self.paths, self.readable, self.reads = paths, readable, 0

    def all_pids(self):
        return list(self.paths)

    def exe_path(self, pid):
        return self.paths[pid]

    def usage(self, pid):
        self.reads += 1
        if pid not in self.readable:
            return None
        return Usage(footprint=pid * 1024 * 1024, cpu_ns=self.reads * 1e9, wakeups=self.reads * 100)


def test_costs_are_rates_between_two_readings_and_say_what_could_not_be_read(monkeypatch):
    reader = Reader({7: "/usr/libexec/replayd", 8: "/System/Library/WindowServer", 9: "/bin/python"}, readable={7, 9})
    monkeypatch.setattr(settings, "names", lambda *path: ("WindowServer", "replayd", "absentd"))
    costs = level0.Costs.of(reader, {"harness": 9})
    clock = iter([100.0, 102.0])
    monkeypatch.setattr(level0.time, "monotonic", lambda: next(clock))
    costs._at = level0.time.monotonic()
    said = costs.metrics()
    assert said["cost.WindowServer"] == "unreadable" and said["cost.absentd"] == "not_running"
    assert said["footprint_mb.replayd"] == 7.0 and said["footprint_mb.harness"] == 9.0
    assert said["cpu_ms_per_s.harness"] > 0 and said["wakeups_per_s.replayd"] > 0
    assert "cpu_ms_per_s.WindowServer" not in said


# ------------------------------------------------------------------ the rows of a case
def test_a_frames_row_keeps_the_sign_of_display_to_ring(tmp_path):
    run = rows.Run.open(level=0, condition="quiet", commit="", into=tmp_path)
    frames = [{"counter": 1, "capture_ns": 5_000_000, "display_time_ns": 9_000_000, "changed": True},
              {"counter": 2, "capture_ns": 30_000_000, "display_time_ns": 20_000_000, "changed": False},
              {"counter": 3, "capture_ns": 40_000_000, "display_time_ns": 0, "changed": True}]
    assert level0._frame_rows(run, CASE, frames, (-20_000_000, 100_000_000)) == 0
    found = rows.load(run.path)
    assert [row["metrics"] for row in found] == [
        {"display_to_ring_ms": -4.0, "compositor_lead_ns": -4_000_000},
        {"display_to_ring_ms": 10.0, "compositor_lead_ns": 10_000_000}, {}]
    assert [(row["counter"], row["changed"]) for row in found] == [(1, True), (2, False), (3, True)]
    assert found[0]["stages"] == {"display_ns": 9_000_000, "capture_ns": 5_000_000}
    assert all(row["scenario"] == "typing" and row["case"] == CASE.named() for row in found)


def test_a_drawn_step_is_timed_to_the_first_changed_frame_after_it(tmp_path):
    run = rows.Run.open(level=0, condition="quiet", commit="", into=tmp_path)
    frames = [{"counter": 1, "capture_ns": 12_000_000, "changed": False},
              {"counter": 2, "capture_ns": 15_000_000, "changed": True},
              {"counter": 3, "capture_ns": 40_000_000, "changed": True}]
    drawn = [{"drawn": 0, "t_ns": 10_000_000, "label": "a"}, {"drawn": 1, "t_ns": 16_000_000, "label": "b"},
             {"drawn": 2, "t_ns": 50_000_000, "label": "c"}]
    level0._drawn_rows(run, CASE, drawn, frames)
    found = rows.load(run.path)
    assert [row["metrics"] for row in found] == [{"draw_to_ring_ms": 5.0}, {"draw_to_ring_ms": 24.0}, {}]
    assert [row["outcome"] for row in found] == ["ok", "ok", "not_captured"]
    assert [(row["step"], row["label"]) for row in found] == [(0, "a"), (1, "b"), (2, "c")]


@pytest.mark.parametrize("skip_idle, frames, outcome", [
    (False, 60, "ok"), (False, 0, "nothing_delivered"),       # every frame was asked for and none came
    (True, 0, "ok"), (True, 3, "ok"),                         # idle frames skipped: a still picture delivers none
])
def test_a_capture_that_asked_for_every_frame_and_got_none_says_so(skip_idle, frames, outcome, tmp_path):
    import types

    run = rows.Run.open(level=0, condition="quiet", commit="", into=tmp_path)
    case = level0.Case("typing", 30, skip_idle, "dark", {"seconds": 2})
    window = types.SimpleNamespace(done={"shown": 11, "skipped": 0}, ready={"pixels": [1920, 1200], "scale": 2.0})
    reader = types.SimpleNamespace(frame_size=4096, width=32, height=32)
    delta = {"frames": frames, "changed": frames, "beats": 60, "quarantined": 0}
    level0._capture_row(run, case, 2.0, window, reader, delta, {})
    [row] = rows.load(run.path)
    took = row["metrics"]
    assert (row["outcome"], took["delivered_fps"], took["beats_per_s"]) == (outcome, frames / 2, 30.0)


def test_before_each_case_the_run_asks_whether_it_may_still_run_and_stops_when_it_may_not(monkeypatch):
    from scripts.benchmarks.sight import observe

    order, refuse_from = [], [99]

    async def run_case(run, case, **how):
        order.append(("case", case.fps))

    def ready(reader):
        order.append(("ready", reader))
        if len([step for step in order if step[0] == "ready"]) >= refuse_from[0]:
            raise Refused("the screen is locked")
    monkeypatch.setattr(level0, "run_case", run_case)
    monkeypatch.setattr(level0.guards, "check_ready", ready)
    monkeypatch.setattr(observe, "mark", lambda name: order.append(("mark",)))
    cases = [CASE, level0.Case("typing", 60, True, "dark", {"seconds": 2})]
    asyncio.run(level0.run_cases(None, cases, seed=1, target="window", os_reader="reader"))
    assert order == [("ready", "reader"), ("mark",), ("case", 30), ("ready", "reader"), ("mark",), ("case", 60)]
    del order[:]
    refuse_from[0] = 2                                           # the screen locks after the first case
    with pytest.raises(Refused, match="locked"):
        asyncio.run(level0.run_cases(None, cases, seed=1, target="window", os_reader="reader"))
    assert order == [("ready", "reader"), ("mark",), ("case", 30), ("ready", "reader")]


# ------------------------------------------------------------------ hearing the ring
def ext():
    native_products.product("fast-capture-stream")
    return importlib.import_module("backend.native_extensions.fast_capture_stream")


@pytest.mark.native("fast-capture-stream")
def test_the_listener_hears_every_commit_through_the_rings_wake_and_copies_no_pixel():
    name = f"/jsbt.{os.getpid()}.{next(_SEQ)}"
    writer = ext().RingWriter(name)
    assert writer.open(W, H, 4), writer.last_error
    reader = ext().RingReader(name)
    assert reader.open(), reader.last_error

    async def hear():
        listener = level0.RingListener(reader)
        listener.start()
        for n in range(1, 4):
            writer.write(np.full((H, W, 4), n, dtype=np.uint8), n * 1000, status=0, dirty=[(0, 0, 4, 4)],
                         display_time_ns=n * 900)
            await asyncio.sleep(0)                       # the loop takes the wake
            await asyncio.sleep(0)
        listener.stop()
        return listener
    try:
        heard = asyncio.run(hear())
    finally:
        writer.close()
    assert [(f["counter"], f["capture_ns"], f["display_time_ns"]) for f in heard.frames] == [
        (1, 1000, 900), (2, 2000, 1800), (3, 3000, 2700)]
    assert heard.lapped == 0 and all("pixels" not in frame for frame in heard.frames)


# ------------------------------------------------------------------ the extension: never a stale build
def test_the_extension_is_the_one_capture_extension_makes_current(monkeypatch):
    from backend.vision import capture_extension
    made = object()
    asked = []

    async def ensure_loaded():
        asked.append("ensure_loaded")
        return made
    monkeypatch.setattr(capture_extension, "ensure_loaded", ensure_loaded)
    assert asyncio.run(level0.extension()) is made
    assert asked == ["ensure_loaded"]


@pytest.mark.parametrize("terminal", [False, True])
def test_an_extension_capture_extension_will_not_give_is_refused_with_its_reason(monkeypatch, terminal):
    from backend.vision import capture_extension

    async def ensure_loaded():
        raise capture_extension.Unavailable("the build is older than its sources (why)", terminal=terminal)
    monkeypatch.setattr(capture_extension, "ensure_loaded", ensure_loaded)
    with pytest.raises(Refused, match=r"older than its sources \(why\)"):
        asyncio.run(level0.extension())


def test_no_part_of_the_harness_imports_the_extension_around_capture_extension():
    """A direct import measures whatever build is on disk (the Phase 1 baseline met a stale one) and
    hides a later rebuild from capture_extension's own check."""
    import ast
    import pathlib

    folder = pathlib.Path(level0.__file__).parent
    module = "backend.native_extensions.fast_capture_stream"
    found = []
    for path in sorted(folder.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            named = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                     [f"{node.module}.{a.name}" for a in node.names] if isinstance(node, ast.ImportFrom) else
                     [node.value] if isinstance(node, ast.Constant) and isinstance(node.value, str) else [])
            found += [f"{path.name}:{node.lineno}" for name in named if name == module]
    assert found == []
    assert list(folder.glob("*.py")), "the harness folder was not found"
