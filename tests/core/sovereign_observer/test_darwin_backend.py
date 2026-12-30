"""The macOS backend, read against processes the test owns."""
from __future__ import annotations

import os
import struct
import subprocess
import sys
import time

import pytest

from backend.core.sovereign_observer import platform_backend

from .conftest import sleeper

pytestmark = pytest.mark.skipif(sys.platform != "darwin", reason="the macOS backend")


@pytest.fixture(scope="module")
def darwin():
    from backend.core.sovereign_observer import darwin as module
    return module


def test_this_process_is_read_without_a_child(darwin):
    me = os.getpid()
    assert me in darwin.all_pids()
    found = darwin.info(me)
    assert found.ppid == os.getppid() and found.started_us > 0 and found.comm
    assert darwin.argv(me)[1:] == sys.orig_argv[1:]
    assert os.path.samefile(darwin.exe_path(me), sys.executable)
    used = darwin.usage(me)
    assert used.footprint > 1024 * 1024 and used.lifetime_max >= used.footprint and used.cpu_ns > 0


def test_a_child_is_seen_with_its_parent_and_start(darwin):
    began = time.time()
    child = sleeper(30)
    try:
        found = darwin.info(child.pid)
        assert abs(found.started_us / 1e6 - began) < 5                       # microseconds since the epoch
        assert darwin.child_pids(os.getpid()) and child.pid in darwin.child_pids(os.getpid())
        assert found.ppid == os.getpid() and found.started_us >= darwin.info(os.getpid()).started_us
        assert darwin.argv(child.pid)[-2:] == ["-c", "import time; time.sleep(30)"]
    finally:
        child.kill()
        child.wait()
    assert darwin.info(child.pid) is None and darwin.usage(child.pid) is None and darwin.exe_path(child.pid) == ""


def test_an_exited_child_not_yet_reaped_is_not_running(darwin):
    child = sleeper(0)
    deadline = time.monotonic() + 10
    while darwin.usage(child.pid) is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert darwin.usage(child.pid) is None and child.poll() is not None


def test_procargs_are_cut_at_argc(darwin):
    raw = struct.pack("i", 2) + b"/bin/x\0\0\0/bin/x\0-a\0HOME=/secret\0"
    assert darwin.parse_procargs(raw) == ["/bin/x", "-a"]
    assert darwin.parse_procargs(b"\1") is None


def test_the_machine_memory_reading(darwin):
    found = darwin.memory()
    assert found["total_mb"] > 1024 and found["pressure_level"] in (1, 2, 4) and 0 <= found["free_pct"] <= 100
    assert found["swap_total_mb"] >= found["swap_used_mb"] >= 0
    assert set(found["counters"]) == {"pageins", "pageouts", "swapins", "swapouts"}
    assert found["wired_mb"] > 0 and found["compressor_mb"] >= 0


def test_power(darwin):
    found = darwin.power()
    assert isinstance(found["low_power"], bool) and found["thermal_state"] in (0, 1, 2, 3)


def test_mapped_files_name_the_libraries(darwin):
    files = darwin.mapped_files(os.getpid(), 100000)
    assert any(os.path.basename(path).startswith("libSystem") or "dyld" in path for path in files)
    assert len(darwin.mapped_files(os.getpid(), 1)) <= 1
    assert darwin.mapped_files(os.getpid(), 0) == set()
    assert darwin.mapped_files(999999, 10) is None


def test_the_watch_wakes_for_the_exit_and_the_pipe(darwin):
    child = sleeper(30)
    read_end, write_end = os.pipe()
    watch = darwin.Watch(child.pid, read_end)
    try:
        started = time.monotonic()
        assert watch.wait(0.05) == set() and time.monotonic() - started >= 0.04
        os.write(write_end, b"x")
        assert watch.wait(5) == {"readable"}
        os.read(read_end, 1)
        child.kill()
        assert watch.wait(5) == {"exit"}
    finally:
        watch.close()
        child.wait()
        os.close(read_end)
        os.close(write_end)


def test_a_watch_on_a_process_already_gone_says_so_once(darwin):
    child = sleeper(0)
    child.wait()
    watch = darwin.Watch(child.pid, None)
    assert watch.wait(5) == {"exit"}
    assert watch.wait(0) == set()
    watch.close()


def test_an_os_without_a_backend_says_so():
    assert platform_backend.load("plan9") == (None, "no memory observer backend for plan9 yet")
    module, why = platform_backend.load()
    assert why == "" and module.NAME == "darwin"


def test_a_backend_that_fails_to_load_says_why(monkeypatch):
    monkeypatch.setitem(platform_backend.BACKENDS, "darwin", "no_such_backend_module")
    module, why = platform_backend.load("darwin")
    assert module is None and why.startswith("the darwin observer backend did not load")


def test_many_children_are_all_listed(darwin):
    kids = [sleeper(30) for _ in range(70)]                                # past the first table's size
    try:
        assert {kid.pid for kid in kids} <= set(darwin.child_pids(os.getpid()))
    finally:
        for kid in kids:
            kid.kill()
            kid.wait()
    assert darwin.child_pids(999999) == []


def test_the_consumer_profile_asks_the_os_about_jarvis_processes_only(darwin, tmp_path):
    from backend.core.sovereign_observer.readings import Readings
    from .conftest import MARK, policy_settings
    kernel = subprocess.Popen([sys.executable, "-c", "import subprocess, sys, time; "
                               "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
                               "print(c.pid, flush=True); time.sleep(30)", MARK], stdout=subprocess.PIPE)
    grandchild = int(kernel.stdout.readline())
    named = set()

    class Watching:
        NAME = "darwin"
        def __getattr__(self, name):
            real = getattr(darwin, name)
            if name == "all_pids":
                raise AssertionError("the consumer profile listed every process")
            def asked(*args):
                if args and isinstance(args[0], int):
                    named.add(args[0])
                return real(*args)
            return asked if callable(real) else real
    try:
        s = policy_settings(tmp_path, roles={"kernel": MARK}, discovery="tree", readings=("procs", "system", "power", "libs"))
        r = Readings(s, Watching(), root=kernel.pid)
        rows = [r.sample(float(at))[0] for at in range(3)]
        assert {p["pid"] for p in rows[-1]["procs"]} == {kernel.pid, grandchild, os.getpid()}
        assert named <= {kernel.pid, grandchild, os.getpid()}
    finally:
        os.kill(grandchild, 9)
        kernel.kill()
        kernel.wait()


MB = 1024 * 1024


def test_this_process_reads_its_own_footprint_and_how_much_is_compressed(darwin):
    before = darwin.own_memory()
    assert abs(before["footprint"] - darwin.usage(os.getpid()).footprint) < 16 * MB      # the same figure, two readers
    assert before["compressed"] >= 0 and 0 < before["internal"] <= before["footprint"] + before["compressed"] + 64 * MB
    kept = b"\x01" * (64 * MB)
    after = darwin.own_memory()
    assert 60 * MB <= after["footprint"] - before["footprint"] <= 80 * MB and kept
    assert after["internal"] - before["internal"] >= 60 * MB           # written, and in memory
    assert after["compressed"] - before["compressed"] < 32 * MB        # not compressed the moment it was written


def test_memory_is_told_by_who_asked_the_os_for_it(darwin):
    before = darwin.regions(100_000)
    kept = b"\x01" * (160 * MB)                # larger than any block the allocator keeps to hand out again
    after = darwin.regions(100_000)
    was = before.get("malloc_large", {"dirty": 0, "swapped": 0, "virtual": 0, "count": 0})
    now = after["malloc_large"]
    assert 150 * MB <= (now["dirty"] + now["swapped"]) - (was["dirty"] + was["swapped"]) <= 180 * MB and kept
    assert now["virtual"] - was["virtual"] >= 160 * MB and now["count"] > was["count"]
    assert after["stack"]["count"] >= 1 and all(kind["virtual"] > 0 for kind in after.values())


def test_a_region_is_added_to_its_kind_field_by_field(darwin):
    fields = [0] * 21                                   # the 21 fields of a proc_regioninfo, as the walk unpacks them
    fields[7], fields[8], fields[10], fields[11], fields[-2], fields[-1] = 3, 9, 5, 2, 4096, 64 * 16384
    found = {}
    darwin._tally(found, fields, 16384)
    darwin._tally(found, fields, 16384)
    assert found == {"malloc_large": {"dirty": 2 * 2 * 16384, "swapped": 2 * 5 * 16384, "virtual": 2 * 64 * 16384, "count": 2}}


def test_the_walk_over_regions_stops_at_the_bound_and_an_unknown_asker_is_numbered(darwin, monkeypatch):
    assert sum(kind["count"] for kind in darwin.regions(3).values()) == 3
    monkeypatch.setattr(darwin, "_REGION_TAGS", {})
    found = darwin.regions(100_000)
    assert found and all(name.startswith("tag_") and name[4:].isdigit() for name in found)


class _Regions:
    """A libproc whose walk over regions answers with these (start, size) in turn, then with nothing."""

    def __init__(self, darwin, answers):
        self.darwin, self.answers, self.asked = darwin, list(answers), []

    def proc_pidinfo(self, pid, flavor, address, raw, size):
        self.asked.append(address)
        if not self.answers:
            return 0
        start, span = self.answers.pop(0)
        fields = [0] * 21
        fields[self.darwin._REGION_TAG_AT], fields[-2], fields[-1] = 3, start, span
        raw.raw = struct.pack(self.darwin._REGIONINFO_FORMAT, *fields)
        return size


def test_the_walk_over_regions_only_ever_goes_forward(darwin, monkeypatch):
    page = os.sysconf("SC_PAGE_SIZE")
    # A region with no size, one that starts below where it was asked, and one reported twice.
    lib = _Regions(darwin, [(0, 0), (0, 0), (page, 4 * page), (page, 4 * page), (9 * page, page)])
    monkeypatch.setattr(darwin, "_libc", lambda: lib)
    found = darwin.regions(100)
    assert lib.asked == [0, page, 2 * page, 5 * page, 6 * page, 10 * page]
    assert all(later >= sooner + page for sooner, later in zip(lib.asked, lib.asked[1:]))
    assert found["malloc_large"]["count"] == 5                         # what the OS said, each answer once


def test_a_region_that_is_gone_ends_the_walk_with_what_was_read(darwin, monkeypatch):
    page = os.sysconf("SC_PAGE_SIZE")
    lib = _Regions(darwin, [(0, page), (page, page)])                  # then nothing: unmapped under the walk, or the end
    monkeypatch.setattr(darwin, "_libc", lambda: lib)
    assert darwin.regions(100) == {"malloc_large": {"dirty": 0, "swapped": 0, "virtual": 2 * page, "count": 2}}
    monkeypatch.setattr(darwin, "_libc", lambda: _Regions(darwin, []))
    assert darwin.regions(100) is None                                 # nothing at all could be read


def test_the_walk_asks_no_more_than_the_bound_however_many_regions_there_are(darwin, monkeypatch):
    page = os.sysconf("SC_PAGE_SIZE")
    lib = _Regions(darwin, [(n * page, page) for n in range(50)])
    monkeypatch.setattr(darwin, "_libc", lambda: lib)
    assert darwin.regions(7)["malloc_large"]["count"] == 7 and len(lib.asked) == 7


class _Mapped:
    """A libproc whose walk over file-backed regions answers with these (start, size, path) in turn."""

    def __init__(self, darwin, answers):
        self.darwin, self.answers, self.asked = darwin, list(answers), []

    def proc_pidinfo(self, pid, flavor, address, raw, size):
        self.asked.append(address)
        if not self.answers:
            return 0
        start, span, path = self.answers.pop(0)
        filled = bytearray(size)
        struct.pack_into("QQ", filled, self.darwin._REGION_SPAN_AT, start, span)
        filled[self.darwin._REGION_PATH_AT:self.darwin._REGION_PATH_AT + len(path)] = path
        raw.raw = bytes(filled)
        return size


def test_the_walk_over_mapped_files_only_ever_goes_forward_too(darwin, monkeypatch):
    page = os.sysconf("SC_PAGE_SIZE")
    lib = _Mapped(darwin, [(0, 0, b"/lib/a.dylib"), (0, 0, b""), (2 * page, 3 * page, b"/lib/b.dylib")])
    monkeypatch.setattr(darwin, "_libc", lambda: lib)
    assert darwin.mapped_files(os.getpid(), 100) == {"/lib/a.dylib", "/lib/b.dylib"}
    assert lib.asked == [0, page, 2 * page, 5 * page]
