"""The terminal has one writer -- at the file-descriptor level too.

2026-11-16: the boot's status region was drawn twice. "[CoreML] Loaded model
..." (NSLog, straight to descriptor 2) had landed on the region's last line:
the cursor moved, and the next frame could not erase the old region. Python's
streams were all routed above the region; descriptors 1 and 2 were not, and
native code and child processes write to those.

Each test runs a real process on a real pseudo-terminal.
"""
from __future__ import annotations

import os as _os

import pytest

if _os.name != "posix":  # the pytestmark below says so too, but these imports run first
    pytest.skip("pseudo-terminals are POSIX", allow_module_level=True)

import fcntl
import json
import os
import pty
import select
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

import pytest

REPO = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.skipif(os.name != "posix", reason="pseudo-terminals are POSIX")

_PRELUDE = f"""
import json, os, subprocess, sys, time
sys.path.insert(0, {str(REPO)!r})
from backend.core import session_log as sl
path = sl.start_session_log("probe")

def until(done, budget=10.0):
    end = time.monotonic() + budget
    while not done() and time.monotonic() < end:
        time.sleep(0.01)
    return done()
"""


def _on_a_terminal(body: str, tmp_path: Path, *, env: Optional[Dict[str, str]] = None,
                   size: Tuple[int, int] = (40, 132)) -> str:
    """Run *body* (after the prelude) with a pseudo-terminal as its stdin,
    stdout and stderr; everything the terminal was sent, as text."""
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", size[0], size[1], 0, 0))
    script = tmp_path / "probe.py"
    script.write_text(_PRELUDE + body)
    proc = subprocess.Popen([sys.executable, str(script)], stdin=slave, stdout=slave, stderr=slave, close_fds=True,
                            env={**os.environ, "JARVIS_LOG_DIR": str(tmp_path / "logs"), **(env or {})})
    os.close(slave)
    shown = b""
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        ready, _, _ = select.select([master], [], [], 0.2)
        if ready:
            try:
                chunk = os.read(master, 65536)
            except OSError:                         # the terminal closed: the process is gone
                break
            if not chunk:
                break
            shown += chunk
        elif proc.poll() is not None:
            break
    # A child that never ends (a deadlock is exactly what one of these tests
    # guards against) is ended here: left running, it outlived the test run
    # holding a core and a pseudo-terminal (2026-11-16, found two hours later).
    try:
        proc.wait(timeout=5 if proc.poll() is None else 0.1)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
    finally:
        os.close(master)
    return shown.decode("utf-8", "replace").replace("\r\n", "\n")


def _reported(shown: str, key: str):
    line = next(line for line in shown.splitlines() if line.startswith(key + "="))
    return json.loads(line[len(key) + 1:])


def test_what_native_code_and_children_write_goes_above_the_region_and_into_the_log(tmp_path: Path) -> None:
    shown = _on_a_terminal("""
above = []
with sl.routed_above(lambda stream, text: above.append(text)):
    os.write(2, b"native line on descriptor 2\\n")
    os.write(1, b"native line on descriptor 1\\n")
    subprocess.run(["sh", "-c", "echo from a child; echo a child error >&2"])
    print("a python line")
    wanted = ("native line on descriptor 2", "native line on descriptor 1", "from a child", "a child error",
              "a python line")
    until(lambda: all(any(w in text for text in above) for w in wanted))
print("ABOVE=" + json.dumps(above))
sl.drain()                                          # the log's one writer has written them (it reads each line first)
print("LOG=" + json.dumps(open(path).read()))
""", tmp_path)
    above, log = "".join(_reported(shown, "ABOVE")), _reported(shown, "LOG")
    for line in ("native line on descriptor 2", "native line on descriptor 1", "from a child", "a child error",
                 "a python line"):
        assert line in above, f"{line!r} was not handed to the region"
        assert line in log, f"{line!r} is not in the session log"
    # ...and none of it was written under the region, on the terminal itself.
    assert not [line for line in shown.splitlines() if line.strip() == "native line on descriptor 2"]


def test_with_no_region_the_same_lines_reach_the_terminal(tmp_path: Path) -> None:
    shown = _on_a_terminal("""
os.write(2, b"said with no region\\n")
subprocess.run(["sh", "-c", "echo a child with no region"])
until(lambda: "a child with no region" in open(path).read() and "said with no region" in open(path).read())
""", tmp_path)
    assert "said with no region" in shown and "a child with no region" in shown


def test_the_last_words_before_exit_are_not_left_in_the_channel(tmp_path: Path) -> None:
    shown = _on_a_terminal("""
os.write(2, b"the last words\\n")
""", tmp_path)
    assert "the last words" in shown


def test_a_line_the_pump_is_still_saying_at_exit_is_said(tmp_path: Path) -> None:
    """The pump has taken the line off the channel and is in the middle of
    showing it (a slow region) when the process ends. The pump is a daemon
    thread: unless the exit waits for it, the interpreter's shutdown freezes
    it there and the line is gone -- the last words of a process, lost in 6
    runs of 25 (2026-11-16)."""
    shown = _on_a_terminal("""
taken = []
def slow_region(stream, text):
    taken.append(text)
    time.sleep(0.5)                               # still showing it when the process ends
    stream.raw.write(text); stream.raw.flush()
region = sl.routed_above(slow_region)
region.__enter__()
os.write(2, b"said while the process was ending\\n")
until(lambda: taken)
""", tmp_path)
    assert "said while the process was ending" in shown


def test_pythons_streams_stay_the_terminal_and_a_crash_is_written_to_it_directly(tmp_path: Path) -> None:
    """faulthandler writes to ``sys.stderr.fileno()`` from the signal handler:
    that must be the terminal itself, never the channel a thread reads."""
    shown = _on_a_terminal("""
import faulthandler
from backend.core.fault_reporting import enable_fault_reporting
enable_fault_reporting()
print("FACTS=" + json.dumps({
    "stdout_tty": sys.stdout.isatty(), "stderr_tty": sys.stderr.isatty(),
    "stdout_fd_is_1": sys.stdout.fileno() == 1, "stderr_fd_is_2": sys.stderr.fileno() == 2,
    "fd1_tty": os.isatty(1), "fd2_tty": os.isatty(2),
    "size": list(sl.terminal_size()),
}))
sys.stdout.flush()
faulthandler.dump_traceback(file=sys.stderr.fileno())
""", tmp_path, size=(41, 133))
    facts = _reported(shown, "FACTS")
    assert facts["stdout_tty"] and facts["stderr_tty"]                    # the view still draws, in colour
    assert not facts["stdout_fd_is_1"] and not facts["stderr_fd_is_2"]    # on the terminal's own descriptors
    assert not facts["fd1_tty"] and not facts["fd2_tty"]                  # 1 and 2 are the channel
    assert facts["size"] == [133, 41]                                     # the terminal's size, not the channel's
    assert "most recent call first" in shown                              # the traceback, on the terminal


def test_it_can_be_switched_off(tmp_path: Path) -> None:
    shown = _on_a_terminal("""
print("FACTS=" + json.dumps({"fd1_tty": os.isatty(1), "stdout_fd_is_1": sys.stdout.fileno() == 1}))
""", tmp_path, env={"JARVIS_TERMINAL_FD_ROUTING": "false"})
    assert _reported(shown, "FACTS") == {"fd1_tty": True, "stdout_fd_is_1": True}


def test_a_flood_from_a_writer_holding_the_interpreter_does_not_wedge(tmp_path: Path) -> None:
    """More than a pipe holds (64 KiB), written in one call that never lets
    the pump run: the channel's buffer takes it."""
    shown = _on_a_terminal("""
flood = (b"x" * 99 + b"\\n") * 3000                      # 300 KiB
above = []
with sl.routed_above(lambda stream, text: above.append(text)):
    import ctypes
    write = ctypes.PyDLL(None).write                      # PyDLL: the interpreter lock is HELD during the call
    write.restype = ctypes.c_ssize_t
    written = write(2, flood, ctypes.c_size_t(len(flood)))
    until(lambda: sum(len(t) for t in above) >= written)
print("FACTS=" + json.dumps({"written": written, "above": sum(len(t) for t in above)}))
""", tmp_path)
    facts = _reported(shown, "FACTS")
    assert facts["written"] == 300_000 and facts["above"] >= facts["written"]
