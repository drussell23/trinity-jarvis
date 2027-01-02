"""Freezes and long garbage collections in the memory recording, each with its whole length.

2026-12-09 checklist, merge bar "no long loop freeze": the recording said how much memory JARVIS held while a freeze
happened, not that it happened. The stall ledger keeps how long the loop had been gone when it was CAUGHT (a lower
bound); its whole length was only a log line, and O+V's was nowhere.
"""
from __future__ import annotations

import importlib
import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import gc_timing, policy_file, stall_lengths
from backend.core.sovereign_observer import launch, report, settings as settings_mod
from backend.core.sovereign_observer.pauses import Tail
from backend.core.sovereign_observer.readings import Readings
from backend.hud import stall_sampler as ss

from .conftest import FakeBackend, policy_settings, private

ROLES = {"kernel": r"unified_supervisor\.py", "ov_engine": r"ouroboros_battle_test\.py"}


def raw_policy(**changes: Any) -> Dict[str, Any]:
    return {**policy_file.section("memory_sovereign")["observer"], **changes}


def line(**row: Any) -> str:
    return json.dumps(row) + "\n"


def add(path: Path, text: str) -> None:
    with open(path, "a", encoding="utf-8") as out:
        out.write(text)


# ------------------------------------------------------------------ the whole length, from the watcher
@pytest.fixture
def watched(monkeypatch):
    """The sampler with a clock and a tick of the test's own; what was kept."""
    world: Dict[str, Any] = {"now": 100.0, "waking": False, "kept": []}
    monkeypatch.setattr(ss, "trigger_s", lambda: 0.5)
    monkeypatch.setattr(stall_lengths, "keep", lambda s: world["kept"].append(round(s, 3)))
    monkeypatch.setattr(ss.StallSampler, "_host_is_waking", staticmethod(lambda: world["waking"]))
    world["sampler"] = ss.StallSampler(heartbeat=lambda: 1.0)
    return world


def looks(world: Dict[str, Any], *seen: Any) -> List[float]:
    for beat, now in seen:
        world["sampler"]._follow_stall(beat, now)
    return world["kept"]


def test_a_stall_is_kept_once_when_it_is_over_with_its_whole_length(watched):
    assert looks(watched, (10.0, 10.2), (10.0, 10.6), (10.0, 12.0)) == []      # still frozen: nothing to say yet
    assert looks(watched, (13.1, 13.15), (13.3, 13.35)) == [3.1]


def test_a_late_tick_under_the_bound_is_no_stall(watched):
    assert looks(watched, (10.0, 10.49), (10.55, 10.6), (10.8, 10.9)) == []


def test_exactly_the_bound_is_a_stall(watched):
    assert looks(watched, (10.0, 10.5), (10.6, 10.65)) == [0.6]


def test_two_stalls_in_a_row_are_two(watched):
    assert looks(watched, (10.0, 11.0), (11.5, 12.5), (13.0, 13.1)) == [1.5, 1.5]


def test_what_it_answers_is_how_long_ago_the_loop_ticked(watched):
    assert watched["sampler"]._follow_stall(10.0, 12.5) == 2.5


@pytest.mark.parametrize("when", ["as it begins", "as it ends"])
def test_a_mac_waking_up_is_not_jarviss_stall(watched, when):
    watched["waking"] = when == "as it begins"
    looks(watched, (10.0, 11.0))
    watched["waking"] = when == "as it ends"
    looks(watched, (10.0, 11.5))                                               # how it began is not asked again
    assert looks(watched, (12.0, 12.1)) == []
    watched["waking"] = False
    assert looks(watched, (12.0, 13.0), (13.5, 13.6)) == [1.5]                 # the next one counts again


@pytest.mark.parametrize("ledger", [True, False], ids=["the kernel's", "O+V's"])
def test_the_running_sampler_writes_a_real_stall_even_past_its_dump_budget(monkeypatch, tmp_path, ledger):
    """O+V's sampler keeps nothing in the kernel's ledger, and a spent dump budget ends no measuring."""
    monkeypatch.setattr(ss, "trigger_s", lambda: 0.3)
    monkeypatch.setattr(ss, "max_dumps", lambda: 0)
    monkeypatch.setattr(ss, "escalation", lambda: None)
    monkeypatch.setattr(ss.StallSampler, "_host_is_waking", staticmethod(lambda: False))
    beat = [time.monotonic()]
    sampler = ss.StallSampler(heartbeat=lambda: beat[0], keep_in_ledger=ledger)
    assert sampler.start()
    try:
        time.sleep(0.8)                                                        # the loop ticks no more
        beat[0] = time.monotonic()
        deadline = time.monotonic() + 5
        while not stall_lengths.path().exists() and time.monotonic() < deadline:
            beat[0] = time.monotonic()
            time.sleep(0.02)
    finally:
        sampler.stop()
    [row] = [json.loads(text) for text in stall_lengths.path().read_text().splitlines()]
    assert row["kind"] == "stall" and row["pid"] == os.getpid() and 700 < row["ms"] < 3000
    assert abs(row["t"] - time.time()) < 10 and private(stall_lengths.path())


def test_the_file_is_beside_the_collections_and_bounded_by_the_policy(monkeypatch):
    assert stall_lengths.path() == gc_timing.default_path().with_name("loop-stalls.jsonl")
    asked: List[Any] = []
    monkeypatch.setattr(gc_timing, "append", lambda path, rows, most: asked.append((path, rows[0]["ms"], most)))
    stall_lengths.keep(1.0)
    assert asked == [(stall_lengths.path(), 1000.0, policy_file.section("stall_lengths")["max_bytes"])]


@pytest.mark.parametrize("section", [{}, {"max_bytes": 0}, {"max_bytes": True}, {"max_bytes": "9"}, None])
def test_with_no_bound_nothing_is_written_and_it_is_said_once(monkeypatch, caplog, section):
    importlib.reload(stall_lengths)
    monkeypatch.setattr(policy_file, "section", lambda name: section)
    stall_lengths.keep(1.0)
    stall_lengths.keep(1.0)
    assert not stall_lengths.path().exists()
    assert len([r for r in caplog.records if r.name == stall_lengths.__name__]) == 1


# ------------------------------------------------------------------ following a file another process writes
def test_only_what_is_written_after_the_recording_began_is_read_and_only_once(tmp_path):
    path = tmp_path / "p.jsonl"
    add(path, line(n=1))
    tail = Tail(str(path))
    assert tail.read() == []
    add(path, line(n=2) + line(n=3))
    assert [r["n"] for r in tail.read()] == [2, 3] and tail.read() == []


def test_a_file_that_appears_later_is_read_from_its_start(tmp_path):
    tail = Tail(str(tmp_path / "p.jsonl"))
    assert tail.read() == []
    add(tmp_path / "p.jsonl", line(n=1))
    assert [r["n"] for r in tail.read()] == [1]


def test_a_line_still_being_written_waits_for_its_end(tmp_path):
    path = tmp_path / "p.jsonl"
    tail = Tail(str(path))
    add(path, '{"n": 1}\n{"n":')
    assert [r["n"] for r in tail.read()] == [1]
    add(path, " 2}\n")
    assert [r["n"] for r in tail.read()] == [2]


def test_what_was_written_just_before_the_file_was_moved_aside_is_not_lost(tmp_path):
    path = tmp_path / "p.jsonl"
    add(path, line(n=0))
    tail = Tail(str(path))
    gc_timing.append(path, [{"n": 1}], 10 ** 6)
    gc_timing.append(path, [{"n": 2}], 1)                                      # past its bound: p.jsonl.1, and a new one
    assert [r["n"] for r in tail.read()] == [1, 2]
    add(path, line(n=3))
    assert [r["n"] for r in tail.read()] == [3]


def test_a_file_replaced_by_another_or_cut_short_is_read_from_its_start(tmp_path):
    path = tmp_path / "p.jsonl"
    add(path, line(n=0) * 5)
    tail = Tail(str(path))
    os.truncate(path, 0)
    add(path, line(n=1))
    assert [r["n"] for r in tail.read()] == [1]
    other = tmp_path / "other"
    add(other, line(n=7) * 9)
    os.replace(other, path)
    assert [r["n"] for r in tail.read()] == [7] * 9


def test_lines_that_are_no_rows_are_passed_over(tmp_path):
    path = tmp_path / "p.jsonl"
    tail = Tail(str(path))
    with open(path, "wb") as out:
        out.write(b'\xff\xfe\n[1]\n"x"\n\n{"n": 1}\n')
    assert [r["n"] for r in tail.read()] == [1]


# ------------------------------------------------------------------ the reading
@pytest.fixture
def body(tmp_path):
    backend = FakeBackend()
    backend.add(10, 1, ["python", "unified_supervisor.py"])
    backend.add(11, 10, ["python", "ouroboros_battle_test.py"])
    backend.add(99, 1, ["python", "something_else.py"])
    files = {"stall": str(tmp_path / "stalls.jsonl"), "collection": str(tmp_path / "gc.jsonl")}
    s = policy_settings(tmp_path, roles=ROLES, readings=("procs", "pauses"), pause_files=files)
    return backend, Path(files["stall"]), Path(files["collection"]), Readings(s, backend)


def test_the_stalls_and_collections_of_jarviss_own_programs_are_recorded(body):
    _, stalls, collections, readings = body
    assert readings.sample(1.0)[0]["pauses"] == []                             # looked, and there was none
    add(stalls, line(kind="stall", t=5.0, pid=10, ms=1200.0) + line(kind="stall", t=5.5, pid=99, ms=9.0))
    add(collections, line(kind="pause", t=6.0, pid=11, generation=2, ms=746.2, collected=3)
        + line(kind="totals", t=6.1, pid=11, count=[1, 2, 3]))
    row, faults, _ = readings.sample(2.0)
    assert faults == [] and row["pauses"] == [
        {"pid": 10, "role": "kernel", "what": "stall", "t": 5.0, "ms": 1200.0},
        {"pid": 11, "role": "ov_engine", "what": "collection", "t": 6.0, "ms": 746.2}]


def test_the_last_freeze_of_a_program_that_has_ended_is_still_recorded(body):
    backend, stalls, _, readings = body
    readings.sample(1.0)
    add(stalls, line(kind="stall", t=5.0, pid=11, ms=800.0))
    del backend.procs[11]
    readings.sample(2.0)
    add(stalls, line(kind="stall", t=6.0, pid=11, ms=900.0))
    assert [p["role"] for p in readings.sample(3.0)[0]["pauses"]] == ["ov_engine"]


@pytest.mark.parametrize("bad", [{"ms": "9"}, {"ms": True}, {"ms": -1}, {"ms": None}, {"ms": float("inf")}, {"t": "now"}, {"t": None}, {"pid": None},
                                 {"kind": "pause"}, {"kind": None}])
def test_a_row_that_says_something_else_is_left_out(body, bad):
    _, stalls, _, readings = body
    readings.sample(1.0)
    add(stalls, line(**{"kind": "stall", "t": 5.0, "pid": 10, "ms": 1.0, **bad}))
    assert readings.sample(2.0)[0]["pauses"] == []


@pytest.mark.parametrize("ms", [0, 0.5])
def test_a_pause_is_recorded_however_short_its_writer_called_it(body, ms):
    _, stalls, _, readings = body
    add(stalls, line(kind="stall", t=5.0, pid=10, ms=ms))
    assert [p["ms"] for p in readings.sample(1.0)[0]["pauses"]] == [ms]


def test_a_recorder_given_no_files_says_so_and_never_that_there_was_no_freeze(tmp_path):
    readings = Readings(policy_settings(tmp_path, roles=ROLES, readings=("procs", "pauses"), pause_files={}), FakeBackend())
    row, [fault], _ = readings.sample(1.0)
    assert "pauses" not in row and fault["reading"] == "pauses" and "not told where" in fault["error"]


def test_every_profile_records_them_and_the_files_survive_the_handover():
    raw = raw_policy()
    assert all("pauses" in profile["readings"] for profile in raw["profiles"].values())
    s = settings_mod.parse(raw, pause_files={"stall": "/a", "collection": "/b"})
    assert settings_mod.parse(json.loads(json.dumps(settings_mod.handover(s)))) == s
    assert s.pause_files == {"stall": "/a", "collection": "/b"}


def test_the_kernel_names_the_files_the_writers_write():
    assert launch.configured().pause_files == {"stall": str(stall_lengths.path()),
                                               "collection": str(gc_timing.default_path())}


# ------------------------------------------------------------------ the report
def sample(mono_s: float, **row: Any) -> Dict[str, Any]:
    return {"kind": "sample", "t": mono_s, "mono_ns": int(mono_s * 1e9), **row}


def pause(what: str, t: float, ms: float, role: str = "kernel") -> Dict[str, Any]:
    return {"pid": 1, "role": role, "what": what, "t": t, "ms": ms}


def test_the_report_gives_the_longest_and_the_longest_after_start_up():
    rows = [{"kind": "marker", "stage": "voice", "t": 0.5, "mono_ns": 1, "at_mono_ns": 1},
            sample(1, pauses=[pause("stall", 1, 4000.0), pause("stall", 2, 600.0)]),
            {"kind": "marker", "stage": "complete", "t": 10.0, "mono_ns": 1, "at_mono_ns": 1},
            sample(12, pauses=[pause("stall", 10.5, 900.0), pause("stall", 12, 700.0),      # the first began before the mark
                               pause("collection", 12, 80.0, "ov_engine")])]
    said = report.pauses(rows)
    [kernel] = [text.split() for text in said.splitlines() if "kernel" in text]
    [ov] = [text.split() for text in said.splitlines() if "ov_engine" in text]
    assert [word for word in kernel if word != "|"] == ["kernel", "stall", "4", "700.0", "4000.0", "700.0"]
    assert [word for word in ov if word != "|"] == ["ov_engine", "collection", "1", "80.0", "80.0", "80.0"]
    assert report.pauses in report.SECTIONS


@pytest.mark.parametrize("ms, late", [(500.0, "500.0"), (500.2, "-")])
def test_a_freeze_counts_after_start_up_when_it_began_after_it(ms, late):
    rows = [{"kind": "marker", "stage": "complete", "t": 10.0, "mono_ns": 1, "at_mono_ns": 1},
            sample(11, pauses=[pause("stall", 10.5, ms)])]
    assert report.pauses(rows).split()[-1] == late


def test_a_start_up_that_never_finished_has_no_longest_after_it():
    said = report.pauses([sample(1, pauses=[pause("stall", 1, 4000.0)])])
    [kernel] = [text.split() for text in said.splitlines() if "kernel" in text]
    assert kernel[-1] == report.show(None)


def test_a_recording_without_the_reading_says_it_was_not_recorded():
    title = "\nFreezes and long collections (ms)\n"
    assert report.pauses([sample(1)]) == title + "  not recorded\n"
    assert report.pauses([sample(1, pauses=[])]) == title + "  none\n"
    head = report.pauses([sample(1, pauses=[pause("stall", 1, 4000.0)])]).splitlines()[2]
    assert head.split() == ["role", "what", "count", "median", "longest", "after", "start-up"]
