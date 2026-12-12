"""Behaviour of functions split to meet the function-length rule (2026-12-05).

Written against the code BEFORE the split and run on both sides: the file
descriptor check of ``TrinityAdvancedCoordinator`` and the TUI's key loop.
Nothing here reads the real terminal, signals a real process or depends on
the real descriptor count.
"""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import types

import pytest

from backend.core import trinity_integrator as ti
from backend.core.ouroboros.battle_test import ouroboros_tui as tui_mod


# ------------------------------------------------------- file descriptors

class FakeProc:
    """Counts only the way its platform counts: descriptors on POSIX, kernel
    handles on Windows; asking the other way fails the test."""
    def __init__(self, count=0, boom=None, windows=False):
        self.count, self.boom, self.windows = count, boom, windows

    def num_fds(self):
        assert not self.windows, "Windows has no descriptor count"
        if self.boom:
            raise self.boom
        return self.count

    def num_handles(self):
        assert self.windows, "POSIX counts descriptors, not handles"
        return self.count


def coordinator(baseline=None, threshold=100, warn=80.0, crit=90.0):
    c = object.__new__(ti.TrinityAdvancedCoordinator)
    c._fd_baseline, c._fd_leak_threshold = baseline, threshold
    c._config = {"fd_warning_percent": warn, "fd_critical_percent": crit}
    return c


@pytest.fixture
def host(monkeypatch):
    def set_(count, soft=1000, hard=2000, boom=None, windows=False):
        monkeypatch.setattr(ti.psutil, "Process", lambda: FakeProc(count, boom, windows))
        limits = types.SimpleNamespace(RLIMIT_NOFILE=8, getrlimit=lambda key: (soft, hard))
        monkeypatch.setattr(ti, "resource", None if windows else limits)
    return set_


def check(c):
    return asyncio.run(c.check_file_descriptors())


def test_the_first_reading_is_the_baseline_and_reports_every_metric_in_order(host):
    host(500)
    c = coordinator()
    ok, metrics = check(c)
    assert ok and c._fd_baseline == 500
    assert list(metrics.items()) == [
        ("current", 500), ("baseline", 500), ("soft_limit", 1000), ("hard_limit", 2000),
        ("percent_used", 50.0), ("increase_from_baseline", 0), ("possible_leak", False), ("warnings", [])]


@pytest.mark.parametrize("count, ok, warnings", [
    (799, True, []),
    (800, True, ["WARNING: FD usage 80.0%"]),
    (899, True, ["WARNING: FD usage 89.9%"]),
    (900, False, ["CRITICAL: FD usage 90.0%"]),
])
def test_usage_is_judged_against_the_configured_percentages(host, count, ok, warnings):
    host(count)
    assert check(coordinator(baseline=count)) [0] is ok
    assert check(coordinator(baseline=count))[1]["warnings"] == warnings


def test_a_leak_is_an_increase_beyond_the_threshold_and_is_warned_after_usage(host):
    host(201)
    assert check(coordinator(baseline=101))[1]["possible_leak"] is False      # exactly the threshold
    host(950)
    ok, metrics = check(coordinator(baseline=100))
    assert not ok and metrics["possible_leak"] and metrics["increase_from_baseline"] == 850
    assert metrics["warnings"] == ["CRITICAL: FD usage 95.0%", "WARNING: Possible FD leak (+850 from baseline)"]


def test_a_baseline_that_is_not_a_mapping_is_refused():
    from backend.core.ouroboros.governance import function_length as fl
    for text in ("[]", '"x"', '{"schema": "other", "functions": {}}'):
        with pytest.raises(ValueError):
            fl.Baseline.parse(text, "t")


def test_a_zero_soft_limit_reads_as_no_usage(host):
    host(5, soft=0)
    assert check(coordinator())[1]["percent_used"] == 0


def test_any_failure_is_reported_not_raised(host):
    host(5, boom=RuntimeError("no proc"))
    assert check(coordinator()) == (False, {"error": "no proc"})


def test_without_rlimits_kernel_handles_are_counted_against_the_os_ceiling(host):
    host(1 << 20, windows=True)
    ok, metrics = check(coordinator())
    assert ok and metrics["current"] == 1 << 20
    assert metrics["soft_limit"] == metrics["hard_limit"] == 1 << 24


# --------------------------------------------------------------- key loop

class FakeTUI:
    def __init__(self, calls, boom_on=None):
        self.calls, self.boom_on = calls, boom_on
        self.console = types.SimpleNamespace(print=lambda text: calls.append(("print", text)))

    def __getattr__(self, name):
        def record():
            self.calls.append(name)
            if name == self.boom_on:
                raise RuntimeError(name)
        return record


class FakeTerminal:
    TCSADRAIN = 1

    def __init__(self, calls):
        self.calls = calls

    def tcgetattr(self, fd):
        self.calls.append("save")
        return "saved"

    def tcsetattr(self, fd, when, settings):
        self.calls.append(("restore", when, settings))

    def setcbreak(self, fd):
        self.calls.append("cbreak")


def run_keys(monkeypatch, script, *, terminal=True, boom_on=None, running=True):
    """Drive _input_loop with *script*: each item a key to return or an
    exception to raise; after it ends, the handler stops."""
    calls = []
    fake = FakeTerminal(calls)
    monkeypatch.setattr(tui_mod, "termios", fake if terminal else None)
    monkeypatch.setattr(tui_mod, "tty", fake if terminal else None)
    monkeypatch.setattr(tui_mod.sys.stdin, "fileno", lambda: 0, raising=False)
    h = tui_mod.KeyboardHandler(FakeTUI(calls, boom_on))
    h._running = running
    keys = iter(script)

    def read_key():
        item = next(keys, None)
        if item is None:
            h._running = False
            return ""
        if isinstance(item, BaseException):
            raise item
        return item
    h._read_key = read_key
    asyncio.run(asyncio.wait_for(h._input_loop(), timeout=10))
    return calls


def test_each_control_key_does_its_one_thing_and_the_terminal_is_restored(monkeypatch):
    calls = run_keys(monkeypatch, ["\x0f", "e", "", "x", "d"])
    assert calls == ["save", "cbreak", "toggle_expand", "toggle_explore", "toggle_diffs",
                     ("restore", FakeTerminal.TCSADRAIN, "saved")]


def test_ctrl_b_announces_and_suspends_this_process(monkeypatch):
    sent = []
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append((pid, sig)))
    calls = run_keys(monkeypatch, ["\x02"])
    assert any(c[0] == "print" and "Session sent to background" in c[1] for c in calls if isinstance(c, tuple))
    signal = __import__("signal")
    assert sent == ([(os.getpid(), signal.SIGTSTP)] if hasattr(signal, "SIGTSTP") else [])


def test_a_read_that_times_out_waits_again_and_ended_input_stops_the_loop(monkeypatch):
    assert run_keys(monkeypatch, [asyncio.TimeoutError(), "e", EOFError(), "d"])[2:4] == [
        "toggle_explore", ("restore", 1, "saved")]
    assert "toggle_diffs" not in run_keys(monkeypatch, [OSError("gone"), "d"])


def test_a_failing_action_ends_the_loop_quietly_and_still_restores(monkeypatch):
    calls = run_keys(monkeypatch, ["e", "d"], boom_on="toggle_explore")
    assert calls == ["save", "cbreak", "toggle_explore", ("restore", 1, "saved")]


def test_without_a_posix_terminal_nothing_is_saved_or_restored(monkeypatch):
    assert run_keys(monkeypatch, ["d"], terminal=False) == ["toggle_diffs"]


def test_a_handler_that_is_not_running_reads_nothing(monkeypatch):
    assert run_keys(monkeypatch, ["e"], running=False) == ["save", "cbreak", ("restore", 1, "saved")]


# ---------------------------------------------------------- leak reaping

STUBBORN = ("import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
            "print('ready', flush=True); time.sleep(600)")


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="POSIX signals")
@pytest.mark.parametrize("own_group", [True, False])
def test_a_leak_that_ignores_sigterm_is_killed_after_the_grace(monkeypatch, own_group):
    """This test's own sleeper, which ignores SIGTERM, is the only process signalled."""
    from tests.support import isolation_guard as iso
    monkeypatch.setenv("JARVIS_TEST_REAP_GRACE_S", "0.5")
    before = iso.child_pids()
    child = subprocess.Popen([sys.executable, "-c", STUBBORN], stdout=subprocess.PIPE,
                             start_new_session=own_group)
    try:
        assert child.stdout.readline().strip() == b"ready"           # SIGTERM is ignored from here
        report = iso.reap_new_children(before)
        # the reaper collected its status itself: what matters is that it is gone
        assert child.wait(timeout=10) is not None and not iso.child_pids() - before
        assert report.reaped[0].startswith(f"{child.pid} ")
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
        child.stdout.close()
