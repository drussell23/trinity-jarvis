"""Boot-stage markers in the capture (K7b).

Capture 2 (2026-12-06) had no boot stages in it: "which stage grew the kernel
984 MB" was answered by joining the capture to the kernel log by wall time.
Now the kernel's stage changes (``_current_startup_phase``) go down the
observer's control pipe as ``MARK <stage> <mono_ns>`` lines, and the observer
writes each as a ``marker`` row, on the same monotonic clock as every sample.
"""
from __future__ import annotations

import os

import pytest

from backend.core.sovereign_observer import launch, protocol
from backend.core.sovereign_observer.protocol import STOP

from .test_observer_lifecycle import _observer


# -- the protocol ------------------------------------------------------------------------------------

@pytest.mark.parametrize("stage, line", [
    ("intelligence", b"MARK intelligence 42\n"),
    ("post_intelligence", b"MARK post_intelligence 42\n"),
    ("phase-7.a:b", b"MARK phase-7.a:b 42\n"),
    ("two words", None), ("new\nline", None), ("", None), ("x" * 65, None), (None, None),
])
def test_a_stage_the_protocol_can_carry_and_one_it_cannot(stage, line):
    assert protocol.mark_line(stage, 42) == line


def test_lines_are_split_and_an_unfinished_one_waits():
    assert protocol.split_lines(b"MARK a 1\nSTOP\nMAR") == ([b"MARK a 1", b"STOP"], b"MAR")
    assert protocol.split_lines(b"") == ([], b"")


def test_an_overlong_line_is_dropped_not_kept():
    long = b"x" * (protocol.MAX_LINE + 1)
    assert protocol.split_lines(long + b"\nMARK a 1\n") == ([b"MARK a 1"], b"")
    assert protocol.split_lines(long) == ([], b"")                         # no newline yet: not hoarded


@pytest.mark.parametrize("line, found", [
    (b"MARK a 1", ("a", 1)), (b"MARK a x", None), (b"MARK a", None), (b"MARK a 1 2", None),
    (b"MARK two\nwords 1", None), (b"STOP", None), (b"MARKa 1 1", None), (b"MARK \xff 1", None),
])
def test_only_a_well_formed_mark_is_read(line, found):
    assert protocol.parse_mark(line) == found


# -- the observer --------------------------------------------------------------------------------------

def test_each_mark_becomes_a_marker_row_and_stop_still_stops(tmp_path):
    control_r, control_w = os.pipe()
    os.write(control_w, b"MARK preflight 10\nMARK intelligence 20\n" + STOP)
    obs, _, rows, _ = _observer(tmp_path, [{"readable"}, {"exit"}], control=control_r)
    assert obs.run() == "stopped"
    markers = [r for r in rows.rows if r["kind"] == "marker"]
    assert [(m["stage"], m["at_mono_ns"]) for m in markers] == [("preflight", 10), ("intelligence", 20)]
    assert all(m["mono_ns"] == 7 and "schema" in m for m in markers)        # stamped like every row
    os.close(control_w)
    os.close(control_r)


def test_marks_alone_do_not_stop_and_a_split_mark_is_read_whole(tmp_path):
    control_r, control_w = os.pipe()
    os.write(control_w, b"MARK back")
    obs, _, rows, _ = _observer(tmp_path, [{"readable"}, {"readable"}, {"exit"}], control=control_r)
    real = obs._told_to_stop
    calls = []

    def second(*a):
        calls.append(1)
        if len(calls) == 2:
            os.write(control_w, b"end 5\n")
        return real(*a)
    obs._told_to_stop = second
    assert obs.run() == "crashed"                                           # no STOP: the exit decides
    assert [(r["stage"], r["at_mono_ns"]) for r in rows.rows if r["kind"] == "marker"] == [("backend", 5)]
    os.close(control_w)
    os.close(control_r)


def test_garbage_on_the_pipe_is_neither_a_mark_nor_a_stop(tmp_path):
    control_r, control_w = os.pipe()
    os.write(control_w, b"MARK a b\nhello\nSTOPX\n")
    obs, _, rows, _ = _observer(tmp_path, [{"readable"}, {"exit"}], control=control_r)
    assert obs.run() == "crashed" and not [r for r in rows.rows if r["kind"] == "marker"]
    os.close(control_w)
    os.close(control_r)


# -- the kernel's side ---------------------------------------------------------------------------------

@pytest.fixture
def pipe(monkeypatch):
    r, w = os.pipe()
    launch._never_wait(w)
    monkeypatch.setitem(launch._running, "control", w)
    yield r, w
    launch._running.pop("control", None)
    os.close(r)
    os.close(w)


def test_mark_writes_one_line_on_the_monotonic_clock(pipe, monkeypatch):
    monkeypatch.setattr(launch.time, "monotonic_ns", lambda: 99)
    assert launch.mark("resources") is True
    assert os.read(pipe[0], 100) == b"MARK resources 99\n"


def test_no_observer_or_a_bad_name_is_a_mark_not_made(pipe, monkeypatch):
    assert launch.mark("two words") is False
    monkeypatch.delitem(launch._running, "control")
    assert launch.mark("resources") is False


def test_a_full_pipe_never_waits(pipe):
    while True:
        try:
            os.write(pipe[1], b"x" * 4096)
        except OSError:                          # POSIX: would block; Windows: no space left
            break
    assert launch.mark("resources") is False                               # dropped, not blocked


def test_an_observer_that_is_gone_is_a_mark_not_made(monkeypatch):
    r, w = os.pipe()
    os.close(r)                                                             # nobody reads it any more
    monkeypatch.setitem(launch._running, "control", w)
    try:
        assert launch.mark("resources") is False
    finally:
        launch._running.pop("control", None)
        os.close(w)


def test_the_kernel_marks_each_new_stage_once(monkeypatch):
    import unified_supervisor
    seen = []
    monkeypatch.setattr(launch, "mark", lambda stage: seen.append(stage) or True)
    kernel = unified_supervisor.JarvisSystemKernel.__new__(unified_supervisor.JarvisSystemKernel)
    assert kernel._current_startup_phase == "" and getattr(kernel, "_current_startup_phase", "x") == ""
    kernel._current_startup_phase = "preflight"
    kernel._current_startup_phase = "preflight"
    kernel._current_startup_phase = "intelligence"
    assert kernel._current_startup_phase == "intelligence" and seen == ["preflight", "intelligence"]


# -- the report ----------------------------------------------------------------------------------------

def _sample(mono_s: float, kernel_mb: float) -> dict:
    return {"kind": "sample", "mono_ns": int(mono_s * 1e9), "since_s": mono_s, "why": "boot",
            "procs": [{"role": "kernel", "footprint_mb": kernel_mb}, {"role": "audiod", "footprint_mb": 9.0}]}


def test_the_report_says_what_each_stage_grew_the_kernel():
    from backend.core.sovereign_observer import report
    rows = [_sample(0, 300.0), _sample(1, 310.0), _sample(5, 1300.0), _sample(9, 1500.0),
            {"kind": "marker", "stage": "backend", "at_mono_ns": int(0.5e9)},
            {"kind": "marker", "stage": "intelligence", "at_mono_ns": int(4e9)}]
    text = report.stages(rows)
    assert "Boot stages" in text
    lines = {line.split()[0]: line.split()[1:] for line in text.splitlines() if line.startswith("  ")}
    assert lines["backend"] == ["0.5", "310.0", "990.0"]                    # 310 at 1 s -> 1300 at 5 s
    assert lines["intelligence"] == ["4.0", "1300.0", "200.0"]              # the last: until the end


def test_a_capture_without_marks_says_so():
    from backend.core.sovereign_observer import report
    assert "nothing recorded" in report.stages([_sample(0, 1.0)])
    assert "nothing recorded" in report.stages([{"kind": "marker", "stage": "x", "at_mono_ns": 1}])


def test_a_mark_after_the_last_sample_has_no_reading():
    from backend.core.sovereign_observer import report
    text = report.stages([_sample(0, 300.0), {"kind": "marker", "stage": "late", "at_mono_ns": int(9e9)}])
    assert [line.split()[1:] for line in text.splitlines() if line.startswith("  late")] == [["9.0", "-", "-"]]


def test_samples_from_before_markers_are_skipped_not_fatal():
    from backend.core.sovereign_observer import report
    old = {k: v for k, v in _sample(0, 1.0).items() if k != "mono_ns"}
    text = report.stages([old, _sample(1, 2.0), _sample(2, 5.0), {"kind": "marker", "stage": "s", "at_mono_ns": int(1e9)}])
    assert [line.split()[1:] for line in text.splitlines() if line.startswith("  s ")] == [["0.0", "2.0", "3.0"]]


def test_marks_from_the_kernel_reach_a_real_observers_capture(tmp_path, no_launch_state):
    import glob
    import json
    import sys
    import time
    from .conftest import quick
    from backend.core.sovereign_observer import platform_backend
    if platform_backend.load()[0] is None:
        pytest.skip("needs an observer backend for this OS")
    launch.start(quick(tmp_path), adopt=lambda pid: "test: not in the ledger")
    if hasattr(os, "get_blocking"):                                         # Windows: from Python 3.12
        assert os.get_blocking(launch._running["control"]) is False         # a mark never waits
    before = time.monotonic_ns()
    assert launch.mark("preflight") and launch.mark("intelligence")
    launch.stop()
    rows = [json.loads(line) for path in sorted(glob.glob(str(tmp_path / "sovereign-*.jsonl"))) for line in open(path)]
    marks = [r for r in rows if r["kind"] == "marker"]
    assert [m["stage"] for m in marks] == ["preflight", "intelligence"]
    assert before <= marks[0]["at_mono_ns"] <= marks[1]["at_mono_ns"] <= marks[1]["mono_ns"]
    assert rows[-1]["ended"] == "stopped"


def test_marks_out_of_order_are_read_in_time_order():
    from backend.core.sovereign_observer import report
    rows = [_sample(0, 100.0), _sample(2, 200.0), _sample(4, 400.0),
            {"kind": "marker", "stage": "second", "at_mono_ns": int(2e9)},
            {"kind": "marker", "stage": "first", "at_mono_ns": 0}]
    body = [line.split() for line in report.stages(rows).splitlines()
            if line.startswith("  ") and "stage" not in line and not line.strip().startswith("-")]
    assert [b[0] for b in body] == ["first", "second"] and body[0][3] == "100.0"
