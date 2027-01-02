"""The Linux backend: its parsing against a /proc tree written here (runs on
every OS), and its live readings on Linux itself (skipped elsewhere)."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.core.sovereign_observer import linux, platform_backend

KB = 1024
MB = 1024 * 1024
STAT = ("4242 (py thon) (x)) S 1 4242 4242 0 -1 4194560 900 0 7 0 250 50 0 0 20 0 3 0 "
        "12345 1000000 400 18446744073709551615 0 0 0 0 0 0 0 0 0 0 0 0 17 3 0 0 0 0 0")
STATUS = ("Name:\tpy thon\nVmHWM:\t  204800 kB\nVmRSS:\t  102400 kB\nRssAnon:\t   81920 kB\n"
          "VmSwap:\t    1024 kB\nvoluntary_ctxt_switches:\t30\nnonvoluntary_ctxt_switches:\t12\n")
MEMINFO = ("MemTotal:       16384000 kB\nMemFree:         1024000 kB\nMemAvailable:    4096000 kB\n"
           "Cached:          2048000 kB\nActive:          6144000 kB\nInactive:        3072000 kB\n"
           "SwapTotal:       2048000 kB\nSwapFree:        1536000 kB\n")


@pytest.fixture
def proc(tmp_path: Path, monkeypatch) -> Path:
    """A /proc and /sys of one machine with process 4242 (and its child 4243)."""
    root, sys_root = tmp_path / "proc", tmp_path / "sys"
    me = root / "4242"
    for folder in (me / "task" / "4242", me / "task" / "4250", root / "4243", root / "sys" / "kernel" / "random",
                   root / "pressure", sys_root / "firmware" / "acpi"):
        folder.mkdir(parents=True)
    files = {
        me / "stat": STAT, me / "status": STATUS, me / "io": "read_bytes: 4096\nwrite_bytes: 8192\n",
        me / "cmdline": "python3\0-m\0backend.main\0", me / "task" / "4242" / "children": "4243 ",
        me / "task" / "4250" / "children": "", me / "task" / "4242" / "stat": STAT,
        me / "task" / "4250" / "stat": STAT.replace("(py thon) (x))", "(worker)").replace(" 250 50 ", " 30 20 "),
        me / "maps": ("7f00-7f10 r-xp 0 08:01 1 /usr/lib/libc.so.6\n7f10-7f20 rw-p 0 00:00 0 [heap]\n"
                      "7f20-7f30 r--p 0 08:01 2 /models/w.gguf (deleted)\n7f30-7f40 r--p 0 08:01 3 /usr/lib/x.so\n"),
        root / "4243" / "stat": STAT.replace("4242 (py", "4243 (py").replace(" S 1 ", " S 4242 "),
        root / "meminfo": MEMINFO, root / "vmstat": "pgmajfault 77\npgpgout 88\npswpin 5\npswpout 6\n",
        root / "stat": "cpu  100 5 50 800 45 1 2 0 0 0\ncpu0 1 1 1 1 1 1 1 0\nbtime 1700000000\n",
        root / "sys" / "kernel" / "random" / "boot_id": "6f1c0b2e-1111-4222-8333-944455556666\n",
        root / "pressure" / "memory": ("some avg10=1.50 avg60=0.80 avg300=0.10 total=123\n"
                                       "full avg10=0.25 avg60=0.10 avg300=0.00 total=45\n"),
        sys_root / "firmware" / "acpi" / "platform_profile": "low-power\n"}
    for path, text in files.items():
        path.write_text(text)
    monkeypatch.setattr(linux, "PROC", root)
    monkeypatch.setattr(linux, "SYS", sys_root)
    monkeypatch.setattr(linux, "_cache", {"tick_ns": 1e9 / 100})
    return root


def test_a_name_with_spaces_and_parentheses_ends_at_the_last_one() -> None:
    assert linux.parse_stat(STAT)[:3] == ["py thon) (x)", "S", "1"]
    assert linux.parse_stat("garbage") is None


def test_kb_fields_are_bytes_and_counts_are_counts() -> None:
    found = linux.parse_fields(STATUS + "pgmajfault 9\nread_bytes: 7\n")
    assert (found["VmRSS"], found["voluntary_ctxt_switches"], found["pgmajfault"], found["read_bytes"]) == \
        (102400 * KB, 30, 9, 7)


def test_a_process_is_read_from_its_files(proc: Path) -> None:
    assert linux.all_pids() == [4242, 4243]
    found = linux.info(4242)
    assert (found.ppid, found.comm) == (1, "py thon) (x)")
    assert found.started_us == 1700000000 * 1_000_000 + 12345 * 10_000          # btime + starttime ticks
    assert linux.argv(4242) == ["python3", "-m", "backend.main"]
    assert linux.child_pids(4242) == [4243]
    used = linux.usage(4242)
    assert (used.footprint, used.resident, used.lifetime_max) == (82944 * KB, 102400 * KB, 204800 * KB)
    assert (used.cpu_ns, used.pageins, used.wakeups) == (300 * 1e7, 7, 42)
    assert (used.read_bytes, used.written_bytes) == (4096, 8192)


def test_a_process_gone_or_not_ours_is_none(proc: Path) -> None:
    (proc / "4243" / "status").write_text(STATUS)
    (proc / "4243" / "io").write_text("x")
    (proc / "4243" / "io").chmod(0)
    assert linux.info(9999) is None and linux.usage(9999) is None and linux.argv(9999) is None
    assert linux.threads(9999) is None and linux.mapped_files(9999, 10) is None and linux.exe_path(9999) == ""
    if hasattr(os, "geteuid") and os.geteuid() != 0:                            # chmod(0) hides nothing on Windows
        assert linux.usage(4243) is None                                         # its io is not ours to read


def test_children_come_from_parents_where_the_kernel_keeps_no_children_file(proc: Path) -> None:
    for task in (proc / "4242" / "task").iterdir():
        (task / "children").unlink()
    assert linux.child_pids(4242) == [4243]


def test_threads_and_mapped_files(proc: Path) -> None:
    assert [(t.handle, t.cpu_ns, t.name) for t in linux.threads(4242)] == \
        [(4242, 300 * 10_000_000, "py thon) (x)"), (4250, 50 * 10_000_000, "worker")]
    assert linux.mapped_files(4242, 10) == {"/usr/lib/libc.so.6", "/models/w.gguf", "/usr/lib/x.so"}
    assert linux.mapped_files(4242, 1) == {"/usr/lib/libc.so.6"}                  # at most max_regions


def test_the_machine_is_read_from_its_files(proc: Path) -> None:
    found = linux.memory()
    assert (found["total_mb"], found["available_mb"], found["free_mb"]) == (16000.0, 4000.0, 1000.0)
    assert (found["swap_used_mb"], found["free_pct"], found["pressure_level"]) == (500.0, 25, None)
    assert (found["psi_some_avg10"], found["psi_full_avg10"]) == (1.5, 0.25)
    assert found["counters"] == {"pageins": 77, "pageouts": 88, "swapins": 5, "swapouts": 6}
    assert "gpu_in_use_mb" not in found and not hasattr(linux, "gpu_memory")    # null in the verdict, not a guess
    assert linux.cpu_ticks() == {"user": 100, "nice": 5, "system": 50, "idle": 845, "irq": 1, "softirq": 2,
                                 "steal": 0}
    assert linux.boot_session() == "6f1c0b2e-1111-4222-8333-944455556666"
    assert linux.power() == {"low_power": True, "thermal_state": None}


def test_a_kernel_without_psi_or_a_profile_says_none(proc: Path) -> None:
    (proc / "pressure" / "memory").unlink()
    (proc.parent / "sys" / "firmware" / "acpi" / "platform_profile").unlink()
    assert (linux.memory()["psi_some_avg10"], linux.power()["low_power"]) == (None, None)


def test_the_compressed_pool_is_zswaps_and_none_where_the_kernel_keeps_none(proc: Path) -> None:
    assert linux.memory()["compressor_mb"] is None                               # no Zswap line: not read, not 0
    (proc / "meminfo").write_text(MEMINFO + "Zswap:            256000 kB\nZswapped:        1024000 kB\n")
    assert linux.memory()["compressor_mb"] == 250.0                              # what it takes, not what it holds
    (proc / "meminfo").write_text(MEMINFO + "Zswap:                 0 kB\n")
    assert linux.memory()["compressor_mb"] == 0.0                                # kept and empty is a reading


def test_a_meminfo_without_a_total_is_an_error_not_a_reading(proc: Path) -> None:
    (proc / "meminfo").write_text("MemFree: 1 kB\n")
    with pytest.raises(OSError, match="MemTotal"):
        linux.memory()


def test_linux_has_a_backend_and_its_headroom_is_the_kernels_estimate(proc: Path) -> None:
    from backend.core import sovereign_state as ss
    from backend.core import policy_file
    module, why = platform_backend.load("linux")
    assert module is linux and why == ""
    s = ss.parse(policy_file.section("memory_sovereign")["state"], 5.0, "linux")
    assert sum(linux.memory()[term] for term in s.headroom_terms) == 4000.0       # MemAvailable


# -- live, on Linux itself ---------------------------------------------------------------------------------

live = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads this machine's /proc")


@live
def test_this_process_is_read_without_a_child() -> None:
    me = os.getpid()
    assert me in linux.all_pids() and linux.info(me).ppid == os.getppid()
    assert os.path.samefile(linux.exe_path(me), sys.executable)
    assert linux.usage(me).resident > 0 and linux.threads(me)
    assert linux.memory()["available_mb"] > 0 and len(linux.boot_session()) == 36


@live
def test_the_watch_wakes_for_the_kernels_exit_and_the_pipe() -> None:
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    read_fd, write_fd = os.pipe()
    watch = linux.Watch(child.pid, read_fd)
    try:
        assert watch.wait(0.0) == set()
        os.write(write_fd, b"x")
        assert watch.wait(5.0) == {"readable"}
        os.read(read_fd, 1)
        assert child.stdin is not None
        child.stdin.close()
        child.wait(10)
        assert watch.wait(5.0) == {"exit"}
    finally:
        watch.close()
        os.close(read_fd)
        os.close(write_fd)


@live
def test_a_pipe_its_reader_closed_is_no_longer_readable() -> None:
    """The observer closes the control pipe at its end: poll then says POLLNVAL
    for it on every call, which must not read as "readable" forever (a spin)."""
    read_fd, write_fd = os.pipe()
    watch = linux.Watch(None, read_fd)
    try:
        os.close(write_fd)
        assert watch.wait(5.0) == {"readable"} and os.read(read_fd, 1) == b""
        os.close(read_fd)                                       # as Observer._told_to_stop does
        assert watch.wait(0.0) == set() and watch.wait(0.0) == set()
    finally:
        watch.close()
