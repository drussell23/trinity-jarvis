"""hangup - what a SIGHUP means for THIS kernel, and the evidence for saying so.

2026-11-30 10:06:20: ninety seconds after the Mac woke from sleep the kernel
logged ``Shutdown signal received ... reason=SIGHUP``, said "Shutting down.
SIGHUP" and stopped. Its handler treats every SIGHUP as "the terminal was
closed" -- and recorded nothing that could show whether it was: not whether
this kernel had a terminal at all, not whether that terminal was still
there, not whose child it was. The log cannot answer "who stopped JARVIS?".

A hangup is a fact about a TERMINAL. So what a SIGHUP means depends on what
this kernel was when it started, and that must be noted THEN -- at the
signal, a closed terminal has already been taken away, so "no terminal now"
looks the same for a kernel that just lost one and for one that never had
one:

* INTERACTIVE -- it started with a controlling terminal (a person ran it in
  a window). A SIGHUP with that terminal gone IS the hangup: its window was
  closed or its session ended. A SIGHUP with the terminal still there is
  not a hangup: a process sent it.
* DAEMON -- it started with no controlling terminal (the restart runner
  starts it in a session of its own, so that a terminal's Ctrl-C and
  hang-up do not reach it; a terminal that owns it stops it through the
  runner, with SIGTERM). There is no terminal to hang up: a SIGHUP here was
  sent by a process, whatever its reason.

WHAT IS DONE is the policy's (``signals.hangup``: ``shutdown`` or ``ignore``
for each kind), and WHAT IS SAID is the evidence either way
(:class:`Verdict`): the kind, the terminal it had and whether it is there
now, its session and process group, its parent and whether that is alive.
The sender's PID is not among them: the operating system gives it only to a
C-level handler, which Python's is not -- said, not guessed.

Everything here is a handful of system calls, safe where Python runs a
signal handler. NEVER raises.
"""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)

INTERACTIVE, DAEMON = "interactive", "daemon"
SHUTDOWN, IGNORE = "shutdown", "ignore"
_ACTIONS = (SHUTDOWN, IGNORE)


def controlling_terminal() -> str:
    """The path of this process's controlling terminal while it is a LIVE
    one, or "" when it has none or it has hung up. NEVER raises.

    Measured on macOS (2026-11-30, a pseudo-terminal whose window was
    closed): the process it belonged to can still open ``/dev/tty``, and it
    still answers for its settings and its foreground group. What changes
    is that it is at END OF FILE: ready to read, with nothing to read. A
    live terminal is either not ready, or ready with bytes waiting. Nothing
    is read from it, so no keystroke is taken."""
    try:
        fd = os.open("/dev/tty", os.O_RDONLY | getattr(os, "O_NOCTTY", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return ""
    try:
        import fcntl
        import select
        import struct
        import termios
        if select.select([fd], [], [], 0)[0]:
            waiting = struct.unpack("i", fcntl.ioctl(fd, termios.FIONREAD, b"\0\0\0\0"))[0]
            if waiting <= 0:
                return ""                          # ready, and nothing there: it has hung up
        for std in (0, 1, 2):                      # its own name, when a standard stream is on it
            try:
                if os.isatty(std):
                    return os.ttyname(std)
            except OSError:
                continue
        return "/dev/tty"
    except Exception:  # noqa: BLE001 -- it does not answer: it is not a live terminal
        return ""
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


def _alive(pid: int) -> bool:
    if pid <= 1:
        return pid == 1
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


@dataclass(frozen=True)
class Standing:
    """Where this process stood, at one moment."""

    at: float
    pid: int
    parent: int
    parent_alive: bool
    session: int
    group: int
    terminal: str                  # its controlling terminal ("" none)

    def said(self) -> str:
        parent = f"parent PID {self.parent} ({'alive' if self.parent_alive else 'gone'})"
        return (f"PID {self.pid}, session {self.session}, process group {self.group}, {parent}, "
                f"{'terminal ' + self.terminal if self.terminal else 'no controlling terminal'}")


def standing(*, clock: Any = time.time) -> Standing:
    """Where this process stands now. NEVER raises (what cannot be asked is 0 or "")."""
    def asked(call: Any, *args: Any) -> int:
        try:
            return int(call(*args))
        except Exception:  # noqa: BLE001
            return 0
    parent = asked(os.getppid)
    return Standing(at=float(clock()), pid=asked(os.getpid), parent=parent, parent_alive=_alive(parent),
                    session=asked(getattr(os, "getsid", lambda _p: 0), 0), group=asked(getattr(os, "getpgrp", lambda: 0)),
                    terminal=controlling_terminal())


_BOOT: Optional[Standing] = None


def note_boot() -> Standing:
    """Note where this kernel stands as it starts (once: the first call's
    answer stands). What a later SIGHUP means is read against this."""
    global _BOOT
    if _BOOT is None:
        _BOOT = standing()
        logger.info("[Hangup] this kernel is %s (%s)", kind(_BOOT), _BOOT.said())
    return _BOOT


def kind(at_boot: Standing) -> str:
    return INTERACTIVE if at_boot.terminal else DAEMON


def policy() -> Optional[Dict[str, str]]:
    """``signals.hangup`` from the policy file, checked; None when it is
    absent or does not hold (said): every SIGHUP is then a shutdown, as it was."""
    try:
        from backend.core import policy_file
        found = (policy_file.section("signals") or {})["hangup"]
        out = {INTERACTIVE: str(found[INTERACTIVE]), DAEMON: str(found[DAEMON])}
        for name, action in out.items():
            if action not in _ACTIONS:
                raise ValueError(f"hangup.{name} is one of {', '.join(_ACTIONS)}")
        return out
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Hangup] signals.hangup in the policy does not hold (%s: %s): a SIGHUP shuts down",
                       type(exc).__name__, exc)
        return None


@dataclass(frozen=True)
class Verdict:
    action: str                    # shutdown | ignore
    kind: str                      # interactive | daemon
    why: str                       # what the SIGHUP was, in one clause
    said: str                      # the whole of it, with the evidence
    terminal_gone: bool = False    # its terminal hung up (or it could not be judged: the old meaning)


_NO_SENDER = "the operating system does not tell this handler who sent it"


def judge(now: Optional[Standing] = None, *, at_boot: Optional[Standing] = None) -> Verdict:
    """What the SIGHUP that has just arrived means, and what is done about
    it. With no boot note or no policy: a shutdown, as it was, said with what
    is known. NEVER raises."""
    try:
        boot = at_boot if at_boot is not None else _BOOT
        seen = now if now is not None else standing()
        if boot is None:
            why = "what this kernel was when it started was never noted"
            return Verdict(SHUTDOWN, "", why, f"SIGHUP: {why}; shutting down. Now: {seen.said()}; {_NO_SENDER}.",
                           terminal_gone=True)
        is_kind = kind(boot)
        gone = False
        if is_kind == DAEMON:
            why = ("this kernel has had no controlling terminal since it started, so no terminal hung up: "
                   "a process sent the signal")
        elif not seen.terminal:
            gone = True
            why = f"the terminal it was started in ({boot.terminal}) is gone: its window was closed or its session ended"
        else:
            why = (f"the terminal it was started in ({boot.terminal}) is still there, so this is not a hangup: "
                   "a process sent the signal")
        found = policy()
        action = found[is_kind] if found is not None else SHUTDOWN
        done = ("shutting down" if action == SHUTDOWN
                else "NOT a shutdown (signals.hangup): stop JARVIS with --shutdown or SIGTERM")
        return Verdict(action, is_kind, why,
                       f"SIGHUP to a kernel that is {is_kind}: {why}; {done}. At start: {boot.said()}. "
                       f"Now: {seen.said()}; {_NO_SENDER}.", terminal_gone=gone)
    except Exception as exc:  # noqa: BLE001
        why = f"it could not be judged ({type(exc).__name__})"
        return Verdict(SHUTDOWN, "", why, f"SIGHUP: {why}; shutting down.", terminal_gone=True)


def reset_for_tests() -> None:
    global _BOOT
    _BOOT = None


__all__ = ["DAEMON", "IGNORE", "INTERACTIVE", "SHUTDOWN", "Standing", "Verdict", "controlling_terminal", "judge",
           "kind", "note_boot", "policy", "reset_for_tests", "standing"]
