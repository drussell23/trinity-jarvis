"""The Ghost Display's external commands are bounded -- and a hung one is KILLED.

2026-11-10: with BetterDisplay 5 and its command-line integration off, every
CLI command fell through to "proceeding with app launch": the binary became
another app instance and never returned. Every call in the manager used
``wait_for(proc.communicate(), timeout)`` and walked away from the timed-out
child without killing it, so each unanswered probe left one more BetterDisplay
running. Now every call goes through ``bounded_subprocess.run_bounded`` (own
process group, whole group killed), under a breaker keyed by role: hung READS
stop being retried, and never stop a repair ACTION.
"""
from __future__ import annotations

import asyncio
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from backend.core import bounded_subprocess as bs
from backend.system.phantom_hardware_manager import PhantomHardwareManager

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")


@pytest.fixture(autouse=True)
def _fresh_breakers(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_SUBPROC_BREAKER_TRIPS", "2")
    monkeypatch.setattr(bs, "breaker_ledger_path", lambda: tmp_path / "breakers.json")
    bs.reset_for_tests()
    yield
    bs.reset_for_tests()


def _fake_cli(tmp_path: Path, hang_on: str) -> Path:
    """A stand-in `betterdisplaycli`: answers `help`; for *hang_on* it does
    what BetterDisplay 5 does with integration off -- starts an app-like
    child that outlives its parent's patience -- and records the child."""
    cli = tmp_path / "betterdisplaycli"
    marker = tmp_path / "child.pid"
    cli.write_text(f"""#!/bin/sh
case "$1" in
  help) echo "BetterDisplay Version 5.2.1 Build 1 - Integration Help"; exit 0;;
  {hang_on}) sleep 300 & echo $! > "{marker}"; wait;;
  *) echo "ok $*"; exit 0;;
esac
""")
    cli.chmod(cli.stat().st_mode | stat.S_IEXEC)
    return cli


def _manager(cli: Path) -> PhantomHardwareManager:
    mgr = PhantomHardwareManager.__new__(PhantomHardwareManager)
    mgr._cached_cli_path = str(cli)
    mgr._cli_search_paths = [str(cli)]
    mgr._cli_ready = True      # BetterDisplay is answering: what is tested here is the call itself

    async def running() -> bool:
        return True            # ...and running: a call that hangs is the CLI's own hang (the breaker's case)
    mgr._check_app_running_async = running
    return mgr


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


async def test_a_hung_cli_call_is_killed_with_what_it_started(tmp_path):
    cli = _fake_cli(tmp_path, hang_on="get")
    mgr = _manager(cli)
    t0 = time.monotonic()
    with pytest.raises(asyncio.TimeoutError, match="gave no answer"):
        await mgr._exec(str(cli), "get", "-identifiers", timeout=1.0)
    assert time.monotonic() - t0 < 6
    child = int((tmp_path / "child.pid").read_text())
    for _ in range(50):
        if not _alive(child):
            break
        await asyncio.sleep(0.05)
    assert not _alive(child), "the app-like child outlived the timeout: it would pile up"


async def test_answers_come_back_as_completed_processes(tmp_path):
    cli = _fake_cli(tmp_path, hang_on="never")
    mgr = _manager(cli)
    done = await mgr._exec(str(cli), "help", timeout=5.0)
    assert done.returncode == 0 and done.stdout.startswith(b"BetterDisplay Version 5.2.1")


async def test_hung_reads_stop_being_retried_but_never_block_a_repair(tmp_path):
    cli = _fake_cli(tmp_path, hang_on="get")
    mgr = _manager(cli)
    for _ in range(2):                                     # JARVIS_SUBPROC_BREAKER_TRIPS
        with pytest.raises(asyncio.TimeoutError):
            await mgr._exec(str(cli), "get", "-identifiers", timeout=0.5)
    (tmp_path / "child.pid").unlink()
    t0 = time.monotonic()
    with pytest.raises(asyncio.TimeoutError):              # refused outright: nothing is started
        await mgr._exec(str(cli), "get", "-identifiers", timeout=5.0)
    assert time.monotonic() - t0 < 1.0 and not (tmp_path / "child.pid").exists()
    assert bs.breaker_open([str(cli)], key="ghost-display:betterdisplaycli:read")
    done = await mgr._exec(str(cli), "create", "-type=VirtualScreen", timeout=5.0)
    assert done.returncode == 0 and b"ok create" in done.stdout      # the action has its own breaker


def test_reads_and_actions_have_their_own_breakers(tmp_path):
    cli = _fake_cli(tmp_path, hang_on="never")
    mgr = _manager(cli)
    key = lambda *argv: mgr._breaker_key(tuple(argv))  # noqa: E731
    assert key(str(cli), "get", "-identifiers") == "ghost-display:betterdisplaycli:read"
    assert key(str(cli), "help") == "ghost-display:betterdisplaycli:read"
    for op in ("create", "set", "discard", "toggle"):
        assert key(str(cli), op) == "ghost-display:betterdisplaycli:act"
    assert key("open", "-a", "/Applications/BetterDisplay.app") == "ghost-display:open:act"
    assert key("pgrep", "-x", "BetterDisplay") == "ghost-display:pgrep:read"
    bare = PhantomHardwareManager.__new__(PhantomHardwareManager)       # no __init__: never raises
    assert bare._breaker_key(("betterdisplaycli", "get")).startswith("ghost-display:betterdisplaycli:")


def test_run_bounded_takes_an_explicit_breaker_key():
    for _ in range(2):
        assert bs.run_bounded(["sleep", "5"], timeout=0.2, key="probe:sleep") is None
    assert bs.breaker_open(["sleep"], key="probe:sleep")
    assert not bs.breaker_open(["sleep"])                  # the binary's own breaker is untouched
    assert bs.run_bounded(["true"], timeout=5.0, key="other:true").returncode == 0


def test_no_ghost_display_call_waits_on_an_unkilled_child():
    src = (Path(__file__).resolve().parents[3] / "backend/system/phantom_hardware_manager.py").read_text()
    assert "create_subprocess_exec" not in src
