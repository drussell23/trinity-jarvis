"""The sight benchmark's level 1 (notice): the probe on the production gate, what "noticed" means,
and the ring's word on a change held against the pixels.

No screen is captured and no window is opened: the ring is written by ``RingWriter`` (the
stream's own commit) in this process, and the production pipeline is only made, never started.
"""
from __future__ import annotations

import asyncio
import importlib
import itertools
import os
import time
import types

import numpy as np
import pytest

from scripts.benchmarks.sight import __main__ as cli
from scripts.benchmarks.sight import level1, rows, settings
from scripts.benchmarks.sight.settings import Refused
from tests import native_products

_SEQ = itertools.count()
W, H = 32, 16
CASE = level1.Case("typing", "typing", True, "dark", {"seconds": 2})


def ext():
    native_products.product("fast-capture-stream")
    return importlib.import_module("backend.native_extensions.fast_capture_stream")


def px(value, at=None):
    frame = np.zeros((H, W, 4), dtype=np.uint8)
    if at is None:
        frame[:] = value
    else:
        x, y, w, h = at
        frame[y:y + h, x:x + w] = value
    return frame


# ------------------------------------------------------------------ the plan
def test_the_plan_notices_each_scene_with_idle_frames_skipped_and_not_then_checks_the_rings_word():
    cases = level1.plan(["typing", "video"], "light")
    kinds = [(c.kind, c.scene, c.skip_idle, c.scene_settings.get("frames_per_s")) for c in cases]
    skips = settings.flags("capture", "skip_idle_frames")
    paces = settings.scene("video")["frames_per_s"]
    assert kinds[:len(skips)] == [("notice", "typing", skip, None) for skip in skips]
    assert [k for k in kinds if k[0] == "accuracy"] == [("accuracy", "typing", False, None)] + [
        ("accuracy", "video", False, pace) for pace in paces]
    assert len(cases) == (1 + len(paces)) * (len(skips) + 1) and all(c.theme == "light" for c in cases)
    assert cases[0].named() == {"kind": "notice", "skip_idle": skips[0], "theme": "light"}


# ------------------------------------------------------------------ the probe on the production gate
class Reader:
    width, height = W, H

    def __init__(self):
        self.last_info = {}
        self.counter = 0

    def read_latest(self, rgb=False):
        self.counter += 1
        self.last_info = {"capture_ns": self.counter * 1000, "display_time_ns": self.counter * 1000 + 7}
        return px(self.counter), self.counter


class Pipeline:
    """The three calls of FramePipeline the probe times, with the shape they have there."""

    def __init__(self, changed, keep):
        self.changed, self.keep = iter(changed), iter(keep)

    def _ring_changed(self, reader):
        return next(self.changed)

    def _should_process(self, frame):
        return next(self.keep)

    def _take_frame(self, reader):
        from backend.vision.realtime.frame_pipeline import FrameData
        if not self._ring_changed(reader):
            return None, False
        data, counter = reader.read_latest(rgb=True)
        frame = FrameData(data=data, width=W, height=H, timestamp=time.time(), frame_number=counter, scale_factor=1.0)
        return frame, self._should_process(frame)


def test_the_probe_times_each_take_where_the_pipeline_makes_it_and_changes_no_answer():
    pipeline, reader = Pipeline(changed=[True, False, True], keep=[True, False]), Reader()
    probe = level1.GateProbe(pipeline)
    answers = [pipeline._take_frame(reader) for _ in range(3)]
    assert [(frame is not None, keep) for frame, keep in answers] == [(True, True), (False, False), (True, False)]
    assert [(t["copied"], t["kept"]) for t in probe.takes] == [(True, True), (False, False), (True, False)]
    first, unchanged, dropped = probe.takes
    assert {"ring_word_ms", "copy_ms", "gate_ms", "take_ms"} <= set(first) and first["bytes"] == W * H * 4
    assert (first["capture_ns"], dropped["capture_ns"]) == (1000, 2000)
    assert (first["display_time_ns"], dropped["display_time_ns"]) == (1007, 2007)
    assert level1.displayed(probe.takes) == {1000: 1007}                        # only what was handed over
    assert set(unchanged) == {"ring_word_ms", "take_ms", "copied", "kept"}      # nothing was copied or hashed
    assert all(first[key] >= 0 for key in ("ring_word_ms", "copy_ms", "gate_ms"))
    assert first["take_ms"] >= first["copy_ms"] + first["gate_ms"] - 0.001


def test_the_probe_fits_the_production_pipeline_and_refuses_one_it_no_longer_fits():
    from backend.vision.realtime.frame_pipeline import FramePipeline
    from backend.vision.shm_frame_reader import ShmFrameReader

    pipeline = FramePipeline(use_sck=False)
    level1.GateProbe(pipeline)                                   # every call it times is there
    assert callable(getattr(ShmFrameReader, "read_latest")) and "last_info" in ShmFrameReader.read_latest.__code__.co_names
    assert level1.GATE_THREAD in open(importlib.import_module(FramePipeline.__module__).__file__).read()

    class Renamed:
        def _take_frame(self, reader):
            return None, False
    with pytest.raises(Refused, match="has no _ring_changed, _should_process"):
        level1.GateProbe(Renamed())


def test_the_benchmarks_pipeline_is_the_production_one_granted_only_the_test_window(monkeypatch):
    from backend.vision.realtime import frame_pipeline
    from scripts.benchmarks.sight import testwindow
    made = []
    monkeypatch.setattr(frame_pipeline, "FramePipeline", lambda **how: made.append(how) or "pipeline")
    assert level1.pipeline_on(0, skip_idle_frames=True) == "pipeline"
    assert made == [{"use_sck": True, "motion_detect": True, "window_id": 0, "skip_idle_frames": True,
                     "granted_apps": testwindow.granted()}]


# ------------------------------------------------------------------ what "noticed" means
def test_a_step_is_noticed_by_the_first_frame_handed_over_that_was_captured_after_it(tmp_path):
    takes = [{"copied": True, "kept": True, "capture_ns": 9_000_000},
             {"copied": True, "kept": False, "capture_ns": 12_000_000},     # dropped by the gate: never handed
             {"copied": False, "kept": False},
             {"copied": True, "kept": True, "capture_ns": 31_000_000}]
    handed = level1.handed_frames(takes, [9_500_000, 36_000_000])
    assert handed == [(9_000_000, 9_500_000), (31_000_000, 36_000_000)]
    run = rows.Run.open(level=1, condition="quiet", commit="", into=tmp_path)
    drawn = [{"drawn": 0, "t_ns": 10_000_000, "label": "a"}, {"drawn": 1, "t_ns": 40_000_000, "label": "b"}]
    level1._noticed_rows(run, CASE, drawn, handed)
    found = rows.load(run.path)
    # (the frame handed at 9.5 ms was captured BEFORE step a was drawn: it does not show it)
    assert found[0]["metrics"] == {"notice_ms": 26.0, "ring_to_handed_ms": 5.0} and found[0]["outcome"] == "ok"
    assert found[1]["metrics"] == {} and found[1]["outcome"] == "not_noticed"
    # (no delivered frames were given: delivered_ns 0 says the window server delivered none after it)
    assert found[0]["stages"] == {"drawn_ns": 10_000_000, "capture_ns": 31_000_000, "handed_ns": 36_000_000,
                                  "delivered_ns": 0}


def test_a_noticed_row_says_how_long_after_the_glass_and_the_frames_signed_lead(tmp_path):
    takes = [{"copied": True, "kept": True, "capture_ns": 31_000_000, "display_time_ns": 39_000_000},
             {"copied": True, "kept": False, "capture_ns": 50_000_000, "display_time_ns": 51_000_000},
             {"copied": True, "kept": True, "capture_ns": 70_000_000, "display_time_ns": 0},
             {"copied": True, "kept": True, "capture_ns": 90_000_000, "display_time_ns": 99_000_000}]
    shown = level1.displayed(takes)
    assert shown == {31_000_000: 39_000_000, 90_000_000: 99_000_000}
    handed = level1.handed_frames(takes, [36_000_000, 71_000_000, 120_000_000])
    run = rows.Run.open(level=1, condition="quiet", commit="", into=tmp_path)
    drawn = [{"drawn": 0, "t_ns": 10_000_000, "label": "a"}, {"drawn": 1, "t_ns": 60_000_000, "label": "b"},
             {"drawn": 2, "t_ns": 80_000_000, "label": "c"}]
    level1._noticed_rows(run, CASE, drawn, handed, shown)
    early, unsaid, late = (row["metrics"] for row in rows.load(run.path))
    # handed 3 ms BEFORE its scanout: nobody waited, and the lead keeps its sign
    assert (early["compositor_lead_ns"], early["glass_to_notice_ns"]) == (-8_000_000, 0)
    assert "compositor_lead_ns" not in unsaid and "glass_to_notice_ns" not in unsaid and unsaid["notice_ms"] == 11.0
    assert (late["compositor_lead_ns"], late["glass_to_notice_ns"]) == (-9_000_000, 21_000_000)


def test_a_take_row_is_written_only_for_a_frame_that_was_copied_and_says_whether_it_was_kept(tmp_path):
    run = rows.Run.open(level=1, condition="quiet", commit="", into=tmp_path)
    level1._take_rows(run, CASE, [
        {"copied": True, "kept": False, "bytes": 2048, "ring_word_ms": 0.01, "copy_ms": 0.2, "gate_ms": 1.1, "take_ms": 1.4},
        {"copied": False, "kept": False, "ring_word_ms": 0.01, "take_ms": 0.02}])
    (row,) = rows.load(run.path)
    assert row["outcome"] == "dropped" and row["sizes"] == {"bytes": 2048}
    assert row["metrics"] == {"ring_word_ms": 0.01, "copy_ms": 0.2, "gate_ms": 1.1, "take_ms": 1.4}


def test_no_first_frame_is_refused_with_the_pipelines_own_reason(monkeypatch):
    monkeypatch.setattr(settings, "number", lambda *path: 0.05)

    class Stuck:
        failure = None
        _capture_task = None

    class Failed:
        failure = "the capture scope could not be decided"

    async def wait(pipeline):
        if isinstance(pipeline, Failed):
            pipeline._capture_task = asyncio.ensure_future(asyncio.sleep(0))
        await level1._first_frame(pipeline, asyncio.Event())
    with pytest.raises(Refused, match="none within capture.start_timeout_s"):
        asyncio.run(wait(Stuck()))
    with pytest.raises(Refused, match="the capture scope could not be decided"):
        asyncio.run(wait(Failed()))

    async def handed():
        first = asyncio.Event()
        first.set()
        await level1._first_frame(Stuck(), first)
    asyncio.run(handed())


def test_loop_lag_says_how_late_a_blocked_loop_ran():
    async def blocked():
        with level1.LoopLag(0.005) as lag:
            await asyncio.sleep(0.02)
            time.sleep(0.06)                                     # the loop is held: what the probe is for
            await asyncio.sleep(0.02)
        return lag.late_ms
    late = asyncio.run(blocked())
    assert len(late) >= 3 and max(late) >= 40 and min(late) < 20


# ------------------------------------------------------------------ the ring's word against the pixels
def test_the_differing_pixels_box_and_whether_named_regions_hold_it():
    before, after = px(0), px(9, at=(4, 2, 6, 3))
    assert level1.diff_box(before, before) is None
    assert level1.diff_box(before, after) == (4, 2, 6, 3)
    assert level1.covers([(4, 2, 6, 3)], (4, 2, 6, 3)) and level1.covers([(0, 0, 8, 8), (8, 0, 8, 8)], (4, 2, 6, 3))
    assert not level1.covers([(20, 2, 6, 3)], (4, 2, 6, 3)) and not level1.covers([], (4, 2, 6, 3))
    assert not level1.covers([(4, 2, 3, 3)], (4, 2, 6, 3))        # half of it is outside


def test_named_regions_are_put_in_the_rings_pixels():
    change = {"size": (W, H), "source_size": (2 * W, 2 * H), "dirty": [(8.0, 4.0, 12.0, 6.0)]}
    assert level1.ring_rects(change) == [(4.0, 2.0, 6.0, 3.0)]
    assert level1.ring_rects({**change, "source_size": (0, 0)}) == [(8.0, 4.0, 12.0, 6.0)]


def test_each_way_the_rings_word_and_the_pixels_can_agree_or_not():
    said = {"changed": True, "dirty_given": True, "dirty_overflow": False, "size": (W, H), "source_size": (W, H),
            "dirty": [(4.0, 2.0, 6.0, 3.0)]}
    quiet = {**said, "changed": False, "dirty": []}
    before, after = px(0), px(9, at=(4, 2, 6, 3))
    right = level1.judge(before, after, [said], False)
    assert level1.verdict(right) == "changed_and_said" and right["covered"] is True and right["localized"]
    assert (right["diff_area"], right["dirty_area"], right["frame_area"]) == (18, 18, W * H)
    assert level1.verdict(level1.judge(before, after, [quiet], False)) == "changed_not_said"
    assert level1.verdict(level1.judge(before, before, [said], False)) == "said_not_changed"
    assert level1.verdict(level1.judge(before, before, [quiet], False)) == "unchanged_and_not_said"
    assert level1.verdict(level1.judge(before, after, [said], True)) == "lapped"
    elsewhere = level1.judge(before, after, [{**said, "dirty": [(20.0, 2.0, 6.0, 3.0)]}], False)
    assert elsewhere["covered"] is False
    whole = level1.judge(before, after, [{**said, "dirty_overflow": True}], False)
    assert whole["covered"] is None and not whole["localized"]    # it named no exact regions to hold against


@pytest.mark.native("fast-capture-stream")
def test_the_comparer_holds_what_each_commit_said_against_the_frames_it_copied(tmp_path):
    name = f"/jsb1.{os.getpid()}.{next(_SEQ)}"
    writer = ext().RingWriter(name)
    assert writer.open(W, H, 4), writer.last_error
    reader = ext().RingReader(name)
    assert reader.open(), reader.last_error
    box = (4, 2, 6, 3)

    async def compare():
        comparer = level1.Comparer(reader)
        comparer.start()
        writes = [(px(0), [(0, 0, W, H)]), (px(9, at=box), [box]), (px(9, at=box), []), (px(0), [(20, 8, 4, 4)])]
        for n, (frame, dirty) in enumerate(writes, start=1):
            writer.beat(n * 1000)                                # as the stream does: every delivery beats
            writer.write(frame, n * 1000, status=0, dirty=dirty)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
        comparer.stop()
        return comparer.found
    try:
        found = asyncio.run(compare())
    finally:
        writer.close()
    assert [level1.verdict(one) for one in found] == ["changed_and_said", "unchanged_and_not_said", "changed_and_said"]
    assert [one["covered"] for one in found] == [True, None, False]   # the last named a region the change is not in
    run = rows.Run.open(level=1, condition="quiet", commit="", into=tmp_path)
    level1._accuracy_rows(run, CASE, found)
    written = rows.load(run.path)
    assert [row["metrics"].get("dirty_covers_diff") for row in written] == [1, None, 0]
    assert written[0]["metrics"]["diff_fraction"] == round(18 / (W * H), 5) == written[0]["metrics"]["dirty_fraction"]


def test_before_each_case_the_run_asks_whether_it_may_still_run(monkeypatch):
    from scripts.benchmarks.sight import observe

    order = []

    async def notice(run, case, **how):
        order.append(("notice", how["os_reader"]))

    async def accuracy(run, case, **how):
        order.append(("accuracy", how["os_reader"]))
    monkeypatch.setattr(level1, "notice_case", notice)
    monkeypatch.setattr(level1, "accuracy_case", accuracy)
    monkeypatch.setattr(level1.guards, "check_ready", lambda reader: order.append(("ready", reader)))
    monkeypatch.setattr(observe, "mark", lambda name: order.append(("mark",)))
    cases = [level1.Case("notice", "typing", True, "dark", {"seconds": 2}),
             level1.Case("accuracy", "typing", True, "dark", {"seconds": 2})]
    asyncio.run(level1.run_cases(None, cases, seed=1, target="window", os_reader="reader"))
    assert order == [("ready", "reader"), ("mark",), ("notice", "reader"),
                     ("ready", "reader"), ("mark",), ("accuracy", "reader")]


# ------------------------------------------------------------------ the command
def test_level1_is_a_command_with_the_same_guards_and_no_capture_rate_of_its_own():
    args = cli._arguments(["level1", "--condition", "quiet", "--scene", "typing"])
    assert (args.command, args.scene, args.allow_full_display) == ("level1", ["typing"], False)
    assert cli.LEVELS["level1"] == (1, level1) and not hasattr(args, "fps")
    cases = cli._cases(args, "dark")
    assert {case.kind for case in cases} == {"notice", "accuracy"}
    with pytest.raises(SystemExit):
        cli._arguments(["level1", "--scene", "typing"])           # what the machine is doing must be said


def test_what_a_runs_streams_learn_is_kept_beside_the_benchmark(monkeypatch, tmp_path):
    from backend.core import thread_names
    monkeypatch.setattr(rows, "folder", lambda: tmp_path)
    monkeypatch.setattr(thread_names, "install", lambda: True)
    monkeypatch.delenv("JARVIS_STREAM_LIVENESS_STATE_PATH", raising=False)
    cli._own_state()
    from backend.vision import stream_liveness
    assert stream_liveness._store_path() == tmp_path / "stream_cadence.json"


def test_the_probe_says_the_rate_the_stream_was_asked_and_what_its_ring_bore():
    from backend.vision import capture_rate
    from backend.vision.realtime.frame_pipeline import FramePipeline

    pipeline = FramePipeline(use_sck=False)
    probe = level1.GateProbe(pipeline)
    pipeline.ring_health.laps, pipeline.ring_health.wakes = 1, 7
    assert probe.capture() == {"asked_fps": None, "rate_mode": None, "rate_changes": None, "ring_wakes": 7,
                               "ring_laps": 1, "ring_reads": 0, "ring_retries": 0, "ring_retries_max": 0}
    pipeline.rate_keeper = types.SimpleNamespace(status=lambda: {"fps": 60, "mode": capture_rate.TARGET, "changes": 2})
    assert {k: probe.capture()[k] for k in ("asked_fps", "rate_mode", "rate_changes")} == {
        "asked_fps": 60, "rate_mode": "target", "rate_changes": 2}
