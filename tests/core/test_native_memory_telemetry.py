"""macOS memory readings come from the kernel and never fork."""
from __future__ import annotations

import ast
import asyncio
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core import native_memory_telemetry as T

_REPO = Path(__file__).resolve().parents[2]
_darwin_only = pytest.mark.skipif(sys.platform != "darwin", reason="macOS kernel reading")


def _kernel(monkeypatch, free_pct, level):
    values = {T._FREE_PCT_SYSCTL: free_pct, T._PRESSURE_SYSCTL: level}
    monkeypatch.setattr(T, "_sysctl_int", values.get)


@pytest.mark.parametrize("free_pct,level,expected", [
    (46, 2, "normal"),   # the kernel's own warn at 46% free is not distress
    (24, 1, "warn"),
    (9, 1, "critical"),
    (46, 4, "critical"),
    (None, 4, "critical"),
    (None, 1, None),
    (None, None, None),
])
def test_pressure_level(monkeypatch, free_pct, level, expected):
    _kernel(monkeypatch, free_pct, level)
    assert T.macos_pressure_level() == expected


def test_thresholds_come_from_the_environment(monkeypatch):
    _kernel(monkeypatch, 40, 1)
    monkeypatch.setenv("JARVIS_MACOS_PRESSURE_WARN_FREE_PCT", "50")
    assert T.macos_pressure_level() == "warn"
    monkeypatch.setenv("JARVIS_MACOS_PRESSURE_CRITICAL_FREE_PCT", "45")
    assert T.macos_pressure_level() == "critical"
    monkeypatch.setenv("JARVIS_MACOS_PRESSURE_CRITICAL_FREE_PCT", "not a number")
    assert T.macos_pressure_level() == "warn"


@pytest.mark.parametrize("value", [-1, 101])
def test_out_of_range_free_pct_is_unreadable(monkeypatch, value):
    _kernel(monkeypatch, value, 1)
    assert T.macos_free_pct() is None


def test_other_platforms_read_nothing(monkeypatch):
    monkeypatch.setattr(T.sys, "platform", "linux")
    assert T._sysctl_int(T._FREE_PCT_SYSCTL) is None
    assert T.macos_pressure_level() is None
    assert T.macos_page_counts() is None


def test_page_counts_survive_psutil_failing(monkeypatch):
    monkeypatch.setattr(T.sys, "platform", "darwin")
    psutil = pytest.importorskip("psutil")

    def boom():
        raise OSError("sandboxed")

    monkeypatch.setattr(psutil, "swap_memory", boom)
    assert T.macos_page_counts() is None


@_darwin_only
@pytest.mark.skipif(shutil.which("memory_pressure") is None, reason="no command to compare")
def test_kernel_readings_match_the_commands_they_replace():
    pytest.importorskip("psutil")
    out = subprocess.run(["memory_pressure"], capture_output=True, text=True).stdout
    command_pct = int(re.search(r"percentage: (\d+)%", out).group(1))
    assert abs(T.macos_free_pct() - command_pct) <= 2  # memory moves between reads
    command_in = int(re.search(r"Pageins: (\d+)", out).group(1))
    assert abs(T.macos_page_counts()[0] - command_in) <= 100_000


@pytest.mark.parametrize("relpath", [
    "backend/core/native_memory_telemetry.py",
    "backend/core/memory_quantizer.py",
    "backend/core/platform_memory_monitor.py",
])
def test_no_subprocess_in_memory_telemetry(relpath):
    tree = ast.parse((_REPO / relpath).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all("subprocess" not in a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert "subprocess" not in (node.module or "")
        elif isinstance(node, ast.Attribute):
            assert "subprocess" not in node.attr


def _quantizer():
    from backend.core.memory_quantizer import MemoryPressure, MemoryQuantizer

    q = MemoryQuantizer.__new__(MemoryQuantizer)
    q._last_pageins = None
    q._last_pagein_time = 0.0
    q._fallback_pressure_from_cached_metrics = lambda: "fallback"
    return q, MemoryPressure


def test_quantizer_maps_each_level_and_falls_back(monkeypatch):
    import backend.core.memory_quantizer as MQ

    q, MP = _quantizer()
    for level, want in (("critical", MP.CRITICAL), ("warn", MP.WARN), ("normal", MP.NORMAL), (None, "fallback")):
        monkeypatch.setattr(MQ, "macos_pressure_level", lambda value=level: value)
        assert q._get_memory_pressure() == want
        assert asyncio.run(q._get_memory_pressure_async()) == want


def test_quantizer_pagein_rate(monkeypatch):
    import backend.core.memory_quantizer as MQ

    q, _ = _quantizer()
    clock = SimpleNamespace(now=1000.0)
    monkeypatch.setattr(MQ.time, "time", lambda: clock.now)
    monkeypatch.setattr(MQ, "macos_page_counts", lambda: (500, 0))
    assert asyncio.run(q._get_pagein_rate_async()) == 0.0  # baseline
    clock.now += 2
    monkeypatch.setattr(MQ, "macos_page_counts", lambda: (700, 0))
    assert asyncio.run(q._get_pagein_rate_async()) == 100.0
    clock.now += 1
    monkeypatch.setattr(MQ, "macos_page_counts", lambda: None)
    assert asyncio.run(q._get_pagein_rate_async()) == 0.0
    clock.now += 1
    monkeypatch.setattr(MQ, "macos_page_counts", lambda: (100, 0))  # counter reset
    assert asyncio.run(q._get_pagein_rate_async()) == 0.0


def test_monitor_reports_unknown_without_a_reading(monkeypatch):
    import backend.core.platform_memory_monitor as PM

    monitor = PM.PlatformMemoryMonitor.__new__(PM.PlatformMemoryMonitor)
    monkeypatch.setattr(PM, "macos_pressure_level", lambda: None)
    monkeypatch.setattr(PM, "macos_page_counts", lambda: None)
    assert asyncio.run(monitor._get_macos_memory_pressure()) == "unknown"
    assert asyncio.run(monitor._get_macos_page_outs()) == 0
