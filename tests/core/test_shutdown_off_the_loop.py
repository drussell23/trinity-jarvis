"""A shutdown, and the look for leftover processes at start-up, never hold the event loop.

2026-12-06 and 2026-12-31: the loop was held 0.50 s and 0.59 s starting ``ipcs`` in the shutdown's own clean-up step
(loop-stalls.log). The step is gone: it ran ``ipcrm`` on every System V semaphore and shared memory of the user's, and
JARVIS makes none, so it could only remove other programs'. The same file read, wrote and started programs on the
loop in eight more places.

The programs here are stand-ins, and the only ones PATH leads to.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from pathlib import Path

import pytest

from backend.core import async_offload
from backend.core import coordinated_shutdown as cs
from backend.core.resilience.graceful_shutdown import reset_global_shutdown

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the stand-ins are shell scripts")
SLOW_S = 0.4


@pytest.fixture
def programs(tmp_path, monkeypatch):
    """A PATH with nothing but what the test puts there; each program notes how it was called."""
    folder, log = tmp_path / "bin", tmp_path / "calls"
    folder.mkdir()
    log.touch()

    def add(name: str, body: str, slow_s: float = 0.0) -> None:
        path = folder / name
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\n/bin/sleep {slow_s}\n{body}\n')
        path.chmod(0o755)
    monkeypatch.setenv("PATH", str(folder))
    monkeypatch.setenv("USER", "me")
    add.calls = lambda: log.read_text().split("\n")[:-1]
    return add


async def _with_heartbeat(work):
    """(what *work* returned, the longest the loop went without a turn)."""
    task, worst, last = asyncio.ensure_future(work), 0.0, time.monotonic()
    while not task.done():
        await asyncio.sleep(0.005)
        worst, last = max(worst, time.monotonic() - last), time.monotonic()
    return task.result(), worst


@pytest.fixture
def threads(monkeypatch):
    """The thread each piece of file work ran on."""
    seen = []

    def watch(owner, name):
        real = getattr(owner, name)

        def noted(*args, **kwargs):
            seen.append((name, threading.current_thread() is threading.main_thread()))
            return real(*args, **kwargs)
        monkeypatch.setattr(owner, name, noted)
    watch.seen = seen
    return watch


# -- the shutdown itself ----------------------------------------------------------------------------

def test_a_shutdown_removes_nothing_the_users_programs_share(programs, tmp_path):
    for name in ("ipcs", "ipcrm"):
        programs(name, 'echo "s 11 0x1 --ra------- me staff"')
    manager = cs.CoordinatedShutdownManager(state_dir=tmp_path / "state")
    try:
        done = asyncio.run(manager.initiate_shutdown(cs.ShutdownReason.USER_REQUEST))
    finally:
        reset_global_shutdown()
    assert isinstance(done, cs.ShutdownResult) and programs.calls() == []


# -- the state file -----------------------------------------------------------------------------------

def test_the_state_is_written_whole_off_the_loop(tmp_path, threads):
    manager = cs.CoordinatedShutdownManager(state_dir=tmp_path / "state")
    threads(os, "fsync")
    asyncio.run(manager._save_state())
    assert json.loads((tmp_path / "state" / "shutdown_state.json").read_text())["processes"] == []
    assert threads.seen == [("fsync", False)]
    assert [p.name for p in (tmp_path / "state").iterdir()] == ["shutdown_state.json"]


# -- the look for leftover processes -----------------------------------------------------------------

@pytest.fixture
def detector(tmp_path, monkeypatch):
    found = cs.OrphanProcessDetector(trinity_dir=tmp_path / "trinity")
    found._startup_time = 0.0
    for name in ("pids", "heartbeats"):
        (tmp_path / "trinity" / name).mkdir(parents=True)

    async def no_answer(component, pid):
        return False
    monkeypatch.setattr(found, "_http_health_check", no_answer)
    monkeypatch.setattr(cs, "_state_dirs", lambda: type("Dirs", (), {"data_dir": tmp_path / "none"})())
    return found


PS = """case "$*" in
aux) echo HEADER; echo "me 4001 0 0 0 0 ?? S 1:00 0:00 python PATTERN --x"; echo "me 4002 0 0 0 0 ?? S 1:00 0:00 vim notes"; echo short;;
*lstart=*) echo "Thu Jan  1 10:00:00 2026";;
*) echo "python PATTERN --x";;
esac"""


def test_looking_through_the_processes_lets_the_loop_run(programs, detector):
    pattern = detector.COMPONENT_PATTERNS["jarvis_body"][0]
    programs("ps", PS.replace("PATTERN", pattern), SLOW_S)
    _, held = asyncio.run(_with_heartbeat(detector._check_process_patterns()))
    (one,) = detector._detected_orphans
    assert (one.pid, one.component_type, one.reason) == (4001, "jarvis_body", "no_valid_heartbeat")
    assert one.started_at == time.mktime((2026, 1, 1, 10, 0, 0, 0, 0, -1)) and pattern in one.cmdline
    assert held < SLOW_S / 2, f"the loop was held for {held:.2f} s"


def test_a_process_list_that_fails_finds_nothing(programs, detector):
    listed = PS.replace("PATTERN", detector.COMPONENT_PATTERNS["jarvis_body"][0])
    programs("ps", listed + '\n[ "$1" != aux ]')                              # only the list itself fails
    asyncio.run(detector._check_process_patterns())
    assert detector._detected_orphans == []


def test_stale_pid_files_go_and_a_live_ones_stays(programs, detector, threads, monkeypatch):
    pids = detector.trinity_dir / "pids"
    for name, text in {"dead": "1", "reused": "2", "ours": "3", "broken": "x"}.items():
        (pids / f"{name}.pid").write_text(text)
    monkeypatch.setattr(detector, "_process_exists", lambda pid: pid != 1)
    pattern = detector.COMPONENT_PATTERNS["jarvis_body"][0]
    monkeypatch.setattr(detector, "_get_process_cmdline", lambda pid: pattern if pid == 3 else "vim")
    threads(Path, "read_text")
    asyncio.run(detector._check_stale_pid_files())
    assert sorted(p.stem for p in pids.iterdir()) == ["broken", "ours"]
    assert len(threads.seen) == 4 and not any(on_loop for _, on_loop in threads.seen)


def test_an_old_heartbeat_is_judged_off_the_loop(programs, detector, threads, monkeypatch):
    beats = detector.trinity_dir / "heartbeats"
    (beats / "jarvis_body.json").write_text(json.dumps({"pid": 4001, "timestamp": 5}))
    (beats / "gone.json").write_text(json.dumps({"pid": 1, "timestamp": 5}))
    (beats / "torn.json").write_text("{")
    (beats / "list.json").write_text("[]")
    monkeypatch.setattr(detector, "_process_exists", lambda pid: pid != 1)
    monkeypatch.setattr(cs.psutil, "Process", lambda pid: type("P", (), {"create_time": lambda self: 0.0})())
    programs("ps", "echo python", SLOW_S)
    threads(json, "load")
    _, held = asyncio.run(_with_heartbeat(detector._check_stale_heartbeats()))
    (one,) = detector._detected_orphans
    assert (one.pid, one.component_type, one.cmdline) == (4001, "jarvis-body", "python")
    assert sorted(p.stem for p in beats.iterdir()) == ["jarvis_body", "list", "torn"]
    assert len(threads.seen) == 4 and not any(on_loop for _, on_loop in threads.seen)
    assert held < SLOW_S / 2


@pytest.mark.parametrize("row, valid", [
    ({"pid": 7, "ago": 10}, True), ({"pid": 8, "ago": 10}, False), ({"pid": 7, "ago": 400}, False), (None, False)])
def test_a_heartbeat_counts_when_it_is_this_process_and_recent(detector, threads, row, valid):
    beat = detector.trinity_dir / "heartbeats" / "jarvis_body.json"
    beat.write_text("{" if row is None else json.dumps({"pid": row["pid"], "timestamp": time.time() - row["ago"]}))
    threads(json, "load")
    assert asyncio.run(detector._has_valid_heartbeat("jarvis_body", 7)) is valid
    assert [on_loop for _, on_loop in threads.seen] == [False]


def test_the_work_is_still_done_when_the_workers_are_gone(tmp_path, monkeypatch):
    """Late in an exit the pool refuses work: it is then done where it was asked, as before."""
    monkeypatch.setattr(async_offload, "_get_pool", lambda kind: None)
    manager = cs.CoordinatedShutdownManager(state_dir=tmp_path / "state")
    asyncio.run(manager._save_state())
    assert (tmp_path / "state" / "shutdown_state.json").exists()
