"""backend.core.gc_timing: how long the collector stops a process, measured once, read three ways."""
import gc
import json
import logging
import os
import stat
import threading
import time

import pytest

from backend.core import gc_timing as gt

POLICY = {"record_over_ms": 50, "keep": 4, "totals_every_s": 30, "max_bytes": 4096}


class Clocks:
    def __init__(self):
        self.mono, self.wall = 100.0, 1_000_000.0

    def spend(self, seconds):
        self.mono += seconds
        self.wall += seconds


@pytest.fixture
def clocks():
    return Clocks()


@pytest.fixture
def timer(tmp_path, clocks):
    return gt.GcTimer(gt.parse(POLICY), tmp_path / "logs" / "gc-pauses.jsonl",
                      clock=lambda: clocks.mono, wall=lambda: clocks.wall)


@pytest.fixture(autouse=True)
def _no_process_timer():
    gt.reset_for_tests()
    yield
    gt.reset_for_tests()


def collect(timer, clocks, generation, seconds, freed=0):
    timer("start", {"generation": generation, "collected": 0, "uncollectable": 0})
    clocks.spend(seconds)
    timer("stop", {"generation": generation, "collected": freed, "uncollectable": 0})


def lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


# ------------------------------------------------------------------ the policy

def test_the_policys_bounds_are_read_and_milliseconds_become_seconds():
    assert gt.parse(POLICY) == gt.Settings(record_over_s=0.05, keep=4, totals_every_s=30.0, max_bytes=4096)


@pytest.mark.parametrize("change", [{"record_over_ms": 0}, {"keep": -1}, {"totals_every_s": "soon"},
                                    {"max_bytes": None}, {"keep": True}, {"record_over_ms": [50]}])
def test_a_bound_that_is_not_a_positive_number_gives_no_settings(change):
    assert gt.parse({**POLICY, **change}) is None


@pytest.mark.parametrize("missing", sorted(POLICY))
def test_a_missing_bound_gives_no_settings(missing):
    assert gt.parse({k: v for k, v in POLICY.items() if k != missing}) is None
    assert gt.parse({}) is None


def test_the_shipped_policy_gives_every_bound():
    cfg = gt.settings()
    assert cfg is not None and cfg.record_over_s > 0 and cfg.keep >= 1 and cfg.max_bytes > 1024


def test_an_unreadable_policy_gives_no_settings(monkeypatch):
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: (_ for _ in ()).throw(OSError("gone")))
    assert gt.settings() is None


# ------------------------------------------------------------------ measuring

def test_every_collection_is_counted_and_timed_by_generation(timer, clocks):
    collect(timer, clocks, 0, 0.001)
    collect(timer, clocks, 0, 0.003)
    collect(timer, clocks, 2, 0.5)
    assert timer.count == [2, 0, 1]
    assert timer.total_s == pytest.approx([0.004, 0.0, 0.5])
    assert timer.max_s == pytest.approx([0.003, 0.0, 0.5])
    collect(timer, clocks, 0, 0.002)                        # a shorter one after the longest
    collect(timer, clocks, 2, 0.1)
    assert timer.max_s == pytest.approx([0.003, 0.0, 0.5]) and timer.count == [3, 0, 2]


def test_a_stop_with_no_start_is_not_a_collection(timer, clocks):
    timer("stop", {"generation": 2, "collected": 0})
    assert timer.count == [0, 0, 0] and timer.in_progress() is None
    collect(timer, clocks, 1, 0.2)
    timer("stop", {"generation": 1})                       # a second stop for one start
    assert timer.count == [0, 1, 0]


@pytest.mark.parametrize("info", [{}, {"generation": 99}, {"generation": -5}, {"generation": "x"}, None, {"collected": None}])
def test_nothing_is_ever_raised_into_the_collector(timer, clocks, info):
    timer("start", info)
    clocks.spend(1.0)
    timer("stop", info)
    assert sum(timer.count) == 1 and timer.count[min(2, 99) if info == {"generation": 99} else 0] == 1


def test_a_clock_that_fails_is_swallowed(tmp_path):
    def broken():
        raise RuntimeError("clock")
    armed = gt.GcTimer(gt.parse(POLICY), tmp_path / "g.jsonl", clock=broken, wall=lambda: 1.0)
    armed("start", {"generation": 0})
    armed("stop", {"generation": 0})
    assert armed.count == [0, 0, 0]


def test_a_clock_that_steps_back_never_gives_a_negative_time(timer, clocks):
    collect(timer, clocks, 2, -5.0)
    assert timer.total_s[2] == 0.0 and timer.count[2] == 1


def test_a_collection_running_now_can_be_seen_from_another_thread(timer, clocks):
    assert timer.in_progress() is None
    timer("start", {"generation": 2})
    clocks.spend(3.25)
    assert timer.in_progress() == (2, pytest.approx(3.25))
    assert "generation 2 collection RUNNING NOW for 3.25s" in timer.describe()
    timer("stop", {"generation": 2})
    assert timer.in_progress() is None


def test_the_dump_line_says_what_the_collector_last_did(timer, clocks):
    assert timer.describe() == "no collection over 50 ms yet"
    collect(timer, clocks, 0, 0.01)
    assert timer.describe() == "no collection over 50 ms yet"
    collect(timer, clocks, 2, 0.81)
    clocks.spend(1.2)
    assert timer.describe() == "last long collection: generation 2, 0.81s, ended 1.2s ago"


def test_the_longest_of_a_generation_is_given_once(timer, clocks):
    collect(timer, clocks, 2, 0.2)
    collect(timer, clocks, 2, 0.9)
    collect(timer, clocks, 2, 0.4)
    collect(timer, clocks, 1, 5.0)
    assert timer.take_longest(2) == pytest.approx(0.9)
    assert timer.take_longest(2) == 0.0
    assert timer.take_longest(1) == pytest.approx(5.0)
    assert timer.take_longest(0) == 0.0 and timer.take_longest(99) == 0.0 and timer.take_longest(-1) == 0.0


# ------------------------------------------------------------------ what is recorded

def test_only_a_collection_at_or_over_the_bound_is_its_own_line(timer, clocks):
    clocks.mono = 0.0                                       # so that the bound itself is exact in binary
    collect(timer, clocks, 1, 0.05, freed=7)
    collect(timer, clocks, 2, 0.049)
    collect(timer, clocks, 2, 0.75, freed=1200)
    rows = timer.rows()
    assert [(r["kind"], r.get("generation"), r.get("ms"), r.get("collected")) for r in rows] == [
        ("pause", 1, 50.0, 7), ("pause", 2, 750.0, 1200), ("totals", None, None, None)]
    assert rows[0]["t"] < rows[1]["t"] and all(r["pid"] == os.getpid() for r in rows)
    totals = rows[-1]
    assert totals["count"] == [0, 1, 2] and totals["max_ms"] == [0.0, 50.0, 750.0]
    assert totals["total_ms"] == [0.0, 50.0, 799.0] and totals["dropped"] == 0 and totals["schema"] == gt.SCHEMA
    assert [r["kind"] for r in timer.rows()] == ["totals"]        # a pause is written once


def test_past_the_bound_the_oldest_pause_is_dropped_and_counted(timer, clocks):
    for n in range(7):
        collect(timer, clocks, 2, 0.1 + n)
    rows = timer.rows()
    assert [r["ms"] for r in rows[:-1]] == [3100.0, 4100.0, 5100.0, 6100.0]
    assert rows[-1]["dropped"] == 3 and rows[-1]["count"][2] == 7      # dropped from the lines, never from the totals


def test_the_callback_itself_writes_nothing(timer, clocks):
    collect(timer, clocks, 2, 9.0)
    assert not timer.path.exists() and not timer.path.parent.exists()


def test_a_long_collection_wakes_the_writer_and_a_short_one_does_not_until_totals_are_due(timer, clocks):
    collect(timer, clocks, 0, 0.001)
    assert not timer._wake.is_set()
    clocks.spend(29.0)
    collect(timer, clocks, 0, 0.001)
    assert not timer._wake.is_set()
    clocks.spend(1.0)
    collect(timer, clocks, 0, 0.001)
    assert timer._wake.is_set()
    timer._wake.clear()
    timer.flush()
    collect(timer, clocks, 0, 0.001)                        # totals were just written: not due again
    assert not timer._wake.is_set()
    collect(timer, clocks, 2, 0.5)
    assert timer._wake.is_set()


def test_totals_are_due_at_the_moment_itself(timer, clocks):
    step = 2 ** -10                                         # exact in binary, and under the recording bound
    timer._totals_due = clocks.wall + 2 * step
    collect(timer, clocks, 0, step)
    assert not timer._wake.is_set()
    collect(timer, clocks, 0, step)
    assert clocks.wall == timer._totals_due and timer._wake.is_set()


def test_closing_writes_what_is_owed_even_if_the_writer_never_ran(timer, clocks):
    collect(timer, clocks, 2, 0.3)
    timer.close()
    assert [r["kind"] for r in lines(timer.path)] == ["pause", "totals"]


def test_the_record_is_private_json_lines_that_are_appended(timer, clocks):
    collect(timer, clocks, 2, 0.3)
    assert timer.flush() is True
    collect(timer, clocks, 2, 0.4)
    assert timer.flush() is True
    rows = lines(timer.path)
    assert [r["kind"] for r in rows] == ["pause", "totals", "pause", "totals"]
    assert stat.S_IMODE(timer.path.stat().st_mode) == 0o600
    assert rows[-1]["count"] == [0, 0, 2]


def test_a_file_that_cannot_be_written_is_said_once_and_timing_goes_on(tmp_path, clocks, caplog):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    armed = gt.GcTimer(gt.parse(POLICY), blocker / "gc.jsonl", clock=lambda: clocks.mono, wall=lambda: clocks.wall)
    with caplog.at_level(logging.WARNING, logger=gt.logger.name):
        collect(armed, clocks, 2, 0.3)
        assert armed.flush() is False and armed.flush() is False
    assert len([r for r in caplog.records if "cannot be written" in r.getMessage()]) == 1
    collect(armed, clocks, 2, 0.6)
    assert armed.count[2] == 2 and armed.take_longest(2) == pytest.approx(0.6)
    armed.path = tmp_path / "ok.jsonl"
    assert armed.flush() is True
    with caplog.at_level(logging.WARNING, logger=gt.logger.name):
        armed.path = blocker / "gc.jsonl"
        armed.flush()
    assert len([r for r in caplog.records if "cannot be written" in r.getMessage()]) == 2   # said again after it had worked


def test_a_full_file_becomes_the_one_older_file(tmp_path):
    path = tmp_path / "gc.jsonl"
    gt.append(path, [{"n": 1, "pad": "x" * 64}], 64)
    gt.append(path, [{"n": 2}], 64)                         # the first is at the bound: it is moved aside
    gt.append(path, [{"n": 3}], 64)                         # the second is under it: appended to
    assert [r["n"] for r in lines(path)] == [2, 3]
    assert [r["n"] for r in lines(tmp_path / "gc.jsonl.1")] == [1]
    gt.append(path, [{"n": 4, "pad": "y" * 64}], 64)
    gt.append(path, [{"n": 5}], 64)
    assert [r["n"] for r in lines(tmp_path / "gc.jsonl.1")] == [2, 3, 4] and [r["n"] for r in lines(path)] == [5]
    assert sorted(p.name for p in tmp_path.iterdir()) == ["gc.jsonl", "gc.jsonl.1"]


# ------------------------------------------------------------------ armed, with the real collector

def wait_for(condition, seconds=5.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def test_armed_it_times_the_real_collector_and_the_writer_thread_writes_when_woken(tmp_path, clocks):
    ticks = iter(range(0, 10_000_000, 1))
    armed = gt.GcTimer(gt.parse(POLICY), tmp_path / "gc.jsonl", clock=lambda: float(next(ticks)), wall=time.time)
    armed.start()
    try:
        assert armed in gc.callbacks
        gc.collect()                                        # each real collection "takes" 1 s of the fake clock
        assert armed.count[2] >= 1
        assert wait_for(armed.path.exists)
        assert wait_for(lambda: any(r["kind"] == "pause" and r["generation"] == 2 for r in lines(armed.path)))
        assert threading.current_thread().name != "gc-timing-writer"
        assert any(t.name == "gc-timing-writer" and t.daemon for t in threading.enumerate())
    finally:
        armed.close()
    assert armed not in gc.callbacks
    assert wait_for(lambda: not armed._thread.is_alive())
    assert lines(armed.path)[-1]["kind"] == "totals"        # closing writes what is owed
    before = list(armed.count)
    gc.collect()
    assert armed.count == before
    armed.close()                                           # closing twice is safe


def test_the_writer_sleeps_until_woken(tmp_path, clocks):
    armed = gt.GcTimer(gt.parse(POLICY), tmp_path / "gc.jsonl", clock=lambda: clocks.mono, wall=lambda: clocks.wall)
    armed._thread = threading.Thread(target=armed._run, daemon=True)
    armed._thread.start()
    try:
        time.sleep(0.15)
        assert not armed.path.exists()                      # nothing happened: nothing was written
        collect(armed, clocks, 2, 0.2)
        assert wait_for(armed.path.exists)
    finally:
        armed.close()


# ------------------------------------------------------------------ one timer for the process

@pytest.fixture
def policy(monkeypatch):
    from backend.core import policy_file
    given = {"gc_timing": dict(POLICY)}
    monkeypatch.setattr(policy_file, "section", lambda name: dict(given.get(name) or {}))
    return given


def test_install_arms_one_timer_and_tells_stall_dumps(policy):
    from backend.hud import stall_sampler
    assert gt.timer() is None and gt.take_longest(2) == 0.0
    assert gt.install() is True
    armed = gt.timer()
    assert armed is not None and armed in gc.callbacks and armed.path == gt.default_path()
    assert gt.install() is True and gt.timer() is armed and gc.callbacks.count(armed) == 1
    assert any(line.startswith("gc: ") for line in stall_sampler.holders_report())
    gt.reset_for_tests()
    assert armed not in gc.callbacks and gt.timer() is None


def test_without_its_policy_the_timer_stays_off_and_says_so_once(policy, caplog):
    policy["gc_timing"].pop("keep")
    callbacks = list(gc.callbacks)
    with caplog.at_level(logging.WARNING, logger=gt.logger.name):
        assert gt.install() is False and gt.install() is False
    assert gt.timer() is None and gc.callbacks == callbacks and gt.take_longest(2) == 0.0
    said = [r.getMessage() for r in caplog.records if "[GcTiming] off" in r.getMessage()]
    assert len(said) == 1 and "keep" in said[0]


def test_a_fault_while_arming_is_reported_not_raised(policy, monkeypatch, caplog):
    monkeypatch.setattr(gt, "default_path", lambda: (_ for _ in ()).throw(RuntimeError("no logs folder")))
    with caplog.at_level(logging.WARNING, logger=gt.logger.name):
        assert gt.install() is False
    assert gt.timer() is None and any("could not be armed" in r.getMessage() for r in caplog.records)


def test_the_module_level_ask_reads_the_armed_timer(policy, tmp_path, clocks):
    armed = gt.GcTimer(gt.parse(POLICY), tmp_path / "g.jsonl", clock=lambda: clocks.mono, wall=lambda: clocks.wall)
    gt._timer = armed
    try:
        collect(armed, clocks, 2, 0.7)
        assert gt.take_longest(2) == pytest.approx(0.7) and gt.take_longest(2) == 0.0
    finally:
        gt._timer = None


def test_every_process_that_watches_its_loop_times_its_collector(monkeypatch):
    from backend.hud import stall_sampler
    armed = []
    monkeypatch.setattr(gt, "install", lambda: armed.append(1) or True)
    monkeypatch.setenv(stall_sampler.ENV_ENABLED, "1")
    sampler = stall_sampler.StallSampler(heartbeat=lambda: 0.0, dump_path=lambda: None, keep_in_ledger=False)
    try:
        assert sampler.start() is True and armed == [1]
    finally:
        sampler.stop()


def test_a_disabled_sampler_arms_nothing_and_a_failing_timer_does_not_stop_the_sampler(monkeypatch):
    from backend.hud import stall_sampler
    armed = []
    monkeypatch.setattr(gt, "install", lambda: armed.append(1) or True)
    monkeypatch.setenv(stall_sampler.ENV_ENABLED, "0")
    assert stall_sampler.StallSampler(heartbeat=lambda: 0.0).start() is False and armed == []
    monkeypatch.setenv(stall_sampler.ENV_ENABLED, "1")
    monkeypatch.setattr(gt, "install", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    sampler = stall_sampler.StallSampler(heartbeat=lambda: 0.0, dump_path=lambda: None, keep_in_ledger=False)
    try:
        assert sampler.start() is True
    finally:
        sampler.stop()


def test_a_stall_dump_names_a_collection_that_is_running(policy, tmp_path, clocks):
    from backend.hud import stall_sampler
    armed = gt.GcTimer(gt.parse(POLICY), tmp_path / "g.jsonl", clock=lambda: clocks.mono, wall=lambda: clocks.wall)
    gt._tell_stall_dumps(armed)
    armed("start", {"generation": 2})
    clocks.spend(4.5)
    try:
        assert "gc: generation 2 collection RUNNING NOW for 4.50s" in stall_sampler.holders_report()
    finally:
        armed("stop", {"generation": 2})
        stall_sampler._HOLDERS.pop("gc", None)


def test_no_function_here_is_longer_than_thirty_executable_lines():
    import ast
    from pathlib import Path
    src = Path(gt.__file__).read_text()
    text = src.splitlines()
    for node in ast.walk(ast.parse(src)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            body = node.body[1:] if ast.get_docstring(node) is not None else node.body
            used = {n for part in body for sub in ast.walk(part) if hasattr(sub, "lineno")
                    for n in range(sub.lineno, sub.end_lineno + 1)}
            count = sum(1 for n in used if text[n - 1].strip() and not text[n - 1].strip().startswith("#"))
            assert count <= 30, f"{node.name}: {count}"
