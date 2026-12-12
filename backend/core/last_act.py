"""last_act - one command, run when its owner is gone or when it is told to stop.

2026-11-18 12:52: the kernel ended without a teardown (its log stops mid-run)
with JARVIS's virtual display attached. Nothing detached it. The display
stayed -- unseen, along the whole left edge of the user's screen, with no
JARVIS running to use it -- and the pointer slid onto it: "the cursor
vanished and i couldn't find it at all".

A teardown step cannot be what detaches it: an owner that is SIGKILLed, ends
with ``os._exit``, or dies with its terminal runs none (``owned_process``:
"only the child can notice"). ``tethered_run`` ENDS a program when its owner
is gone. This is its counterpart for what an owner leaves in the world that
is not a process -- a display attached, a setting changed: it holds one
command and runs it once, when

* the declared parent is gone (``brainstem.parent_watch``, armed through
  ``tethered_run.arm_watch``: kqueue ``NOTE_EXIT`` plus the PPID poll), or
* it is told to stop (SIGTERM, SIGINT, SIGHUP).

So the owner's orderly shutdown and its death are ONE path: the owner stops
this process and waits for its exit, and what the command did is this
process's exit code. Once it has begun, the command is not interrupted by a
second signal; it is bounded (``JARVIS_LAST_ACT_TIMEOUT_S``, and always
inside the watch's own grace, after which the watch ends this process
outright) and its whole process group is ended when it overruns.

ARMED IS SAID, NOT ASSUMED
--------------------------
Until the handlers below are set, a signal ends this process with the default
action and the command never runs. 2026-11-21, measured live: a release
called straight after the display attached found the holder still starting;
SIGTERM ended it (exit -15) and the display stayed attached -- the very state
this module exists to prevent. So this process SAYS when it can hear: given
``--ready-fd N`` it writes ``ready`` on that descriptor once its handlers are
set and its watch is armed (``owned_process.announced`` is the owner's side).
An owner waits for that word before it counts on the command, and before it
signals; a descriptor that reaches end of file without the word is a holder
that will never act.

Usage (by path: it must not import the kernel)::

    python last_act.py [--ready-fd N] -- <program> [args...]

with ``JARVIS_PARENT_PID`` declared (``owned_process.bound_to``). Undeclared,
it waits for a signal only: the watch is inert by the same convention as
every other child.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import importlib.util
import os
import signal
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Iterator, List, Optional

#: How long the command has (``JARVIS_LAST_ACT_TIMEOUT_S``).
TIMEOUT_ENV = "JARVIS_LAST_ACT_TIMEOUT_S"
#: When the command's answer is overdue, so that it is sent again
#: (``JARVIS_LAST_ACT_RESEND_AFTER_S``): set by an owner whose command may be
#: repeated and whose channel loses requests (see :func:`attempts`). Unset:
#: the command is run once, for the whole of its time.
RESEND_ENV = "JARVIS_LAST_ACT_RESEND_AFTER_S"
_DEFAULT_TIMEOUT_S = 15.0
#: The share of the watch's grace the command may use: the rest is this
#: process's own exit, before the watch ends it outright.
_SHARE_OF_GRACE = 0.8
#: Exit codes for a command that could not be started / did not finish
#: (the shell's, and ``timeout(1)``'s).
NOT_STARTED, OVERRAN = 127, 124
# SIGHUP is POSIX-only; Windows' nearest stop request is SIGBREAK (Ctrl+Break).
_SIGNALS = tuple(getattr(signal, n) for n in ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK") if hasattr(signal, n))
#: What is written on ``--ready-fd`` once armed (``owned_process.READY_WORD``;
#: this file is run by path and imports nothing of the kernel's).
READY_WORD = b"ready\n"


def timeout_s(watch: Optional[Any] = None) -> float:
    """How long the command has: the configured time, and never more than
    the share of *watch*'s grace that leaves this process time to exit."""
    try:
        configured = max(0.1, float(os.environ.get(TIMEOUT_ENV) or _DEFAULT_TIMEOUT_S))
    except ValueError:
        configured = _DEFAULT_TIMEOUT_S
    grace = getattr(watch, "grace_s", None)
    if isinstance(grace, (int, float)) and grace > 0:
        return min(configured, float(grace) * _SHARE_OF_GRACE)
    return configured


def resend_after_s() -> Optional[float]:
    """When an unanswered command is sent again (:data:`RESEND_ENV`); None
    when it is not to be: unset, not a number, or not positive."""
    try:
        value = float((os.environ.get(RESEND_ENV) or "").strip())
    except ValueError:
        return None
    return value if value > 0 else None


def attempts(first_s: Optional[float], budget_s: float) -> Iterator[float]:
    """How long each send of a command that may be repeated is given, within
    *budget_s*: *first_s* (the answer's measured time to be overdue, the
    caller's retransmission timeout), doubled for each send after it (RFC
    6298's backoff: an answer slower than measured is waited for longer,
    never given up on), the last given whatever is left. *first_s* None, or
    no shorter than the budget: one send, given all of it.

    2026-11-30: BetterDisplay's command line asks the running app over
    distributed notifications, and a request or its answer is sometimes
    lost -- the holder's ``set -connected=off`` waited out all 8 s for an
    answer that never came, and the same command sent next answered in
    50 ms. A lost answer is not a slow one: it is sent again."""
    left = max(0.0, float(budget_s))
    if first_s is None or first_s <= 0 or first_s >= left:
        yield left
        return
    give = float(first_s)
    while left > 0:
        bound = min(give, left)
        yield bound
        left -= bound
        give *= 2.0


def _tether() -> Any:
    """``tethered_run``, by path (neither script may import the kernel)."""
    spec = importlib.util.spec_from_file_location("jarvis_tethered_run", Path(__file__).with_name("tethered_run.py"))
    if spec is None or spec.loader is None:
        raise ImportError("tethered_run.py is not beside last_act.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def act(argv: List[str], budget_s: float, resend_after: Optional[float] = None) -> int:
    """Run the command inside *budget_s* -- sent again each time its answer
    is overdue (:func:`attempts`) when *resend_after* is given: the exit code
    of the send that answered, :data:`NOT_STARTED`, or :data:`OVERRAN` (no
    send answered; each one's whole group ended). NEVER raises."""
    code = OVERRAN
    for sent, bound in enumerate(attempts(resend_after, budget_s)):
        if sent:
            sys.stderr.write(f"[last_act] {argv[0]} gave no answer: sent again, given {bound:g}s\n")
        code = _act_once(argv, bound)
        if code != OVERRAN:
            return code
    return code


def _act_once(argv: List[str], budget_s: float) -> int:
    """One send of the command, bounded (:func:`act`). NEVER raises."""
    try:
        child = subprocess.Popen(argv, stdin=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        sys.stderr.write(f"[last_act] {argv[0]} could not be started: {exc!r}\n")
        return NOT_STARTED
    try:
        return child.wait(timeout=budget_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except OSError:
            pass
        child.wait()
        sys.stderr.write(f"[last_act] {argv[0]} did not finish in {budget_s:g}s and was ended\n")
        return OVERRAN


def _say_armed(ready_fd: Optional[int]) -> None:
    """The owner is told this process can hear it (module docstring). The
    descriptor is closed either way: an owner still waiting reads end of
    file, never silence. NEVER raises."""
    if ready_fd is None:
        return
    try:
        os.write(ready_fd, READY_WORD)
    except OSError as exc:
        sys.stderr.write(f"[last_act] armed, and the owner could not be told: {exc!r}\n")
    finally:
        try:
            os.close(ready_fd)
        except OSError:
            pass


def run(argv: List[str], *, ready_fd: Optional[int] = None) -> int:
    told = threading.Event()
    why: List[str] = []

    def stop(signum: int, _frame: object) -> None:  # noqa: ARG001 -- the signal-handler signature
        why.append(signal.Signals(signum).name)
        told.set()

    for sig in _SIGNALS:
        signal.signal(sig, stop)
    # The parent watch raises SIGTERM in this process when the declared
    # parent is gone: the handler above is the one way in.
    watch = _tether().arm_watch()
    _say_armed(ready_fd)
    while not told.wait(1.0):
        pass
    # Begun, it is finished: a second signal (the owner's group, a terminal
    # closing) reaches the handler above and changes nothing, and the command
    # is in a session of its own, so none reaches it.
    sys.stderr.write(f"[last_act] {why[0] if why else 'stop'}: running {' '.join(argv)}\n")
    code = act(argv, timeout_s(watch), resend_after_s())
    sys.stderr.write(f"[last_act] {argv[0]} ended with {code}\n")
    return code


_USAGE = "usage: last_act.py [--ready-fd N] -- <program> [args...]\n"


def main(args: List[str]) -> int:
    ready_fd: Optional[int] = None
    if args[:1] == ["--ready-fd"]:
        try:
            ready_fd = int(args[1])
        except (IndexError, ValueError):
            sys.stderr.write(_USAGE)
            return 2
        args = args[2:]
    if args[:1] == ["--"]:
        args = args[1:]
    if not args:
        sys.stderr.write(_USAGE)
        return 2
    return run(args, ready_fd=ready_fd)


def command(argv: List[str], *, ready_fd: Optional[int] = None) -> List[str]:
    """*argv*, held as a last act (for a caller in the kernel). *ready_fd*:
    the descriptor it says "armed" on -- the caller passes it to the child
    (``pass_fds``) and awaits ``owned_process.announced`` on the other end."""
    said = ["--ready-fd", str(int(ready_fd))] if ready_fd is not None else []
    return [sys.executable, str(Path(__file__).resolve()), *said, "--", *argv]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
