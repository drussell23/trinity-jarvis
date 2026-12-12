"""MemoryGuard measures what a process holds, never its virtual size.

On 2026-11-08 the guard stopped a macOS kernel 43 s into boot for a
"1703594 MB" tree against a 12288 MB cap: on darwin and Linux psutil's
``memory_info()`` has no ``private`` field, and the fallback ``vms`` is the
virtual address size (an idle Python process on Apple silicon: rss 16 MB, vms
425,067 MB). The per-process rule now lives in one place,
``process_tree_probe.process_private_mb``, and every guard reading uses it.
"""
from __future__ import annotations

import os
from collections import namedtuple

import psutil
import pytest

from backend.core import memory_guard
from backend.core.ouroboros.governance import process_tree_probe as ptp

PosixInfo = namedtuple("PosixInfo", "rss vms")
WindowsInfo = namedtuple("WindowsInfo", "rss vms private")
MB = 1024 * 1024
HUGE_VIRTUAL = 425_067 * MB


def test_windows_private_commit_is_used_as_is(monkeypatch):
    monkeypatch.setattr(ptp, "_probe_pid_footprint_mb", lambda pid: pytest.fail("footprint probed on Windows"))
    assert ptp.process_private_mb(1, WindowsInfo(rss=100 * MB, vms=HUGE_VIRTUAL, private=300 * MB)) == 300


def test_virtual_size_never_counts_where_there_is_no_private_field(monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_PROBE_METRIC", "footprint")
    monkeypatch.setattr(ptp, "_probe_pid_footprint_mb", lambda pid: 42.0)
    assert ptp.process_private_mb(1, PosixInfo(rss=16 * MB, vms=HUGE_VIRTUAL)) == 42.0


def test_unprobeable_footprint_falls_back_to_rss_not_vms(monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_PROBE_METRIC", "footprint")
    monkeypatch.setattr(ptp, "_probe_pid_footprint_mb", lambda pid: None)
    assert ptp.process_private_mb(1, PosixInfo(rss=16 * MB, vms=HUGE_VIRTUAL)) == 16.0


def test_rss_metric_is_honoured(monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_PROBE_METRIC", "rss")
    monkeypatch.setattr(ptp, "_probe_pid_footprint_mb", lambda pid: pytest.fail("footprint probed under rss"))
    assert ptp.process_private_mb(1, PosixInfo(rss=16 * MB, vms=HUGE_VIRTUAL)) == 16.0


def test_every_guard_reading_goes_through_the_shared_rule(monkeypatch):
    seen = []

    def rule(pid, info):
        seen.append(pid)
        return 7.0

    monkeypatch.setattr(ptp, "process_private_mb", rule)
    me = os.getpid()
    pids, _rss, private = memory_guard._tree_memory(me, exclude=set())
    assert me in pids and private == 7.0 * len(pids)
    assert memory_guard._pids_private_mb({me}) == 7.0
    assert all(row["private_mb"] == 7 for row in memory_guard.top_consumers(3))
    assert me in seen


def test_this_processes_tree_reads_below_the_hosts_ram():
    """A real reading: whatever this host is, a process tree cannot hold more
    memory than the machine has -- the virtual-size sum broke exactly this."""
    _pids, _rss, private = memory_guard._tree_memory(os.getpid(), exclude=set())
    assert 0 < private < psutil.virtual_memory().total / MB
