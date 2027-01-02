"""Waiting for a process to end can be given up on every system, and never holds the shutdown.

2026-12-31: ``test_burst_gate`` and ``test_ov_sibling`` froze on Linux, on main too. With no kqueue the wait sat in
a worker of the loop's own pool, in ``psutil``, until the process ended; a cancellation never reached it, and
``asyncio.run`` waits for that pool. O+V waits for its kernel this way, so its shutdown could hang the same way.
"""
from __future__ import annotations

import asyncio
import errno
import os
import subprocess
import sys
import threading
import time
import types
from pathlib import Path
from typing import Any

import pytest

from backend.core import process_exit
from tests.core.test_ov_lifecycle import sleeping

ROOT = Path(process_exit.__file__).parents[2]                              # the code under test, wherever it is

GIVEN_UP = """
import asyncio, os, types
from backend.core import process_exit
{route}
async def go():
    waiting = asyncio.ensure_future(process_exit.exited(os.getpid()))
    await asyncio.sleep(0.2)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)
    print("given up", waiting.cancelled(), flush=True)
asyncio.run(go())
print("loop ended", flush=True)
"""
NO_NOTICE = "process_exit.select = types.SimpleNamespace(); process_exit.os = types.SimpleNamespace(close=os.close)"


@pytest.fixture
def no_notice(monkeypatch):
    """A system that does not tell when a process ends (Windows, an old Linux): this module's view only."""
    monkeypatch.setattr(process_exit, "select", types.SimpleNamespace())
    monkeypatch.setattr(process_exit, "os", types.SimpleNamespace(close=os.close), raising=False)


@pytest.fixture
def pidfd(monkeypatch):
    """Linux's notice, made of a pipe: readable once the process has ended. What it opened, and closed."""
    seen = types.SimpleNamespace(opened=[], closed=[])

    def pidfd_open(pid: int) -> int:
        reads, writes = os.pipe()
        seen.opened.append(reads)

        def until_ended() -> None:
            import psutil
            while psutil.pid_exists(pid) and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE:
                time.sleep(0.01)
            os.close(writes)
        threading.Thread(target=until_ended, daemon=True).start()
        return reads

    def close(fd: int) -> None:
        seen.closed.append(fd)
        os.close(fd)
    monkeypatch.setattr(process_exit, "select", types.SimpleNamespace())
    monkeypatch.setattr(process_exit, "os", types.SimpleNamespace(pidfd_open=pidfd_open, close=close), raising=False)
    return seen


@pytest.mark.parametrize("route", ["", NO_NOTICE], ids=["as this system is", "with no notice"])
def test_a_wait_given_up_holds_neither_the_loop_nor_the_process(route):
    """Its subject is the waiting process itself, as O+V waits for a kernel that outlives it."""
    done = subprocess.run([sys.executable, "-c", GIVEN_UP.format(route=route)], cwd=ROOT, capture_output=True, text=True,
                          timeout=20)
    assert done.stdout.split("\n")[:2] == ["given up True", "loop ended"], done.stderr[-800:]
    assert done.returncode == 0


def test_with_no_notice_an_ending_is_still_told(no_notice):
    child = sleeping(0.2)
    try:
        assert asyncio.run(process_exit.exited(child.pid, timeout_s=5)) is True
    finally:
        child.wait()


def test_with_no_notice_a_wait_ends_when_its_time_has_passed_and_says_nothing_to_a_closed_loop(no_notice):
    child, said = sleeping(30), []                                         # type: ignore[var-annotated]
    before = set(threading.enumerate())
    hook, threading.excepthook = threading.excepthook, lambda args: said.append(args.exc_value)
    try:
        assert asyncio.run(process_exit.exited(child.pid, timeout_s=0.2)) is False
        child.kill()
        child.wait()
        for one in set(threading.enumerate()) - before:
            one.join(5)
            assert not one.is_alive()
    finally:
        threading.excepthook = hook
    assert said == []


def test_linux_says_when_a_process_ends_and_its_parent_still_gets_the_exit_code(pidfd):
    child = subprocess.Popen([sys.executable, "-c", "import time, sys; time.sleep(0.2); sys.exit(7)"])
    assert asyncio.run(process_exit.exited(child.pid, timeout_s=5)) is True
    assert child.wait() == 7
    assert pidfd.opened and pidfd.closed == pidfd.opened


def test_linux_waits_no_longer_than_asked_and_lets_go(pidfd):
    child = sleeping(30)
    try:
        assert asyncio.run(process_exit.exited(child.pid, timeout_s=0.1)) is False
    finally:
        child.kill()
        child.wait()
    assert pidfd.opened and pidfd.closed == pidfd.opened


def test_one_linux_does_not_know_has_ended(pidfd, monkeypatch):
    def gone(pid: int) -> int:
        raise ProcessLookupError(errno.ESRCH, "no such process")
    monkeypatch.setattr(process_exit.os, "pidfd_open", gone)
    monkeypatch.setattr(process_exit, "_wait_apart", lambda *a: pytest.fail("looked for by other means"), raising=False)
    assert asyncio.run(process_exit.exited(os.getpid(), timeout_s=1)) is True


def test_where_linux_refuses_to_say_it_is_waited_for_apart(pidfd, monkeypatch):
    def refused(pid: int) -> int:
        raise OSError(errno.ENOSYS, "an older kernel")
    monkeypatch.setattr(process_exit.os, "pidfd_open", refused)
    child = sleeping(0.2)
    try:
        assert asyncio.run(process_exit.exited(child.pid, timeout_s=5)) is True
    finally:
        child.wait()
    assert pidfd.closed == []


def test_a_notice_the_loop_cannot_wait_on_is_closed_and_it_is_waited_for_apart(pidfd):
    child, asked = sleeping(0.2), []                                       # type: ignore[var-annotated]

    async def go() -> Any:
        def refused(fd: int, *_a: Any) -> None:
            asked.append(fd)
            raise NotImplementedError                                      # as Windows' loop does
        asyncio.get_running_loop().add_reader = refused                    # type: ignore[method-assign,assignment]
        return await process_exit.exited(child.pid, timeout_s=5)
    try:
        assert asyncio.run(go()) is True
    finally:
        child.wait()
    assert asked == pidfd.opened == pidfd.closed


def test_where_the_system_says_so_no_thread_waits_and_every_descriptor_is_let_go(monkeypatch):
    """As this system is: a running process, one that ends, and one that is gone."""
    monkeypatch.setattr(process_exit, "_wait_apart", lambda *a: pytest.fail("a thread waited"))
    child, gone = sleeping(0.2), sleeping(0)
    gone.wait()
    folder = "/dev/fd" if sys.platform == "darwin" else "/proc/self/fd"

    async def go() -> Any:
        before = len(os.listdir(folder))
        said = [await process_exit.exited(os.getpid(), timeout_s=0.05), await process_exit.exited(child.pid, timeout_s=5),
                await process_exit.exited(gone.pid, timeout_s=5)]
        return said, len(os.listdir(folder)) - before
    try:
        assert asyncio.run(go()) == ([False, True, True], 0)
    finally:
        child.wait()


def test_the_first_process_is_a_process(monkeypatch):
    asked = []                                                             # type: ignore[var-annotated]
    monkeypatch.setattr(process_exit, "_watch", lambda pid, loop, ended: asked.append(pid) or (lambda: None))
    assert asyncio.run(process_exit.exited(1, timeout_s=0.01)) is False and asked == [1]


def test_an_ending_told_twice_or_to_a_wait_given_up_is_no_error():
    async def go() -> None:
        told, given_up = (asyncio.get_running_loop().create_future() for _ in range(2))
        given_up.cancel()
        for _ in range(2):
            process_exit._tell(told)
            process_exit._tell(given_up)
        assert told.done() and given_up.cancelled()
    asyncio.run(go())


@pytest.mark.parametrize("ends, told", [(False, 0), (True, 1)])
def test_the_thread_tells_of_an_ending_and_never_of_its_own_time_running_out(ends, told):
    """Told at the very moment the wait's time is up, a process still running would be taken for ended."""
    calls, child = [], sleeping(0 if ends else 30)                         # type: ignore[var-annotated]
    loop = types.SimpleNamespace(call_soon_threadsafe=lambda *a: calls.append(a))
    if ends:
        child.wait()                                                       # gone: psutil knows no such process
    try:
        process_exit._wait_apart(child.pid, 0.1, loop, None)               # type: ignore[arg-type]
        thread = next((t for t in threading.enumerate() if t.name == f"process-exit-{child.pid}"), None)
        assert ends or thread is not None                                  # named for the process it waits on
        if thread is not None:
            thread.join(5)
        assert len(calls) == told
    finally:
        if not ends:
            child.kill()
            child.wait()


def test_a_system_that_has_no_notice_is_no_failure_to_report(no_notice, caplog):
    child = sleeping(0)
    child.wait()
    with caplog.at_level("DEBUG", logger=process_exit.__name__):
        assert asyncio.run(process_exit.exited(child.pid, timeout_s=5)) is True
    assert [r for r in caplog.records if r.name == process_exit.__name__] == []


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="Linux's own notice")
def test_linux_itself_says_so(monkeypatch):
    monkeypatch.setattr(process_exit, "_wait_apart", lambda *a: pytest.fail("a thread waited"), raising=False)
    child = subprocess.Popen([sys.executable, "-c", "import time, sys; time.sleep(0.2); sys.exit(7)"])
    assert asyncio.run(process_exit.exited(child.pid, timeout_s=5)) is True
    assert asyncio.run(process_exit.exited(child.pid, timeout_s=5)) is True    # ended, its parent not told yet
    assert child.wait() == 7
