"""shutdown_deadline - a shutdown that has begun ends, whatever the event loop is doing.

2026-11-18 12:52: the operator closed the kernel's Terminal window. The
kernel handled SIGINT and SIGTERM only, so SIGHUP's default action ended it
on the spot: no teardown, siblings and an attached virtual display left
behind. Handling SIGHUP as a shutdown (``unified_supervisor``) closes that
-- and opens the next question. Every bound on a shutdown today is an
``asyncio.wait_for`` on the event loop (``daemon_handover.shutdown_budget_s``
for the kernel's emergency shutdown); a loop that is wedged honours none of
them. At a terminal, the operator's second and third Ctrl-C are the way out
(the third exits at once). With the window closed there is no terminal, and
no one left to press anything: a kernel wedged in its shutdown would run on,
unseen, holding the microphone, its ports and its memory.

So once a shutdown has begun, this module holds a deadline OUTSIDE the event
loop: a thread that reads only the monotonic clock (the battle-test
harness's watchdog isolation rule: a watchdog that shares a resource or a
state ledger with what it guards is not one) and, when the deadline passes,
writes why and every thread's stack to the session log, then ends the
process (``os._exit``). What the kernel started that must not outlive it
watches for that itself (``tethered_run``, ``last_act``, the HUD's and the
audio daemon's parent watch).

The deadline is the kernel's own shutdown budget plus a grace for the
drains that follow it (``JARVIS_SHUTDOWN_DEADLINE_GRACE_S``), or exactly
``JARVIS_SHUTDOWN_DEADLINE_S``. A Python thread needs the interpreter: a
main thread stuck in C without releasing it stops this too -- the one case
left to the operator's ``kill -9``.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import faulthandler
import os
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional

ENABLED_ENV = "JARVIS_SHUTDOWN_DEADLINE_ENABLED"
DEADLINE_ENV = "JARVIS_SHUTDOWN_DEADLINE_S"
GRACE_ENV = "JARVIS_SHUTDOWN_DEADLINE_GRACE_S"
_DEFAULT_GRACE_S = 30.0
#: Where the account goes when this process keeps no session log.
_FALLBACK_LOG = "kernel-shutdown-deadline.log"


def enabled() -> bool:
    return (os.environ.get(ENABLED_ENV, "") or "true").strip().lower() not in ("0", "false", "no", "off")


def _float_env(name: str) -> Optional[float]:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def deadline_s() -> float:
    """How long a shutdown that has begun may take: ``JARVIS_SHUTDOWN_DEADLINE_S``,
    else the kernel's shutdown budget plus ``JARVIS_SHUTDOWN_DEADLINE_GRACE_S``.
    Never less than the budget: the deadline is a backstop, not a second,
    shorter budget."""
    from backend.core.daemon_handover import shutdown_budget_s

    budget = shutdown_budget_s()
    explicit = _float_env(DEADLINE_ENV)
    if explicit is not None:
        return max(budget, explicit)
    grace = _float_env(GRACE_ENV)
    return budget + (max(0.0, grace) if grace is not None else _DEFAULT_GRACE_S)


def _account_path() -> Path:
    """The session log, else ``<log_dir>/kernel-shutdown-deadline.log``."""
    try:
        from backend.core.session_log import active_path

        path = active_path()
        if path is not None:
            return Path(path)
    except Exception:  # noqa: BLE001
        pass
    from backend.core.host_platform import log_dir

    return log_dir() / _FALLBACK_LOG


def _account(why: str, waited_s: float) -> None:
    """Why the process is being ended, and every thread's stack, appended to
    the account file with raw writes (no Python stream, no lock another
    thread may hold). NEVER raises."""
    try:
        path = _account_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    except Exception:  # noqa: BLE001
        return
    try:
        os.write(fd, (f"\n[ShutdownDeadline] the shutdown ({why}) has not finished after {waited_s:.0f}s: "
                      f"ending the process. Every thread, as it was:\n").encode("utf-8", "replace"))
        faulthandler.dump_traceback(fd, all_threads=True)
    except Exception:  # noqa: BLE001
        pass
    finally:
        os.close(fd)


class Deadline:
    """One deadline per process: armed once, never extended or disarmed."""

    def __init__(self, *, clock: Callable[[], float] = time.monotonic,
                 end: Callable[[int], None] = os._exit,
                 account: Callable[[str, float], None] = _account) -> None:
        self._clock, self._end, self._account = clock, end, account
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._quit = threading.Event()               # tests only: a deadline never stands down in a kernel
        self.why = ""
        self.at: Optional[float] = None

    @property
    def armed(self) -> bool:
        return self._thread is not None

    def arm(self, why: str, code: int, *, after_s: Optional[float] = None) -> bool:
        """Begin the deadline (once): *code* is the process's exit code when it
        passes. True when this call armed it. NEVER raises."""
        try:
            with self._lock:
                if self._thread is not None:
                    return False
                seconds = deadline_s() if after_s is None else max(0.0, float(after_s))
                started = self._clock()
                self.why, self.at = str(why), started + seconds
                self._thread = threading.Thread(target=self._wait, args=(started, int(code)),
                                                name="shutdown-deadline", daemon=True)
                self._thread.start()
            return True
        except Exception:  # noqa: BLE001
            return False

    def _wait(self, started: float, code: int) -> None:
        at = self.at if self.at is not None else started
        while True:
            left = at - self._clock()
            if left <= 0:
                break
            if self._quit.wait(min(left, 1.0)):
                return
        self._account(self.why, self._clock() - started)
        try:
            sys.stderr.flush()
        except Exception:  # noqa: BLE001
            pass
        self._end(code)


_deadline: Optional[Deadline] = None
_deadline_lock = threading.Lock()


def get_deadline() -> Deadline:
    global _deadline
    with _deadline_lock:
        if _deadline is None:
            _deadline = Deadline()
        return _deadline


def _tell_witness() -> None:
    from backend.core import restart_landings
    restart_landings.asked_to_stop()


def _say_asked(tell: Callable[[], None] = _tell_witness) -> None:
    """A stop was asked for: tell the witness of a boot on new code
    (``restart_landings.asked_to_stop``). On a thread of its own: this may be
    a signal handler, which must not touch a file, and the deadline's thread
    must not wait on one. NEVER raises."""
    try:
        threading.Thread(target=tell, name="shutdown-asked", daemon=True).start()
    except Exception:  # noqa: BLE001
        pass


def arm(why: str, code: int) -> bool:
    """The process's deadline, begun for a shutdown (*why*) -- once; switched
    off by ``JARVIS_SHUTDOWN_DEADLINE_ENABLED=false``. NEVER raises."""
    _say_asked()
    if not enabled():
        return False
    return get_deadline().arm(why, code)


__all__ = ["Deadline", "arm", "deadline_s", "enabled", "get_deadline"]
