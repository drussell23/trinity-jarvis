"""The event loop's heartbeat, readable from another process (``backend/core/loop_heartbeat``),
and the benchmark guide that reads it instead of asking only whether the PID exists.

2026-12-27: the kernel hung 150 s in its shutdown, its loop gone; the guide went on.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from backend.core import loop_heartbeat as hb
from backend.core import loop_timeline, measured_run, policy_file
from scripts.benchmarks.body import guide

ROOT = Path(__file__).resolve().parents[2]


def test_a_mark_is_read_back_by_another_reader(tmp_path):
    path = hb.path_for(tmp_path, "kernel")
    beat = hb.Beat(path)
    assert hb.read(path) is None and hb.age_s(path) is None          # made, never marked: no loop has ticked
    beat.mark(100.0, 7)
    assert hb.read(path) == (100.0, 7) and hb.age_s(path, now=lambda: 112.5) == 12.5
    assert path.stat().st_mode & 0o777 == 0o600 and path.stat().st_size == 16
    beat.close()
    beat.mark(200.0, 8)                                               # closed under the loop: nothing raised
    assert hb.read(path) == (100.0, 7)


def test_no_file_or_a_short_one_is_no_heartbeat(tmp_path):
    assert hb.read(tmp_path / "absent") is None
    (tmp_path / "short").write_bytes(b"\x00" * 5)
    assert hb.read(tmp_path / "short") is None and hb.age_s(tmp_path / "short") is None


def test_another_process_reads_the_same_clock(tmp_path):
    """The monotonic clock is the machine's: a mark made here is seconds old there, not hours."""
    path = hb.path_for(tmp_path, "kernel")
    hb.Beat(path).mark(time.monotonic(), 1)
    code = ("import sys; sys.path.insert(0, sys.argv[2]); from pathlib import Path; "
            "from backend.core import loop_heartbeat as hb; print(hb.age_s(Path(sys.argv[1])))")
    age = float(subprocess.run([sys.executable, "-c", code, str(path), str(ROOT)], capture_output=True,
                               text=True, check=True, timeout=60).stdout)
    assert 0.0 <= age < 30.0


def test_marking_a_tick_makes_no_system_call_that_can_wait(tmp_path):
    beat = hb.Beat(hb.path_for(tmp_path, "kernel"))
    began = time.perf_counter()
    for tick in range(1, 20001):
        beat.mark(float(tick), tick)
    assert (time.perf_counter() - began) / 20000 < 20e-6              # microseconds: a store into memory


# -- the loop marks it -----------------------------------------------------------------------------------------

def test_the_measured_loop_marks_every_tick_and_stops_when_it_is_held(tmp_path, monkeypatch):
    monkeypatch.setenv(measured_run.ENV, str(tmp_path))
    cfg = loop_timeline.Settings(0.005, 0.05, 0.005, 16)
    path = hb.path_for(tmp_path, "kernel")
    seen = {}

    async def run():
        timeline = loop_timeline.LoopTimeline(cfg, lambda row: None, process="kernel")
        timeline.heartbeat = loop_timeline._heartbeat("kernel")
        timeline.start()
        await asyncio.sleep(0.1)
        seen["running"] = hb.read(path)
        time.sleep(0.3)                                               # the loop is held: no tick, no mark
        seen["held_age"] = hb.age_s(path)
        await asyncio.sleep(0.05)
        seen["after"] = hb.read(path)
        timeline.close()
    asyncio.run(run())
    assert seen["running"] is not None and seen["running"][1] >= 5
    assert seen["held_age"] >= 0.29
    assert seen["after"][1] > seen["running"][1]


def test_a_heartbeat_that_cannot_be_made_does_not_stop_the_measuring(tmp_path, monkeypatch):
    monkeypatch.setenv(measured_run.ENV, str(tmp_path))
    monkeypatch.setattr(hb, "Beat", lambda path: (_ for _ in ()).throw(OSError("read-only folder")))
    assert loop_timeline._heartbeat("kernel") is None
    monkeypatch.delenv(measured_run.ENV)
    assert loop_timeline._heartbeat("kernel") is None                # not a measured run


# -- the guide reads it ----------------------------------------------------------------------------------------

@pytest.fixture
def stale(monkeypatch):
    monkeypatch.setattr(guide, "section", lambda name: {"stale_s": 15} if name == "heartbeat" else {})
    return 15.0


def _alive(tmp_path, exists=True, now=1000.0):
    return guide.Alive(tmp_path, lambda: exists, clock=lambda: now)


def test_a_process_that_is_gone_is_not_alive(tmp_path, stale):
    alive = _alive(tmp_path, exists=False)
    assert alive() is False and alive.why == "its process is gone"


def test_before_the_loops_first_tick_the_process_alone_answers(tmp_path, stale):
    assert _alive(tmp_path)() is True                                 # no heartbeat file yet: still starting
    hb.Beat(hb.path_for(tmp_path, "kernel"))
    assert _alive(tmp_path)() is True                                 # made, never marked


def test_a_loop_that_ticked_within_the_bound_is_alive(tmp_path, stale):
    hb.Beat(hb.path_for(tmp_path, "kernel")).mark(1000.0 - stale, 9)
    assert _alive(tmp_path)() is True


def test_a_process_that_exists_with_a_silent_loop_is_not_alive_and_says_why(tmp_path, stale):
    hb.Beat(hb.path_for(tmp_path, "kernel")).mark(1000.0 - stale - 1, 9)
    alive = _alive(tmp_path)
    assert alive() is False
    assert "its process exists but its event loop has not run for 16 s" in alive.why and "15 s" in alive.why


def test_the_guide_ends_the_run_when_the_loop_goes_silent(tmp_path, stale, monkeypatch):
    from scripts.benchmarks.body import runs
    monkeypatch.setattr(guide, "compressed", lambda policy: [])
    monkeypatch.setattr(guide, "section", lambda name: {"stale_s": 15, "every_s": 60})
    monkeypatch.setattr(runs, "add", lambda *a, **k: None)
    now = {"t": 1000.0}
    beat = hb.Beat(hb.path_for(tmp_path, "kernel"))
    beat.mark(1000.0, 1)

    def rest(seconds):
        now["t"] += seconds
        if now["t"] < 1010.0:
            beat.mark(now["t"], 2)                                    # ticks for ten seconds, then hangs
    alive = guide.Alive(tmp_path, lambda: True, clock=lambda: now["t"])
    walked = guide.Guide(tmp_path, alive=alive, booted=lambda: False, say=lambda line: None,
                         clock=lambda: now["t"], rest=rest).walk([{"phase": "idle", "seconds": 120, "say": []}])
    assert walked is False and 1024.0 <= now["t"] <= 1027.0           # ten seconds of ticks + the bound
    assert "event loop has not run" in alive.why


def test_the_bound_is_declared_and_the_guide_refuses_to_guess_it(monkeypatch, tmp_path):
    assert measured_run.positive(policy_file.section(measured_run.SECTION)["heartbeat"], "stale_s")["stale_s"] > 0
    monkeypatch.setattr(guide, "section", lambda name: {})
    with pytest.raises(ValueError):
        guide.Alive(tmp_path, lambda: True)


def test_the_guide_command_asks_the_heartbeat_not_only_the_pid():
    source = (ROOT / "scripts/benchmarks/body/__main__.py").read_text()
    assert "guide.Alive(run, " in source and "alive.why" in source
