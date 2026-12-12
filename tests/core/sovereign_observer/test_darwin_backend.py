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
