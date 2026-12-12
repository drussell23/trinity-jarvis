"""The kernel never spawns a process on the event-loop thread.

Measured 2026-11-10 (~/Library/Logs/JARVIS/loop-stalls.log, 30 dumps in 14
minutes): 24 were the loop inside ``subprocess._execute_child`` or a
``subprocess.run`` -- monitor polls, on a cadence. Most of those callers were
already "async": ``asyncio.create_subprocess_exec`` awaits the child's output
but creates the child with Popen ON the loop thread, and Popen does not return
until the forked child reaches ``exec``. Forking a >1 GB kernel takes
0.5-1.0 s each time.
"""
from __future__ import annotations

import ast
import asyncio
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parents[2]

from backend.core import bounded_subprocess as bs  # noqa: E402

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")


@pytest.fixture(autouse=True)
def _fresh_breakers(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_SUBPROC_BREAKER_LEDGER", str(tmp_path / "breakers.json"))
    bs.reset_for_tests()
    yield
    bs.reset_for_tests()


async def _worst_loop_gap(until: "asyncio.Future", tick: float = 0.01) -> float:
    worst, last = 0.0, time.monotonic()
    while not until.done():
        await asyncio.sleep(tick)
        now = time.monotonic()
        worst, last = max(worst, now - last), now
    return worst


def _slow_spawn(monkeypatch, seconds: float, seen: list):
    """Popen that takes *seconds* to return, as a fork of a large process does.
    The stand-in is ``subprocess.Popen``, so the seam is pinned to the spawner
    that calls it (``thread``); the native spawner, which forks nothing, is
    tested in tests/core/test_native_spawn.py."""
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"prefer": "thread"} if name == "spawn" else {})
    real = subprocess.Popen

    def popen(*args, **kwargs):
        seen.append(threading.current_thread())
        time.sleep(seconds)
        return real(*args, **kwargs)
    monkeypatch.setattr(bs.subprocess, "Popen", popen)


# -- the seam ---------------------------------------------------------------------------

async def test_the_process_is_spawned_off_the_loop_thread(monkeypatch):
    seen: list = []
    _slow_spawn(monkeypatch, 0.4, seen)
    call = asyncio.ensure_future(bs.run_bounded_async(["/bin/echo", "hi"], timeout=5))
    gap = await _worst_loop_gap(call)
    done = await call
    assert done is not None and done.returncode == 0 and done.stdout.strip() == b"hi"
    assert seen and seen[0] is not threading.main_thread()
    assert gap < 0.2, f"the loop was held for {gap:.2f}s while a process was being created"


async def test_no_answer_is_none_and_the_loop_is_not_held():
    t0 = time.monotonic()
    call = asyncio.ensure_future(bs.run_bounded_async(["/bin/sleep", "30"], timeout=0.3, key="test:sleep"))
    gap = await _worst_loop_gap(call)
    assert await call is None and time.monotonic() - t0 < 5 and gap < 0.2


async def test_a_binary_that_does_not_exist_is_none_never_an_exception():
    assert await bs.run_bounded_async(["/no/such/binary"], timeout=1) is None


# -- the system event monitor's six polls -------------------------------------------------

def _monitor(tool="/bin/echo", timeout=2.0):
    from backend.macos_helper.system_event_monitor import SystemEventMonitor

    m = SystemEventMonitor.__new__(SystemEventMonitor)           # no kernel wiring needed
    m.config = SimpleNamespace(subprocess_timeout_seconds=timeout)

    async def resolve(name):
        return tool
    m._resolve_tool = resolve
    m._end_loop_without = lambda name: None
    return m


async def test_the_event_monitor_spawns_off_the_loop(monkeypatch):
    seen: list = []
    _slow_spawn(monkeypatch, 0.4, seen)
    call = asyncio.ensure_future(_monitor()._run_subprocess("echo", "front"))
    gap = await _worst_loop_gap(call)
    assert await call == (0, b"front\n", b"")
    assert seen[0] is not threading.main_thread() and gap < 0.2


async def test_the_event_monitor_still_times_out_and_still_reports_a_missing_tool():
    from backend.macos_helper.system_event_monitor import ToolUnavailable

    with pytest.raises(asyncio.TimeoutError):
        await _monitor(tool="/bin/sleep", timeout=0.2)._run_subprocess("sleep", "30")
    with pytest.raises(ToolUnavailable):
        await _monitor(tool=None)._run_subprocess("osascript", "-e", "1")


async def test_one_monitors_hung_probe_does_not_refuse_another_subsystems_binary(monkeypatch):
    monkeypatch.setenv("JARVIS_SUBPROC_BREAKER_TRIPS", "1")
    with pytest.raises(asyncio.TimeoutError):
        await _monitor(tool="/bin/sleep", timeout=0.2)._run_subprocess("sleep", "30")
    assert bs.breaker_open(["/bin/sleep"], key="system_event_monitor:sleep")
    assert not bs.breaker_open(["/bin/sleep"])                  # the binary's own breaker is untouched


# -- the converted call sites stay converted ------------------------------------------------

def _function(path: str, name: str) -> ast.AST:
    tree = ast.parse((REPO / path).read_text())
    return next(n for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def _calls(node: ast.AST) -> set:
    return {ast.unparse(c.func) for c in ast.walk(node) if isinstance(c, ast.Call)}


LOOP_SPAWNS = {"asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell",
               "subprocess.run", "subprocess.Popen", "subprocess.check_output", "subprocess.call"}


@pytest.mark.parametrize("path, name", [
    ("backend/macos_helper/system_event_monitor.py", "_run_subprocess"),
    ("backend/macos_helper/notification_monitor.py", "_get_notification_center_items"),
    ("backend/intelligence/yabai_spatial_intelligence.py", "_query_spaces"),
    ("backend/core/supervisor/unified_voice_orchestrator.py", "safe_say"),
    # (multi_space_window_detector._estimate_window_space is deleted: it
    # placed windows on Spaces by position and app type, 2026-11-15.) The
    # navigator's read of the Space in view asks yabai's socket, no process.
    ("backend/vision/yabai_space_detector.py", "_get_active_space_index_async"),
    # The boot of 2026-11-16: the loop held 0.89 s inside the Docker health
    # check's fork; the memory reading forked vm_stat and sysctl on every call.
    ("backend/core/container_runtime.py", "daemon_responsive"),
    ("backend/core/resilience/startup.py", "check_docker"),
    ("backend/core/resilience/startup.py", "recover_docker"),
    ("backend/core/resilience/startup.py", "recover_ollama"),
    ("backend/core/memory_aware_startup.py", "get_memory_status"),
    # 2026-11-25 13:18: the vision loop's frame server forked on the loop
    # (0.51 s). The frame server is gone (Ferrari PR2-3); its successor on the
    # vision-start path starts the in-process stream through its one owner.
    ("backend/vision/lean_loop.py", "_start_stream_and_read"),
    ("backend/vision/vision_activator.py", "ensure_vision"),
])
def test_these_coroutines_create_no_process_on_the_loop(path, name):
    assert _calls(_function(path, name)) & LOOP_SPAWNS == set()


def test_the_workspace_scan_and_the_ghost_display_queries_run_on_a_worker_thread():
    scan = ast.unparse(_function("backend/vision/multi_space_monitor.py", "_check_workspace_changes"))
    assert "await asyncio.to_thread(detector.get_all_windows_across_spaces)" in scan
    tree = ast.parse((REPO / "backend/vision/yabai_space_detector.py").read_text())
    awaited = [ast.unparse(n) for n in ast.walk(tree) if isinstance(n, ast.Await)]
    assert any("asyncio.to_thread(yabai_detector.enumerate_all_spaces" in a for a in awaited)


def test_the_notification_probe_has_a_ceiling(monkeypatch):
    from backend.macos_helper.notification_monitor import NotificationMonitorConfig

    monkeypatch.delenv("JARVIS_NOTIFICATION_PROBE_TIMEOUT_S", raising=False)
    assert NotificationMonitorConfig().probe_timeout_seconds == 5.0
    monkeypatch.setenv("JARVIS_NOTIFICATION_PROBE_TIMEOUT_S", "1.5")
    assert NotificationMonitorConfig().probe_timeout_seconds == 1.5


# -- a narrow question gets a narrow answer ---------------------------------------------------

def test_asking_about_the_gpu_checks_torch_and_nothing_else():
    """``is_mps_available()`` asked for the full capability listing, which
    imports every known optional package: spaCy, on the event loop, 5.63 s."""
    from backend.core.optional_dependencies import OptionalDependencyManager

    manager = OptionalDependencyManager.__new__(OptionalDependencyManager)
    manager._acceleration_cache = None
    manager._capabilities_cache = None
    checked = []
    manager.check_dependency = lambda name, *a, **k: (checked.append(name), False)[1]
    accel = manager.get_acceleration()
    assert checked == ["torch"]
    assert set(accel) == {"ml_available", "gpu_available", "mps_available", "cuda_available", "apple_silicon"}
    assert manager.get_acceleration() is accel and checked == ["torch"]          # cached


def test_the_gpu_helpers_ask_the_narrow_question():
    for name in ("is_gpu_available", "is_mps_available", "is_cuda_available"):
        body = ast.unparse(_function("backend/core/optional_dependencies.py", name))
        assert "get_acceleration()" in body and "get_capabilities" not in body
    listing = ast.unparse(_function("backend/core/optional_dependencies.py", "get_capabilities"))
    assert "**self.get_acceleration()" in listing                                # one definition of the facts
