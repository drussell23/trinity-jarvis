"""The recording's life: readiness, cadence, a graceful stop, a crash's tail."""
from __future__ import annotations

import os
from typing import Any, List, Optional, Set

import pytest

from backend.core.sovereign_observer.observer import Observer, Stopped
from backend.core.sovereign_observer.protocol import READY, STOP
from backend.core.sovereign_observer.settings import SCHEMA

from .conftest import FakeBackend, policy_settings


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0
        self.pauses: List[float] = []

    def __call__(self) -> float:
        return self.now

    def pause(self, seconds: float) -> None:
        self.pauses.append(seconds)
        self.now += seconds


class Script:
    """A watch that answers from a script: each step is a set of events, or
    an exception to raise; an empty step lets the timeout pass."""

    def __init__(self, clock: Clock, steps: List[Any], on_open: Any = None) -> None:
        self.clock, self.steps, self.on_open = clock, list(steps), on_open
        self.closed = False
        self.waits: List[float] = []
        self.opened_with: Optional[tuple] = None

    def opened(self, kernel_pid: Optional[int], control_fd: Optional[int]) -> None:
        self.opened_with = (kernel_pid, control_fd)
        if self.on_open:
            self.on_open()

    def wait(self, timeout: float) -> Set[str]:
        self.waits.append(timeout)
        step = self.steps.pop(0) if self.steps else {"exit"}
        if isinstance(step, BaseException):
            raise step
        if not step:
            self.clock.now += timeout
        return step

    def close(self) -> None:
        self.closed = True


class Rows:
    def __init__(self) -> None:
        self.rows: List[dict] = []

    def write(self, row: dict) -> None:
        self.rows.append(row)

    def kinds(self) -> List[str]:
        return [row["kind"] if row["kind"] != "sample" else f"sample:{row['why']}" for row in self.rows]


def _observer(tmp_path, steps, *, control: Optional[int] = None, ready: Optional[int] = None, on_open=None, **changes):
    clock, b, rows = Clock(), FakeBackend(), Rows()
    b.add(100, 1, ["/r/unified_supervisor.py"], footprint_mb=500)
    b.add(101, 100, ["/v/python", "-m", "backend.worker"], footprint_mb=40)
    b.watch = Script(clock, steps, on_open)
    base = dict(roles={"kernel": "unified_supervisor"}, readings=("procs", "system"), boot_burst_window_s=1.0,
                burst_interval_s=0.25, calm_interval_s=1.0, relax_factor=2.0, spike_hold_s=0.5, postmortem_tail_s=1.0)
    base.update(changes)
    obs = Observer(policy_settings(tmp_path, **base), b, rows, kernel_pid=100, control_fd=control, ready_fd=ready,
                   clock=clock, wall=lambda: 1.5, pause=clock.pause, mono_ns=lambda: 7)
    return obs, b, rows, clock


def test_ready_is_said_only_after_the_first_sample_and_before_the_follow(tmp_path):
    ready_r, ready_w = os.pipe()
    seen = {}
    def at_open():
        seen["ready"] = os.read(ready_r, 8)
        seen["rows"] = list(rows.kinds())
    obs, b, rows, _ = _observer(tmp_path, [{"exit"}], ready=ready_w, on_open=at_open)
    obs.run()
    assert seen == {"ready": READY, "rows": ["session_start", "sample:first"]}
    assert os.read(ready_r, 8) == b""                                  # said once, then closed
    os.close(ready_r)
    assert b.watch.opened_with == (100, None) and b.watch.closed


def test_every_row_is_versioned_and_stamped(tmp_path):
    obs, _, rows, _ = _observer(tmp_path, [{"exit"}])
    obs.run()
    assert all(row["schema"] == SCHEMA and row["t"] == 1.5 and row["mono_ns"] == 7 for row in rows.rows)
    start = rows.rows[0]
    assert start["kernel_pid"] == 100 and start["backend"] == "fake" and start["settings"]["profile"]


def test_stop_takes_a_final_sample_and_ends_stopped(tmp_path):
    control_r, control_w = os.pipe()
    os.write(control_w, STOP)
    obs, b, rows, _ = _observer(tmp_path, [set(), {"readable", "exit"}], control=control_r)
    assert obs.run() == "stopped"
    assert rows.kinds() == ["session_start", "sample:first", "sample:boot", "sample:final", "session_end"]
    assert rows.rows[-1]["ended"] == "stopped" and rows.rows[-1]["survivors"] == [] and rows.rows[-1]["samples"] == 3
    os.close(control_w)
    os.close(control_r)


def test_a_stop_split_across_reads_is_still_a_stop(tmp_path):
    control_r, control_w = os.pipe()
    os.write(control_w, STOP[:2])
    def rest():
        os.write(control_w, STOP[2:])
    obs, _, rows, _ = _observer(tmp_path, [{"readable"}, set(), {"readable"}], control=control_r)
    obs._readings.sample = _after(obs._readings.sample, rest)
    assert obs.run() == "stopped"
    os.close(control_w)
    os.close(control_r)


def _after(fn, then):
    calls = []
    def wrapped(*a):
        calls.append(1)
        if len(calls) == 2:
            then()
        return fn(*a)
    return wrapped


def test_other_bytes_on_the_control_pipe_are_not_a_stop(tmp_path):
    control_r, control_w = os.pipe()
    os.write(control_w, b"STOPX")
    obs, _, rows, _ = _observer(tmp_path, [{"readable"}, {"exit"}], control=control_r)
    assert obs.run() == "crashed"
    os.close(control_w)
    os.close(control_r)


def test_the_pipe_closing_without_stop_waits_for_the_exit_then_tails(tmp_path):
    control_r, control_w = os.pipe()
    os.close(control_w)
    obs, b, rows, clock = _observer(tmp_path, [{"readable"}, set(), {"exit"}], control=control_r)
    assert obs.run() == "crashed"
    with pytest.raises(OSError):
        os.fstat(control_r)                                            # closed at its end of file
    assert "sample:boot" in rows.kinds()


def test_a_crash_tails_for_the_bound_at_the_burst_interval_and_names_survivors(tmp_path):
    world = {}
    obs, b, rows, clock = _observer(tmp_path, [{"exit"}], on_open=lambda: world["b"].procs.pop(100))
    world["b"] = b                                                       # the kernel goes; its worker stays
    started = clock.now
    assert obs.run() == "crashed"
    tail = [k for k in rows.kinds() if k == "sample:postmortem"]
    assert len(tail) == 5 and clock.pauses == [0.25] * 4 and clock.now - started == pytest.approx(1.0)
    end = rows.rows[-1]
    assert end["ended"] == "crashed" and end["survivors"] == [{"pid": 101, "role": "kernel/backend.worker",
                                                                "footprint_mb": 40.0}]


def test_the_tail_never_waits_past_its_bound(tmp_path):
    obs, _, _, clock = _observer(tmp_path, [{"exit"}], postmortem_tail_s=0.6)
    obs.run()
    assert clock.pauses == [0.25, 0.25, pytest.approx(0.1)]


def test_a_signal_during_the_tail_still_ends_crashed_with_what_it_saw(tmp_path):
    obs, b, rows, clock = _observer(tmp_path, [{"exit"}])
    def interrupted(seconds):
        raise Stopped("SIGTERM")
    obs._pause = interrupted
    assert obs.run() == "crashed"
    assert len(rows.rows[-1]["survivors"]) == 2


def test_a_signal_while_following_takes_the_final_sample(tmp_path):
    obs, _, rows, _ = _observer(tmp_path, [set(), Stopped("SIGTERM")])
    assert obs.run() == "stopped"
    assert rows.kinds()[-2:] == ["sample:final", "session_end"]


def test_the_cadence_sets_each_wait(tmp_path):
    obs, _, rows, clock = _observer(tmp_path, [set()] * 7 + [{"exit"}], postmortem_tail_s=0.1)
    obs.run()
    waits = obs._backend.watch.waits
    assert waits[:7] == [0.25, 0.25, 0.25, 0.25, 0.5, 1.0, 1.0]
    whys = [row["why"] for row in rows.rows if row["kind"] == "sample"][1:8]
    assert whys == ["boot", "boot", "boot", "boot", "relaxing", "calm", "calm"]   # each is its wait's why


def test_a_spike_after_boot_returns_to_the_burst(tmp_path):
    obs, b, rows, clock = _observer(tmp_path, [set()] * 7 + [{"exit"}], postmortem_tail_s=0.1)
    real = b.memory
    def spiking():
        found = real()
        found["pressure_level"] = 4 if clock.now > 1002.0 else 1
        return found
    b.memory = spiking
    obs.run()
    assert b.watch.waits[:7] == [0.25, 0.25, 0.25, 0.25, 0.5, 1.0, 0.25]   # pressure seen at 1002.5


def test_an_early_wake_does_not_sample_before_it_is_due(tmp_path):
    control_r, control_w = os.pipe()
    os.write(control_w, b"x")
    obs, _, rows, clock = _observer(tmp_path, [{"readable"}, {"exit"}], control=control_r)
    obs.run()
    assert [k for k in rows.kinds() if k.startswith("sample:") and k != "sample:postmortem"] == ["sample:first"]
    os.close(control_w)
    os.close(control_r)


def test_a_launcher_that_stopped_listening_does_not_stop_the_recording(tmp_path):
    ready_r, ready_w = os.pipe()
    os.close(ready_r)
    obs, _, rows, _ = _observer(tmp_path, [{"exit"}], ready=ready_w)
    assert obs.run() == "crashed"
    with pytest.raises(OSError):
        os.fstat(ready_w)


def test_faults_are_counted_in_the_end_row(tmp_path):
    obs, b, rows, _ = _observer(tmp_path, [{"exit"}])
    b.failing.add("memory")
    obs.run()
    assert rows.rows[-1]["faults"] == {"system": obs.samples}
    assert [row["count"] for row in rows.rows if row["kind"] == "fault"] == [1, 2, 4]
