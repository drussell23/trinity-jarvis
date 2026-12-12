"""Closing the kernel's Terminal window shuts it down, and the shutdown ends.

2026-11-18 12:52:53 (system log): the operator closed the window running the
kernel and confirmed "Terminate"; the kernel's log stops mid-run and the
process was gone 0.3 s later, with no teardown -- J-Prime ran on, and the
virtual display stayed attached where the pointer slid onto it. The kernel
handled SIGINT and SIGTERM only; SIGHUP's default action ended it.

Measured on this Mac before the fix: the process is sent SIGHUP, and from
then on every write to the terminal fails at once with EIO.
"""
from __future__ import annotations

import sys

import pytest

if sys.platform == "win32":  # before `import pty`, which does not exist there
    pytest.skip("SIGHUP and pseudo-terminals are POSIX", allow_module_level=True)

import os
import pty
import signal
import subprocess
import sys
import textwrap
import threading
import time
import types
from pathlib import Path
from typing import Any, List

import pytest

from backend.core import session_log
from backend.core import shutdown_deadline as sd

ROOT = Path(__file__).resolve().parents[2]


class _GoneTerminal:
    """A console whose window has closed: every write fails with EIO."""

    def __init__(self) -> None:
        self.writes = 0

    def write(self, text: str) -> int:
        self.writes += 1
        raise OSError(5, "Input/output error")

    def flush(self) -> None:
        raise OSError(5, "Input/output error")

    def isatty(self) -> bool:
        return True


@pytest.fixture
def _fresh_terminal(monkeypatch):
    monkeypatch.setattr(session_log, "_gone", "")


# -- the session log once the terminal is gone ----------------------------------------------------

def test_a_write_to_a_closed_terminal_never_fails_and_marks_it_gone(_fresh_terminal):
    console = _GoneTerminal()
    terminal = session_log._Terminal(console)
    assert terminal.write("the shutdown goes on\n") == len("the shutdown goes on\n")
    assert "EIO" in session_log.terminal_gone()
    terminal.write("and on\n")
    terminal.flush()
    assert console.writes == 1                              # not asked again


def test_the_session_log_keeps_every_line_after_the_terminal_went(_fresh_terminal, tmp_path):
    log = open(tmp_path / "session.log", "a", encoding="utf-8", buffering=1)
    tee = session_log._Tee(_GoneTerminal(), log)
    tee.write("[Kernel] stopping the siblings\n")
    tee.write("[Kernel] Ghost display detached\n")
    tee.flush()
    assert session_log.drain()                       # the log's one writer has written them
    log.close()
    text = (tmp_path / "session.log").read_text()
    assert "stopping the siblings" in text and "Ghost display detached" in text


def test_a_hangup_stops_writes_to_the_terminal_before_any_fails(_fresh_terminal):
    console = _GoneTerminal()
    session_log.hung_up("its window was closed (SIGHUP)")
    session_log._Terminal(console).write("line\n")
    assert console.writes == 0 and "SIGHUP" in session_log.terminal_gone()
    session_log.hung_up("a later reason")                    # the first reason stands
    assert "SIGHUP" in session_log.terminal_gone()


def test_an_error_that_is_not_a_closed_terminal_still_raises(_fresh_terminal):
    class _Full:
        def write(self, text: str) -> int:
            raise OSError(28, "No space left on device")
    with pytest.raises(OSError):
        session_log._Terminal(_Full()).write("x\n")
    assert session_log.terminal_gone() == ""


def test_a_real_terminal_closing_leaves_a_complete_session_log(tmp_path):
    """A process with a session log on a pseudo-terminal; the terminal is
    closed under it (as the window closing does); it carries on writing and
    exits cleanly, and everything it wrote after the close is in its log."""
    script = tmp_path / "child.py"
    script.write_text(textwrap.dedent(f"""
        import os, signal, sys, time
        sys.path.insert(0, {str(ROOT)!r})
        os.environ["JARVIS_LOG_DIR"] = {str(tmp_path)!r}
        from backend.core import session_log
        path = session_log.start_session_log("closed-terminal")
        heard = []
        def hangup(signum, frame):
            session_log.hung_up("its window was closed (SIGHUP)")
            heard.append(signum)
        signal.signal(signal.SIGHUP, hangup)
        print("ready", flush=True)
        deadline = time.monotonic() + 20
        while not heard and time.monotonic() < deadline:
            time.sleep(0.05)
        for i in range(50):
            print(f"after the close {{i}}")
        sys.stdout.flush()
        os._exit(0 if heard else 3)
    """))
    pid, master = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, str(script)])
    try:
        seen = b""
        deadline = time.monotonic() + 30
        while b"ready" not in seen and time.monotonic() < deadline:
            seen += os.read(master, 4096)
        assert b"ready" in seen
        os.close(master)                                   # the window closes
        _, status = os.waitpid(pid, 0)
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    assert os.waitstatus_to_exitcode(status) == 0
    (log,) = tmp_path.glob("closed-terminal-*.log")
    text = log.read_text()
    assert "after the close 0" in text and "after the close 49" in text


# -- the deadline -----------------------------------------------------------------------------------

class _World:
    def __init__(self) -> None:
        self.now, self.ended, self.accounts = 0.0, [], []
        self.done = threading.Event()

        def end(code: int) -> None:
            self.ended.append(code)
            self.done.set()
        self.deadline = sd.Deadline(clock=lambda: self.now, end=end,
                                    account=lambda why, waited: self.accounts.append((why, waited)))


def test_the_deadline_ends_the_process_once_it_passes_and_says_why_first():
    world = _World()
    assert world.deadline.arm("SIGHUP", 129, after_s=10) is True
    assert world.deadline.arm("SIGTERM", 143, after_s=1) is False        # once: never moved
    assert not world.done.wait(0.3) and world.ended == []
    world.now = 10.5
    assert world.done.wait(5)
    assert world.ended == [129] and world.accounts[0][0] == "SIGHUP" and world.accounts[0][1] >= 10


def test_the_deadline_is_the_budget_plus_a_grace_and_never_shorter_than_the_budget(monkeypatch):
    monkeypatch.setenv("JARVIS_FINALLY_SHUTDOWN_TIMEOUT", "100")
    monkeypatch.delenv("JARVIS_SHUTDOWN_DEADLINE_S", raising=False)
    monkeypatch.setenv("JARVIS_SHUTDOWN_DEADLINE_GRACE_S", "20")
    assert sd.deadline_s() == 120
    monkeypatch.setenv("JARVIS_SHUTDOWN_DEADLINE_GRACE_S", "-5")
    assert sd.deadline_s() == 100
    monkeypatch.setenv("JARVIS_SHUTDOWN_DEADLINE_S", "300")
    assert sd.deadline_s() == 300
    monkeypatch.setenv("JARVIS_SHUTDOWN_DEADLINE_S", "10")
    assert sd.deadline_s() == 100
    monkeypatch.setenv("JARVIS_SHUTDOWN_DEADLINE_S", "soon")            # not a number: the budget and grace
    monkeypatch.setenv("JARVIS_SHUTDOWN_DEADLINE_GRACE_S", "20")
    assert sd.deadline_s() == 120


def test_switched_off_nothing_is_armed(monkeypatch):
    monkeypatch.setattr(sd, "_deadline", None)
    monkeypatch.setenv("JARVIS_SHUTDOWN_DEADLINE_ENABLED", "off")
    assert sd.arm("SIGHUP", 129) is False and sd._deadline is None


def test_a_wedged_process_is_ended_at_its_deadline_with_every_thread_in_its_log(tmp_path):
    """The deadline holds when the event loop does not: the main thread here
    never yields to any loop."""
    script = tmp_path / "wedged.py"
    script.write_text(textwrap.dedent(f"""
        import os, sys, time
        sys.path.insert(0, {str(ROOT)!r})
        os.environ["JARVIS_LOG_DIR"] = {str(tmp_path)!r}
        from backend.core import shutdown_deadline as sd
        sd.get_deadline().arm("SIGHUP", 129, after_s=1.0)
        def wedged_shutdown():
            while True:
                pass
        wedged_shutdown()
    """))
    started = time.monotonic()
    done = subprocess.run([sys.executable, str(script)], timeout=60, capture_output=True)
    assert done.returncode == 129 and time.monotonic() - started < 30
    account = (tmp_path / "kernel-shutdown-deadline.log").read_text()
    assert "the shutdown (SIGHUP) has not finished" in account and "wedged_shutdown" in account


# -- the kernel's handler ---------------------------------------------------------------------------

@pytest.fixture
def _handler(monkeypatch):
    import unified_supervisor as us

    monkeypatch.setattr(session_log, "_gone", "")
    handler = us.UnifiedSignalHandler()
    armed: List[Any] = []
    monkeypatch.setattr(sd, "arm", lambda why, code: armed.append((why, code)) or True)
    handler.armed = armed
    return handler


def test_a_hangup_is_a_shutdown_and_never_an_escalation(_handler):
    _handler._installed = True
    _handler._hangup(signal.SIGHUP, None)
    _handler._hangup(signal.SIGHUP, None)                    # the terminal's and the shell's
    assert _handler.shutdown_requested and _handler.shutdown_reason == "SIGHUP"
    assert _handler.shutdown_count == 1 and not _handler.is_fast_shutdown
    assert "SIGHUP" in session_log.terminal_gone()
    assert _handler.armed == [("SIGHUP", 129)]


def test_every_first_shutdown_request_arms_the_deadline_once_and_only_for_the_installed_handler(_handler):
    _handler.request_shutdown("ipc_shutdown")
    assert _handler.armed == []                               # not the kernel's: nothing armed
    _handler.reset()
    _handler._installed = True
    _handler._sync_handle_signal(signal.SIGTERM)
    _handler._sync_handle_signal(signal.SIGTERM)
    assert _handler.armed == [("SIGTERM", 143)]
    _handler.reset()
    _handler.armed.clear()
    _handler.request_shutdown("ipc_shutdown")
    assert _handler.armed == [("ipc_shutdown", 1)]


def test_exit_codes_say_which_signal_ended_the_kernel():
    import unified_supervisor as us

    code = us.UnifiedSignalHandler.exit_code_for
    assert (code("SIGINT", 0), code("SIGTERM", 0), code("SIGHUP", 0)) == (130, 143, 129)
    assert code("ipc_shutdown", 0) == 0 and code(None, 130) == 130


def test_the_kernel_installs_a_hangup_handler(monkeypatch):
    import asyncio

    import unified_supervisor as us
    from backend.kernel import signals as ks

    registered: List[Any] = []

    class _Dispatcher:
        def set_loop(self, loop: Any) -> None:
            pass

        def register(self, sig: int, callback: Any, **_kw: Any) -> None:
            registered.append((sig, callback))
    monkeypatch.setattr(ks, "get_signal_dispatcher", lambda: _Dispatcher())
    handler = us.UnifiedSignalHandler()
    loop = asyncio.new_event_loop()
    try:
        handler.install(loop)
    finally:
        loop.close()
    by_signal = {sig: cb for sig, cb in registered}
    assert set(by_signal) == {signal.SIGINT, signal.SIGTERM, signal.SIGHUP}
    assert by_signal[signal.SIGHUP] == handler._hangup


def test_the_kernels_handler_turns_a_closed_terminal_into_a_clean_shutdown(tmp_path):
    """The kernel's own handler, installed on a running loop in a process on
    a pseudo-terminal: closing the terminal is a shutdown request, the
    shutdown's lines after it are in the session log, and the exit code is
    SIGHUP's. Before the fix the process died at the close, with nothing
    after it."""
    script = tmp_path / "kernel_like.py"
    script.write_text(textwrap.dedent(f"""
        import asyncio, os, sys
        sys.path.insert(0, {str(ROOT)!r})
        os.environ["JARVIS_LOG_DIR"] = {str(tmp_path)!r}
        os.environ["JARVIS_SHUTDOWN_DEADLINE_ENABLED"] = "false"
        from backend.core import session_log
        session_log.start_session_log("kernel-like")
        import unified_supervisor as us

        async def main():
            handler = us.UnifiedSignalHandler()
            handler.install(asyncio.get_running_loop())
            print("ready", flush=True)
            await asyncio.wait_for(handler.wait_for_shutdown(), timeout=60)
            for i in range(30):
                print(f"shutting down step {{i}}")
            return handler.exit_code_for(handler.shutdown_reason, 0)
        code = asyncio.run(main())
        sys.stdout.flush()
        os._exit(code)
    """))
    pid, master = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, str(script)])
    try:
        seen = b""
        deadline = time.monotonic() + 180
        while b"ready" not in seen and time.monotonic() < deadline:
            try:
                seen += os.read(master, 65536)
            except OSError:
                break
        assert b"ready" in seen, seen[-2000:]
        os.close(master)                                   # the window closes
        _, status = os.waitpid(pid, 0)
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    assert os.waitstatus_to_exitcode(status) == 129
    (log,) = tmp_path.glob("kernel-like-*.log")
    text = log.read_text()
    assert "The terminal was closed (SIGHUP)" in text
    assert "shutting down step 0" in text and "shutting down step 29" in text


def test_a_detached_kernel_logs_a_stray_sighup_keeps_running_and_still_stops_on_sigterm(tmp_path):
    """The kernel's own handler in a process with no controlling terminal
    (how the restart runner starts it): no terminal can have hung up, so a
    SIGHUP is said with its evidence and is not a shutdown
    (``signals.hangup.daemon``, backend/core/hangup.py). SIGTERM still is."""
    script = tmp_path / "detached_kernel.py"
    script.write_text(textwrap.dedent(f"""
        import asyncio, logging, os, sys
        sys.path.insert(0, {str(ROOT)!r})
        os.environ["JARVIS_SHUTDOWN_DEADLINE_ENABLED"] = "false"
        logging.basicConfig(stream=sys.stdout, level=logging.INFO, format="%(message)s")
        import unified_supervisor as us

        async def main():
            handler = us.UnifiedSignalHandler()
            handler.install(asyncio.get_running_loop())
            print("ready", flush=True)
            await asyncio.wait_for(handler.wait_for_shutdown(), timeout=60)
            print(f"stopped by {{handler.shutdown_reason}} after {{handler.shutdown_count}} request(s)", flush=True)
            return handler.exit_code_for(handler.shutdown_reason, 0)
        code = asyncio.run(main())
        sys.stdout.flush()
        os._exit(code)
    """))
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    try:
        seen = []
        while not seen or (b"ready" not in seen[-1] and seen[-1] != b""):
            seen.append(proc.stdout.readline().strip())
        assert seen[-1] == b"ready", seen[-5:]
        proc.send_signal(signal.SIGHUP)
        said = b""
        while b"SIGHUP to a kernel that is daemon" not in said:
            said = proc.stdout.readline()
            assert said, "the SIGHUP was never said"
        assert b"NOT a shutdown (signals.hangup)" in said and b"no controlling terminal" in said
        proc.send_signal(signal.SIGTERM)
        rest = proc.stdout.read()                                # everything it said until it ended
        assert proc.wait(timeout=30) == 143
        assert b"stopped by SIGTERM after 1 request(s)" in rest  # the SIGHUP was never a shutdown request
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()


@pytest.mark.parametrize("sig, code", [(signal.SIGTERM, 143), (signal.SIGINT, 130)])
def test_a_signal_wakes_an_idle_loop_at_once(tmp_path, sig, code):
    """A loop with nothing else to do: the shutdown must not wait for some
    other wakeup. Before the fix the event was set from inside the
    interrupted selector, and nothing woke the loop to see it."""
    script = tmp_path / "idle_kernel.py"
    script.write_text(textwrap.dedent(f"""
        import asyncio, os, sys, time
        sys.path.insert(0, {str(ROOT)!r})
        os.environ["JARVIS_SHUTDOWN_DEADLINE_ENABLED"] = "false"
        import unified_supervisor as us

        async def main():
            handler = us.UnifiedSignalHandler()
            handler.install(asyncio.get_running_loop())
            print("ready", flush=True)
            await asyncio.wait_for(handler.wait_for_shutdown(), timeout=60)
            return handler.exit_code_for(handler.shutdown_reason, 0)
        os._exit(asyncio.run(main()))
    """))
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            start_new_session=True)
    try:
        lines = []
        while not lines or lines[-1] not in (b"ready", b""):
            lines.append(proc.stdout.readline().strip())
        assert lines[-1] == b"ready", lines
        sent = time.monotonic()
        proc.send_signal(sig)
        assert proc.wait(timeout=30) == code
        assert time.monotonic() - sent < 10
    finally:
        if proc.poll() is None:
            proc.kill()
