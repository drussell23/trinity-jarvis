"""A monitor loop whose tool is absent ends; it does not wedge the loop forever.

2026-10-14 20:57 stall dumps: the window poller of backend/macos_helper ran
on Windows and spawned `osascript` -- which does not exist there -- on every
poll: a PATH search and a failed CreateProcess on the event loop each time
(0.5 s stalls), the failure logged at DEBUG and retried forever.
"""
from __future__ import annotations

import asyncio
import logging

import subprocess

import pytest

from backend.core import bounded_subprocess
from backend.macos_helper import system_event_monitor as sem


def _monitor(monkeypatch, present=()):
    monitor = sem.SystemEventMonitor()
    lookups = []

    def which(name):
        lookups.append(name)
        return f"/usr/bin/{name}" if name in present else None
    monkeypatch.setattr(sem.shutil, "which", which)
    return monitor, lookups


def test_a_polling_loop_without_its_tool_ends_once_with_one_line(monkeypatch, caplog):
    monitor, lookups = _monitor(monkeypatch)
    monitor._running = True
    spawned = []
    # The monitor spawns through the bounded seam (off the event loop).

    async def record(cmd, **k):
        spawned.append(cmd)
    monkeypatch.setattr(bounded_subprocess, "run_bounded_async", record)
    monitor.config.window_poll_interval_ms = 1

    async def go():
        task = monitor._create_monitoring_loop(monitor._window_monitoring_loop(), "window_monitor")
        await asyncio.wait_for(task, 2)
        return task

    with caplog.at_level(logging.INFO, logger=sem.logger.name):
        task = asyncio.run(go())
    assert task.done() and spawned == [] and lookups == ["osascript"]
    said = [r.getMessage() for r in caplog.records if "not available on this host" in r.getMessage()]
    assert said == ["[SystemEventMonitor] window_monitor stopped: `osascript` is not available on this host"]


def test_a_one_off_probe_without_its_tool_only_gets_the_error(monkeypatch):
    monitor, _ = _monitor(monkeypatch)

    async def probe():
        with pytest.raises(sem.ToolUnavailable):
            await monitor._run_subprocess("yabai", "-v")
        return asyncio.current_task().cancelled()
    assert asyncio.run(probe()) is False                 # the warmup task carries on


def test_a_tool_is_looked_up_once(monkeypatch):
    monitor, lookups = _monitor(monkeypatch, present=("ioreg",))

    spawned = []

    async def spawn(cmd, **k):
        spawned.append(cmd[0])
        return subprocess.CompletedProcess(cmd, 0, b"", b"")
    monkeypatch.setattr(bounded_subprocess, "run_bounded_async", spawn)

    async def go():
        for _ in range(3):
            await monitor._run_subprocess("ioreg", "-c", "IOHIDSystem")
    asyncio.run(go())
    assert lookups == ["ioreg"] and spawned == ["/usr/bin/ioreg"] * 3


# -- yabai is probed only where it is the declared space backend ------------
# supervisor-20261015-085516.log 08:56:51: "Yabai check failed:
# /opt/homebrew/bin/yabai" at WARNING on Windows, where spaces come from the
# Windows agent and yabai cannot exist.

def test_yabai_not_probed_where_it_is_not_the_space_backend(monkeypatch, caplog):
    monitor, lookups = _monitor(monkeypatch, present=("yabai",))
    monkeypatch.setenv("JARVIS_SPACE_BACKEND", "windows_agent")
    with caplog.at_level(logging.DEBUG, logger=sem.logger.name):
        asyncio.run(monitor._check_yabai())
    assert monitor._yabai_available is False
    assert lookups == []
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_yabai_absent_on_a_yabai_host_is_read_from_the_one_status_and_said_there(monkeypatch, caplog):
    """The monitor follows yabai_service's status ("available" = its socket
    answers; `yabai -v` only proved it installed); the state is said once by
    yabai_service's watch, never again here."""
    monitor, lookups = _monitor(monkeypatch)
    monkeypatch.setenv("JARVIS_SPACE_BACKEND", "yabai")
    caplog.clear()
    with caplog.at_level(logging.DEBUG, logger=sem.logger.name):
        asyncio.run(monitor._check_yabai())
    assert monitor._yabai_available is False and "yabai" not in lookups      # no `yabai -v` process
    assert [r.getMessage() for r in caplog.records
            if r.name == sem.logger.name and r.levelno >= logging.INFO] == []
