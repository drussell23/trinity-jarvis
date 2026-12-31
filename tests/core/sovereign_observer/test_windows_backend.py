"""The Windows backend: its conversions (every OS), its structures against
the SDK's sizes and its live readings (Windows only: off Windows ``wintypes``
DWORD is a C long, 8 bytes on macOS and Linux, so sizes there mean nothing)."""
from __future__ import annotations

import ctypes
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from backend.core.sovereign_observer import platform_backend, windows

on_windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows's own ABI and readings")


def test_filetimes_are_converted_to_the_units_the_observer_keeps() -> None:
    assert windows.filetime_ns(15) == 1500                                  # 100 ns units
    assert windows.filetime_epoch_us(116444736000000000) == 0               # 1970-01-01 in FILETIME
    assert windows.filetime_epoch_us(116444736000000000 + 10 * 1_000_000) == 1_000_000


def test_a_command_line_ends_at_its_first_null() -> None:
    """One process with a null inside its command line ended the whole process reading."""
    assert windows.as_c_string("a.exe -x\0rest") == "a.exe -x"
    assert windows.as_c_string("a.exe") == "a.exe" and windows.as_c_string("\0") == ""


@on_windows
def test_every_running_process_can_be_asked_everything() -> None:
    for pid in windows.all_pids():
        windows.info(pid), windows.argv(pid), windows.usage(pid), windows.exe_path(pid), windows.threads(pid)


@on_windows
def test_a_command_line_with_a_null_or_nothing_is_split_not_refused() -> None:
    assert windows._split('"a b.exe" -x\0rest') == ["a b.exe", "-x"]
    assert windows._split("\0rest") == [] and windows._split("") == []


def test_system_kernel_time_has_its_idle_taken_out() -> None:
    assert windows.system_ticks(idle=70, kernel=100, user=40) == {"user": 40, "system": 30, "idle": 70}


def test_every_page_file_in_the_chain_is_counted() -> None:
    entry = windows._SYSTEM_PAGEFILE_INFORMATION
    size = ctypes.sizeof(entry)
    first, second = entry(NextEntryOffset=size, TotalSize=100, TotalInUse=30), entry(TotalSize=50, TotalInUse=5)
    assert windows.pagefile_pages(bytes(first) + bytes(second)) == {"total": 150, "used": 35}
    assert windows.pagefile_pages(b"") == {"total": 0, "used": 0}


def test_windows_is_a_registered_backend() -> None:
    assert platform_backend.BACKENDS["win32"] == "windows"
    assert windows.NAME == "windows" and not hasattr(windows, "gpu_memory")


@on_windows
@pytest.mark.parametrize("structure, size", [
    ("_PROCESSENTRY32W", 568), ("_THREADENTRY32", 28), ("_PROCESS_MEMORY_COUNTERS_EX", 80),
    ("_IO_COUNTERS", 48), ("_MEMORYSTATUSEX", 64), ("_PERFORMANCE_INFORMATION", 104),
    ("_SYSTEM_PAGEFILE_INFORMATION", 32), ("_SYSTEM_POWER_STATUS", 12), ("_PDH_RAW_COUNTER", 40)])
def test_structures_are_the_sdks_size_on_64_bit_windows(structure, size) -> None:
    assert ctypes.sizeof(getattr(windows, structure)) == size


def test_windows_says_its_compressed_memory_is_not_read(monkeypatch) -> None:
    calls = SimpleNamespace(GlobalMemoryStatusEx=lambda status: 1, GetPerformanceInfo=lambda perf, size: 1)
    monkeypatch.setattr(windows, "_lib", lambda name: calls)
    monkeypatch.setattr(windows, "_pagefile", lambda: {"total": 0, "used": 0})
    monkeypatch.setattr(windows, "_paging_counters", lambda: {"pageins": None, "pageouts": None})
    found = windows.memory()
    assert "compressor_mb" in found and found["compressor_mb"] is None


@on_windows
def test_this_process_is_read_without_a_child() -> None:
    me = os.getpid()
    assert me in windows.all_pids() and windows.info(me).ppid == os.getppid()
    assert os.path.samefile(windows.exe_path(me), sys.executable)
    assert windows.argv(me)[0].lower().endswith("python.exe") or windows.argv(me)
    used = windows.usage(me)
    assert used.footprint > 0 and used.resident > 0 and used.pageins is None
    assert windows.threads(me) and any(p.lower().endswith(".dll") for p in windows.mapped_files(me, 512))
    found = windows.memory()
    assert found["available_mb"] > 0 and found["total_mb"] >= found["available_mb"]
    assert set(found["counters"]) == {"pageins", "pageouts", "swapins", "swapouts"}
    assert windows.boot_session().startswith("windows-boot-") and sum(windows.cpu_ticks().values()) > 0


@on_windows
def test_the_watch_wakes_for_the_kernels_exit_and_the_pipe() -> None:
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    read_fd, write_fd = os.pipe()
    watch = windows.Watch(child.pid, read_fd)
    try:
        assert watch.wait(0.0) == set()
        os.write(write_fd, b"MARK x 1\n")
        assert watch.wait(5.0) == {"readable"} and watch.read(4096) == b"MARK x 1\n"
        assert watch.wait(0.0) == set()                                     # read: no longer readable
        assert child.stdin is not None
        child.stdin.close()
        child.wait(10)
        assert watch.wait(5.0) == {"exit"}
    finally:
        watch.close()
        os.close(write_fd)
