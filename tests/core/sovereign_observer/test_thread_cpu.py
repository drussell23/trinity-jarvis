"""Which thread uses the CPU: the observer's ``threads`` reading, and the names threads give the OS.

2026-12-06, an idle JARVIS: the kernel used 727 ms of CPU per second and the
cockpit 430, and nothing recorded could say which thread. The observer now
reads the threads of JARVIS's own processes (two libproc calls per thread:
no fork, no task port, never another app's), and every Python thread tells
the OS its name (``backend/core/thread_names``) so a reading can name it.

The macOS calls run against this test process and threads it starts itself.
"""
from __future__ import annotations

import collections
import dataclasses
import os
import re
import struct
import sys
import threading
import time
from pathlib import Path

import pytest

from backend.core import policy_file, thread_names
from backend.core.sovereign_observer import report, settings as settings_mod
from backend.core.sovereign_observer.readings import Readings

from .conftest import FakeBackend, policy_settings

REPO = Path(__file__).resolve().parents[3]
macos = pytest.mark.skipif(sys.platform != "darwin", reason="the macOS backend")
Th = collections.namedtuple("Th", "handle cpu_ns name")
ROLES = {"kernel": r"unified_supervisor\.py", "ov": r"ouroboros_battle_test\.py"}


# -- the policy ---------------------------------------------------------------------------------------------------

def raw_policy(**changes):
    raw = dict(policy_file.section("memory_sovereign")["observer"])
    raw.update(changes)
    return raw


def test_the_shipped_policy_reads_threads_in_the_developer_profile_only():
    raw = raw_policy()
    s = settings_mod.parse(raw)
    assert "threads" in s.readings and s.threads_interval_s > 0 and s.thread_report_min_ms > 0 and s.thread_top >= 1
    assert "threads" not in raw["profiles"]["consumer"]["readings"]


@pytest.mark.parametrize("key, value", [("threads_interval_s", 0), ("threads_interval_s", -1), ("threads_interval_s", True),
                                        ("threads_interval_s", "5"), ("thread_report_min_ms", 0),
                                        ("thread_report_min_ms", None), ("thread_top", 0), ("thread_top", 1.5),
                                        ("thread_top", True)])
def test_a_thread_setting_that_does_not_hold_is_refused(key, value):
    with pytest.raises(ValueError, match=key):
        settings_mod.parse(raw_policy(**{key: value}))


@pytest.mark.parametrize("key", ["threads_interval_s", "thread_report_min_ms", "thread_top"])
def test_a_thread_setting_that_is_missing_is_refused(key):
    raw = raw_policy()
    del raw[key]
    with pytest.raises(ValueError, match=key):
        settings_mod.parse(raw)


def test_the_settings_survive_the_handover_to_the_observer():
    s = settings_mod.parse(raw_policy(threads_interval_s=7, thread_report_min_ms=2.5, thread_top=3))
    again = settings_mod.parse(settings_mod.handover(s))
    assert again == s and (again.threads_interval_s, again.thread_report_min_ms, again.thread_top) == (7.0, 2.5, 3)


# -- the reading (a fake OS) ----------------------------------------------------------------------------------------

def world() -> FakeBackend:
    b = FakeBackend()
    b.add(100, 1, ["/v/python", "/r/unified_supervisor.py"])
    b.add(150, 1, ["/v/python", "/r/scripts/ouroboros_battle_test.py"])
    b.add(300, 1, ["/Applications/Safari.app/Contents/MacOS/Safari"], exe="/Applications/Safari.app/Contents/MacOS/Safari")
    b.thread_rows = {100: [Th(1, 0, "MainThread"), Th(2, 0, "asyncio_0"), Th(3, 0, "")], 150: [Th(1, 0, "MainThread")],
                     300: [Th(9, 0, "WebKit")]}
    return b


def readings(tmp_path, b, **changes):
    given = dict(roles=ROLES, threads_interval_s=5.0, thread_report_min_ms=5.0, thread_top=12, context_top=1)
    given.update(changes)
    return Readings(policy_settings(tmp_path, **given), b)


def used(b, pid, **ms_by_handle):
    """Add CPU (in ms) to threads of *pid*, by handle (``h2=30``)."""
    b.thread_rows[pid] = [t._replace(cpu_ns=t.cpu_ns + int(ms_by_handle.get(f"h{t.handle}", 0) * 1e6))
                          for t in b.thread_rows[pid]]


def test_a_thread_seen_for_the_first_time_has_no_rate_and_is_not_reported(tmp_path):
    b = world()
    r = readings(tmp_path, b)
    row, faults, _ = r.sample(0.0)
    assert row["threads"] == [] and faults == []


def test_the_busiest_threads_of_jarvis_processes_are_reported_by_name(tmp_path):
    b = world()
    r = readings(tmp_path, b)
    r.sample(0.0)
    used(b, 100, h1=10, h2=3640, h3=25)
    used(b, 150, h1=2150)
    used(b, 300, h9=5000)
    row, faults, _ = r.sample(5.0)
    assert faults == [] and row["threads"] == [
        {"pid": 100, "role": "kernel", "thread": "asyncio_0", "cpu_ms_per_s": 728.0},
        {"pid": 150, "role": "ov", "thread": "MainThread", "cpu_ms_per_s": 430.0},
        {"pid": 100, "role": "kernel", "thread": "(unnamed)", "cpu_ms_per_s": 5.0},      # exactly the floor
    ]                                                                                   # 2 ms/s: under the floor


def test_only_jarvis_processes_are_ever_asked_for_their_threads(tmp_path):
    b = world()
    r = readings(tmp_path, b)
    b.touched.clear()
    asked = []
    real = b.threads
    b.threads = lambda pid: asked.append(pid) or real(pid)
    r.sample(0.0)
    r.sample(5.0)
    assert set(asked) == {100, 150, os.getpid()} and 300 not in asked


def test_at_most_the_policys_number_are_kept_the_busiest_first(tmp_path):
    b = world()
    b.thread_rows[100] = [Th(n, 0, f"t{n}") for n in range(1, 9)]
    r = readings(tmp_path, b, thread_top=3)
    r.sample(0.0)
    used(b, 100, **{f"h{n}": 100 * n for n in range(1, 9)})
    names = [t["thread"] for t in r.sample(5.0)[0]["threads"]]
    assert names == ["t8", "t7", "t6"]


def test_threads_with_the_same_rate_come_in_a_fixed_order(tmp_path):
    b = world()
    b.thread_rows = {100: [Th(1, 0, "b"), Th(2, 0, "a")], 150: [Th(1, 0, "z")]}
    r = readings(tmp_path, b)
    r.sample(0.0)
    used(b, 100, h1=500, h2=500)
    used(b, 150, h1=500)
    assert [(t["role"], t["thread"]) for t in r.sample(5.0)[0]["threads"]] == [("kernel", "a"), ("kernel", "b"), ("ov", "z")]


def test_the_reading_runs_on_its_own_interval(tmp_path):
    b = world()
    r = readings(tmp_path, b, threads_interval_s=5.0)
    assert "threads" in r.sample(0.0)[0]
    assert "threads" not in r.sample(4.9)[0]
    assert "threads" in r.sample(5.0)[0] and "threads" not in r.sample(9.9)[0] and "threads" in r.sample(10.0)[0]


def test_a_thread_that_ended_is_forgotten_and_a_reused_handle_starts_again(tmp_path):
    b = world()
    r = readings(tmp_path, b)
    r.sample(0.0)
    b.thread_rows[100] = [Th(1, 0, "MainThread")]                          # 2 and 3 ended
    r.sample(5.0)
    assert set(r.thread_rates._last) == {(100, 1), (150, 1)}
    b.thread_rows[100] = [Th(1, 0, "MainThread"), Th(2, int(9e9), "new-thread")]    # the handle is used again
    assert r.sample(10.0)[0]["threads"] == []                              # no rate against the thread that ended


def test_a_process_that_cannot_be_read_is_left_out_and_the_rest_are_read(tmp_path):
    b = world()
    r = readings(tmp_path, b)
    r.sample(0.0)
    real = b.threads
    b.threads = lambda pid: None if pid == 100 else real(pid)
    used(b, 150, h1=500)
    row, faults, _ = r.sample(5.0)
    assert faults == [] and [t["pid"] for t in row["threads"]] == [150]


def test_a_failing_thread_reading_is_a_fault_row_and_the_sample_goes_on(tmp_path):
    b = world()
    b.failing.add("threads")
    row, faults, _ = readings(tmp_path, b).sample(0.0)
    assert "threads" not in row and "procs" in row and "system" in row
    assert [f["reading"] for f in faults] == ["threads"] and "threads failed" in faults[0]["error"]


def test_a_profile_that_does_not_name_threads_never_reads_them(tmp_path):
    b = world()
    r = readings(tmp_path, b, readings=("procs", "system", "power"))
    r.sample(0.0)
    r.sample(5.0)
    assert b.calls.get("threads") is None


# -- the report -------------------------------------------------------------------------------------------------

def capture(*thread_readings):
    rows = [{"kind": "sample", "t": float(i), "why": "calm", "procs": [], **({} if found is None else {"threads": found})}
            for i, found in enumerate(thread_readings)]
    return rows


def thread(role, name, rate, pid=1):
    return {"pid": pid, "role": role, "thread": name, "cpu_ms_per_s": rate}


def test_the_report_says_which_threads_used_the_cpu():
    text = report.threads(capture(
        [thread("kernel", "asyncio_0", 700.0), thread("ov", "MainThread", 430.0)], None,
        [thread("kernel", "asyncio_0", 900.0)], [thread("kernel", "asyncio_0", 100.0), thread("kernel", "gc", 20.0)]))
    assert "Top idle threads (ms/s)" in text
    lines = [re.split(r"\s{2,}", line.strip()) for line in text.splitlines() if line.startswith("  ")][2:]
    assert lines == [["kernel", "asyncio_0", "700.0", "900.0", "3 of 3"], ["ov", "MainThread", "430.0", "430.0", "1 of 3"],
                     ["kernel", "gc", "20.0", "20.0", "1 of 3"]]


def test_threads_that_share_a_name_are_one_line_added_up_reading_by_reading():
    text = report.threads(capture([thread("kernel", "pool", 100.0, pid=1), thread("kernel", "pool", 50.0, pid=1),
                                   thread("kernel", "pool", 10.0, pid=2)], [thread("kernel", "pool", 40.0)]))
    assert re.search(r"kernel\s+pool\s+40\.0\s+160\.0\s+2 of 2", text)


def test_a_capture_without_thread_readings_says_nothing_was_recorded():
    assert "nothing recorded" in report.threads(capture(None, None))
    assert "nothing recorded" in report.threads(capture([], []))


def test_the_whole_report_carries_the_section(tmp_path):
    from .test_zero_forks_and_report import _capture
    assert report.threads in report.SECTIONS
    path = _capture(tmp_path)
    rows = report.load(path)
    assert "Top idle threads (ms/s)" in report.report(rows, path) and "nothing recorded" in report.threads(rows)
    report.samples(rows)[0]["threads"] = [thread("kernel", "asyncio_0", 700.0)]
    text = report.report(rows, path)
    assert re.search(r"kernel\s+asyncio_0\s+700\.0\s+700\.0\s+1 of 1", text)
    assert text.index("Samples, by why") < text.index("Top idle threads") < text.index("Heavy libraries")


# -- the macOS backend ----------------------------------------------------------------------------------------------

@pytest.fixture
def named_threads():
    """Threads of this test's own: one that works, one that waits; each names itself to the OS."""
    stop, ready = threading.Event(), threading.Barrier(3)

    def work():
        thread_names.name_this_thread("t3c-worker")
        ready.wait(10)
        while not stop.is_set():
            sum(range(2000))

    def wait():
        thread_names.name_this_thread("t3c-waiter")
        ready.wait(10)
        stop.wait(30)
    started = [threading.Thread(target=f, daemon=True) for f in (work, wait)]
    for t in started:
        t.start()
    ready.wait(10)
    yield
    stop.set()
    for t in started:
        t.join(10)


@macos
def test_the_threads_of_this_process_are_listed_with_their_names_and_cpu(named_threads):
    from backend.core.sovereign_observer import darwin
    before = {t.handle: t for t in darwin.threads(os.getpid())}
    names = {t.name for t in before.values()}
    assert {"t3c-worker", "t3c-waiter"} <= names
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:                                     # until the worker's CPU has moved 50 ms
        after = {t.handle: t for t in darwin.threads(os.getpid())}
        worker = next(t for t in after.values() if t.name == "t3c-worker")
        if worker.cpu_ns - before[worker.handle].cpu_ns >= 50e6:
            break
        time.sleep(0.01)
    waiter = next(t for t in after.values() if t.name == "t3c-waiter")
    assert worker.cpu_ns - before[worker.handle].cpu_ns >= 50e6            # nanoseconds: 50 ms of work reads as 50e6
    assert waiter.cpu_ns - before[waiter.handle].cpu_ns < 20e6             # and a waiting thread used next to none
    assert worker.handle in before and waiter.handle in before             # a handle is the thread's for its life


@macos
def test_thread_cpu_is_in_nanoseconds_not_mach_units(named_threads):
    """A thread cannot use more CPU than time passed: read in Mach units as
    nanoseconds it would seem to use a small fraction; read the other way,
    many times over."""
    from backend.core.sovereign_observer import darwin
    def worker_ns():
        return next(t for t in darwin.threads(os.getpid()) if t.name == "t3c-worker").cpu_ns
    first, began = worker_ns(), time.monotonic()
    while worker_ns() - first < 100e6 and time.monotonic() - began < 20.0:
        time.sleep(0.01)
    used_ns, wall_ns = worker_ns() - first, (time.monotonic() - began) * 1e9
    assert 100e6 <= used_ns <= wall_ns * 1.05 + 20e6


@macos
def test_more_threads_than_the_first_table_holds_are_all_listed():
    from backend.core.sovereign_observer import darwin
    darwin._cache.pop("threads", None)
    stop = threading.Event()
    started = [threading.Thread(target=stop.wait, args=(30,), daemon=True) for _ in range(80)]
    for t in started:
        t.start()
    try:
        assert len(darwin.threads(os.getpid())) >= 81 and len(darwin._cache["threads"]) >= 8 * 128
    finally:
        stop.set()
        for t in started:
            t.join(10)


@macos
def test_a_process_that_is_gone_or_not_this_users_has_no_threads_to_read():
    from backend.core.sovereign_observer import darwin
    assert darwin.threads(2 ** 22 + 12345) is None
    if os.getuid() != 0:
        assert darwin.threads(1) is None                                   # launchd: the kernel refuses, no task port asked


@macos
def test_the_thread_struct_is_the_systems_size():
    from backend.core.sovereign_observer import darwin
    assert darwin._THREADINFO_SIZE == 112 == struct.calcsize("QQ8i64s") and darwin._HANDLE_SIZE == 8
    assert (darwin._PIDLISTTHREADS, darwin._PIDTHREADINFO) == (6, 5)
    assert "threads" in darwin.__doc__ and darwin.Thread._fields == ("handle", "cpu_ns", "name")


@macos
def test_the_real_backend_feeds_the_reading_by_name(tmp_path, named_threads):
    from backend.core.sovereign_observer import darwin
    s = dataclasses.replace(policy_settings(tmp_path), roles={"me": "^$"}, readings=("procs", "threads"),
                            discovery="tree", thread_report_min_ms=50.0, threads_interval_s=0.01)
    r = Readings(s, darwin, root=os.getpid())
    r.sample(time.monotonic())
    deadline = time.monotonic() + 20.0
    found = []
    while time.monotonic() < deadline and not any(t["thread"] == "t3c-worker" for t in found):
        time.sleep(0.05)
        found = r.sample(time.monotonic())[0].get("threads") or []
    assert any(t["thread"] == "t3c-worker" and t["pid"] == os.getpid() for t in found)
    assert not any(t["thread"] == "t3c-waiter" for t in found)             # waiting is far under 50 ms of CPU a second


class FakeLibproc:
    """libproc as the test states it: ``threads`` maps a handle to (user ns, system ns, name), or None for
    a thread that ended after it was listed."""

    def __init__(self, threads):
        self.threads = threads

    def proc_pidinfo(self, pid, flavor, arg, buf, size):
        import ctypes
        if flavor == 6:
            data = b"".join(struct.pack("Q", handle) for handle in self.threads)
        else:
            found = self.threads.get(arg)
            if found is None:
                return 0
            data = struct.pack("QQ8i64s", found[0], found[1], *range(8), found[2])
        ctypes.memmove(buf, data, min(size, len(data)))
        return min(size, len(data))


@macos
def test_a_threads_cpu_is_its_user_and_system_time_together(monkeypatch):
    from backend.core.sovereign_observer import darwin
    lib = FakeLibproc({11: (3_000, 40_000, b"worker"), 12: (500, 0, b""), 13: None, 14: (0, 7, "é".encode() + b"\0junk")})
    monkeypatch.setattr(darwin, "_libc", lambda: lib)
    assert darwin.threads(4242) == [darwin.Thread(11, 43_000, "worker"), darwin.Thread(12, 500, ""),
                                    darwin.Thread(14, 7, "é")]            # 13 ended between the two calls
