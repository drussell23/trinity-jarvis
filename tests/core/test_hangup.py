"""backend.core.hangup -- what a SIGHUP means for this kernel, and the evidence for saying so.

Real processes: one started in a pseudo-terminal whose window is then
closed, one started detached and sent the signal by another process. The
"kernel" in each is a few lines that note where they stand, wait, and write
the verdict of the SIGHUP they receive.
"""
from __future__ import annotations

import sys

import pytest

if sys.platform == "win32":  # before `import pty`, which does not exist there
    pytest.skip("SIGHUP and pseudo-terminals are POSIX", allow_module_level=True)

import json
import os
import pty
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, Optional

import pytest

from backend.core import hangup as hg
from backend.core import policy_file

ROOT = str(Path(__file__).resolve().parents[2])
pytestmark = pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="no terminal hangup on this platform")

KERNEL = """
import json, os, signal, sys, time
sys.path.insert(0, {root!r})
from backend.core import hangup
boot = hangup.note_boot()
out = {out!r}
def on_hangup(signum, frame):
    v = hangup.judge()
    open(out, "w").write(json.dumps({{"action": v.action, "kind": v.kind, "why": v.why, "said": v.said,
                                     "boot_terminal": boot.terminal}}))
    os._exit(0)
signal.signal(signal.SIGHUP, on_hangup)
open(out + ".ready", "w").write(boot.terminal or "none")
time.sleep(60)
"""


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    held = {"hangup": {"interactive": "shutdown", "daemon": "ignore"}}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: dict(held) if n == "signals" else real(n, *a, **k))
    hg.reset_for_tests()
    yield held
    hg.reset_for_tests()


def wait_for(path: Path, seconds: float = 30.0) -> str:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if path.exists() and path.read_text():
            return path.read_text()
        time.sleep(0.05)
    raise AssertionError(f"{path.name} was not written")


def S(terminal: str = "", *, pid: int = 10, parent: int = 5, alive: bool = True) -> hg.Standing:
    return hg.Standing(at=1.0, pid=pid, parent=parent, parent_alive=alive, session=10, group=10, terminal=terminal)


# -- the real thing ---------------------------------------------------------------------------------------

def test_a_kernel_started_in_a_terminal_whose_window_closes_is_told_exactly_that(tmp_path):
    out = tmp_path / "verdict.json"
    pid, master = pty.fork()                       # the child: a session of its own, the pty as its terminal
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-B", "-c", KERNEL.format(root=ROOT, out=str(out))])
    try:
        terminal = wait_for(Path(str(out) + ".ready"))
        assert terminal.startswith("/dev/")                              # it saw its controlling terminal at start
        os.close(master)                                                 # the window is closed
        master = -1
        found = json.loads(wait_for(out))
    finally:
        if master >= 0:
            os.close(master)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)
    assert found["kind"] == hg.INTERACTIVE and found["action"] == hg.SHUTDOWN and found["boot_terminal"] == terminal
    assert found["why"] == f"the terminal it was started in ({terminal}) is gone: its window was closed or its session ended"
    assert "no controlling terminal" in found["said"].split("Now:")[1]   # ...and it is gone at the signal


def test_a_detached_kernel_sent_sighup_by_a_process_is_told_no_terminal_hung_up_and_is_not_stopped(tmp_path):
    out = tmp_path / "verdict.json"
    proc = subprocess.Popen([sys.executable, "-B", "-c", KERNEL.format(root=ROOT, out=str(out))],
                            start_new_session=True, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    try:
        assert wait_for(Path(str(out) + ".ready")) == "none"
        os.kill(proc.pid, signal.SIGHUP)
        found = json.loads(wait_for(out))
    finally:
        proc.kill()
        proc.wait()
    assert found["kind"] == hg.DAEMON and found["action"] == hg.IGNORE
    assert found["why"].startswith("this kernel has had no controlling terminal since it started")
    assert "NOT a shutdown (signals.hangup)" in found["said"]
    assert "does not tell this handler who sent it" in found["said"]


def test_a_kernel_in_a_terminal_that_is_still_there_is_told_a_process_sent_it(tmp_path):
    out = tmp_path / "verdict.json"
    pid, master = pty.fork()
    if pid == 0:
        os.execv(sys.executable, [sys.executable, "-B", "-c", KERNEL.format(root=ROOT, out=str(out))])
    try:
        terminal = wait_for(Path(str(out) + ".ready"))
        os.write(master, b"typed and not yet read\n")                    # input waiting is not a hangup either
        time.sleep(0.2)
        os.kill(pid, signal.SIGHUP)                                       # kill -HUP, the window still open
        found = json.loads(wait_for(out))
    finally:
        os.close(master)
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.waitpid(pid, 0)
    assert found["kind"] == hg.INTERACTIVE and found["action"] == hg.SHUTDOWN
    assert found["why"] == (f"the terminal it was started in ({terminal}) is still there, so this is not a hangup: "
                            "a process sent the signal")


# -- the rule, with standings in hand --------------------------------------------------------------------------

@pytest.mark.parametrize("boot, now, kind, action, clause", [
    (S("/dev/ttys003"), S(""), hg.INTERACTIVE, hg.SHUTDOWN, "is gone: its window was closed"),
    (S("/dev/ttys003"), S("/dev/ttys003"), hg.INTERACTIVE, hg.SHUTDOWN, "is still there, so this is not a hangup"),
    (S(""), S(""), hg.DAEMON, hg.IGNORE, "has had no controlling terminal since it started"),
    (S(""), S("/dev/ttys009"), hg.DAEMON, hg.IGNORE, "has had no controlling terminal since it started"),
])
def test_what_a_sighup_means_is_read_against_what_the_kernel_was_at_start(boot, now, kind, action, clause):
    verdict = hg.judge(now, at_boot=boot)
    assert (verdict.kind, verdict.action) == (kind, action) and clause in verdict.why
    assert verdict.terminal_gone is (kind == hg.INTERACTIVE and not now.terminal)
    assert f"At start: {boot.said()}." in verdict.said and f"Now: {now.said()};" in verdict.said


def test_what_is_done_is_the_policys_for_each_kind(fresh):
    fresh["hangup"] = {"interactive": "ignore", "daemon": "shutdown"}
    assert hg.judge(S(""), at_boot=S("/dev/ttys003")).action == hg.IGNORE
    daemon = hg.judge(S(""), at_boot=S(""))
    assert daemon.action == hg.SHUTDOWN and "; shutting down." in daemon.said


@pytest.mark.parametrize("held", [{}, {"hangup": {"interactive": "shutdown"}},
                                  {"hangup": {"interactive": "shutdown", "daemon": "restart"}}, {"hangup": "shutdown"}])
def test_a_policy_that_does_not_hold_leaves_every_sighup_a_shutdown_and_says_so(fresh, caplog, held):
    fresh.clear()
    fresh.update(held)
    with caplog.at_level("WARNING", logger=hg.logger.name):
        assert hg.policy() is None and hg.judge(S(""), at_boot=S("")).action == hg.SHUTDOWN
    assert "a SIGHUP shuts down" in caplog.text


def test_with_no_note_of_the_start_it_is_a_shutdown_and_says_what_is_known():
    verdict = hg.judge(S("", pid=42))
    assert verdict.action == hg.SHUTDOWN and verdict.kind == "" and verdict.terminal_gone is True
    assert verdict.said.startswith("SIGHUP: what this kernel was when it started was never noted; shutting down. Now: PID 42")


def test_a_standing_says_its_parent_and_terminal_plainly():
    assert S("/dev/ttys003", parent=77, alive=False).said() == (
        "PID 10, session 10, process group 10, parent PID 77 (gone), terminal /dev/ttys003")
    assert S("").said().endswith("no controlling terminal")


def test_the_start_is_noted_once_and_the_shipped_policy_ignores_a_daemons_sighup(monkeypatch, caplog):
    monkeypatch.undo()
    hg.reset_for_tests()
    with caplog.at_level("INFO", logger=hg.logger.name):
        first = hg.note_boot()
        assert hg.note_boot() is first
    assert caplog.text.count("[Hangup] this kernel is") == 1 and first.pid == os.getpid()
    assert hg.policy() == {"interactive": "shutdown", "daemon": "ignore"}
    hg.reset_for_tests()


def test_this_test_process_has_a_real_standing(monkeypatch):
    seen = hg.standing()
    assert seen.pid == os.getpid() and seen.parent == os.getppid() and seen.parent_alive is True
    assert seen.session == os.getsid(0) and seen.group == os.getpgrp()
    monkeypatch.setattr(hg.os, "open", lambda *_a, **_k: (_ for _ in ()).throw(OSError(6, "ENXIO")))
    assert hg.controlling_terminal() == ""


def test_a_judgment_that_breaks_is_a_shutdown_never_an_exception(monkeypatch):
    def broken(**_k):
        raise RuntimeError("no syscalls")
    monkeypatch.setattr(hg, "standing", broken)
    hg._BOOT = S("")
    verdict = hg.judge()
    assert verdict.action == hg.SHUTDOWN and "could not be judged (RuntimeError)" in verdict.said


# -- in the kernel's handler ---------------------------------------------------------------------------------------

def test_the_kernels_handler_notes_the_start_judges_each_sighup_and_returns_on_ignore():
    source = (Path(ROOT) / "unified_supervisor.py").read_text()
    install = source[source.index("    def install(self, loop: asyncio.AbstractEventLoop) -> None:"):source.index("    def _hangup(self, signum")]
    assert install.index("_hangup_evidence.note_boot()") < install.index("dispatcher.register(hangup, self._hangup")
    handler = source[source.index("    def _hangup(self, signum"):source.index("    def _arm_deadline(self")]
    assert handler.index("_hangup_evidence.judge()") < handler.index('if verdict is not None and verdict.action == "ignore":')
    assert handler.index('if verdict is not None and verdict.action == "ignore":') < handler.index('self.request_shutdown("SIGHUP")')
