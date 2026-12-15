"""sibling_lease - one start of a sibling at a time, on every launcher (S3, 2026-11-27).

The live session of 2026-11-27 ran FOUR J-Primes. Each bring-up
(``governance/trinity_siblings``) asked "does it answer?", read "no", and
started another; only a lock inside one process serialized them, so the
kernel and the cockpit -- two processes -- each started their own, and a
start that missed its ready budget was left running while the next began.

What is shared here, per sibling key, under the runtime folder
(``state_dirs``: ``runtime/siblings/``):

* a **mutex** (``<key>.lock``, ``flock``): held from the decision to start
  until the start answers or is ended, by whichever process -- a second
  launcher waits for it (bounded, polling the evidence, never a fixed sleep)
  and then finds the sibling serving instead of starting another;
* the **lease** (``<key>.lease.json``, written atomically, ``0600``): which
  process is the start (pid, its start time, the machine's boot time),
  where it must serve (url, port), who started it (pid and start time), until
  when it may take to answer, and a nonce naming this one start. A lease is
  *live* only while its process is that very process in this boot; a lease
  whose starter is gone is a start nobody will end, and is ended here.

Python 3.9+, ``from __future__ import annotations``. Blocking: call it off
the event loop (the bring-up already runs there).
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import contextlib
import json
import logging
import os
import secrets
import threading
import time
from dataclasses import MISSING, asdict, dataclass, replace
from pathlib import Path
from typing import Iterator, Optional

from backend.core import adaptive_poll

try:
    import fcntl as _fcntl
except ImportError:  # pragma: no cover -- Windows: no flock; the lease is advisory there
    _fcntl = None

logger = logging.getLogger(__name__)

SCHEMA = "sibling_lease.1"
FOLDER = ("siblings",)
#: The first pause while waiting for another launcher's start; the pauses
#: double from here (``adaptive_poll``).
_FIRST_PAUSE_S = 0.05


@dataclass(frozen=True)
class Lease:
    """One start of a sibling."""

    key: str
    pid: int                 # the start's process (the tether: its tree is the sibling)
    started: float           # that process's own start time (psutil create_time)
    boot: float              # the machine's boot time when it was written
    url: str
    port: Optional[int]
    owner_pid: int           # the launcher that started it
    owner_started: float
    ready_by: float          # wall clock: when its ready budget ends
    nonce: str
    #: It answered where it must serve. A start that has served is a running
    #: sibling (never ended for being slow); one that never has, past its
    #: ready budget, is a start that failed.
    served: bool = False

    def said(self) -> str:
        return (f"{self.key} start PID {self.pid} for {self.url} by PID {self.owner_pid}"
                f" (nonce {self.nonce[:8]})")


def folder() -> Path:
    return state_dirs.get().ensure("runtime", *FOLDER)


def _paths(key: str, root: Optional[Path]) -> "tuple[Path, Path]":
    base = root if root is not None else folder()
    return base / f"{key}.lease.json", base / f"{key}.lock"


def _identity(pid: int) -> Optional[float]:
    from backend.core.process_identity import process_started_at
    return process_started_at(pid)


def _boot() -> float:
    import psutil
    return float(psutil.boot_time())


def _same(a: float, b: float) -> bool:
    from backend.core.owned_process import start_resolution_s
    return abs(a - b) <= start_resolution_s()


def is_live(lease: Lease) -> bool:
    """Is the lease's process still that very process, in this boot?"""
    try:
        if round(lease.boot, 6) != round(_boot(), 6):
            return False
        now = _identity(lease.pid)
        return now is not None and _same(now, lease.started)
    except Exception:  # noqa: BLE001 -- unreadable: not shown to be live
        return False


def read(key: str, *, root: Optional[Path] = None) -> Optional[Lease]:
    """The lease written for *key*, or None (none, or unreadable -- said)."""
    path, _ = _paths(key, root)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        logger.warning("[SiblingLease] %s unreadable (%s): taken as no lease", path, exc)
        return None
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        return None
    try:
        body = {k: raw[k] for k, f in Lease.__dataclass_fields__.items() if k in raw or f.default is MISSING}
        return Lease(**body)
    except (KeyError, TypeError):
        return None


def write(lease: Lease, *, root: Optional[Path] = None) -> None:
    """Write *lease* atomically (a reader sees the old one or the new one)."""
    path, _ = _paths(lease.key, root)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    body = json.dumps({"schema": SCHEMA, **asdict(lease)})
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(body)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def clear(key: str, nonce: str, *, root: Optional[Path] = None) -> bool:
    """Remove *key*'s lease if it is still the start named *nonce* (never a
    later start's). True when it was removed. Call it holding :func:`held`."""
    current = read(key, root=root)
    if current is None or current.nonce != nonce:
        return False
    path, _ = _paths(key, root)
    with contextlib.suppress(FileNotFoundError):
        path.unlink()
    return True


def mark_served(lease: Lease, *, root: Optional[Path] = None) -> Lease:
    """*lease*, now recorded as having served (written)."""
    served = replace(lease, served=True)
    write(served, root=root)
    return served


def in_flight(lease: Optional[Lease]) -> bool:
    """A start that is running, has not yet served, and is within its ready budget."""
    return lease is not None and not lease.served and time.time() < lease.ready_by and is_live(lease)


def running_after_serving(lease: Optional[Lease]) -> bool:
    """A start that has served and is still that very process: a running
    sibling, answering now or not -- never ended or started over for being slow."""
    return lease is not None and lease.served and is_live(lease)


def new_lease(key: str, *, pid: int, url: str, port: Optional[int], ready_budget_s: float) -> Optional[Lease]:
    """The lease for the start *pid* this process just made, or None when that
    process is already gone (there is nothing to lease)."""
    started = _identity(pid)
    me = _identity(os.getpid())
    if started is None or me is None:
        return None
    return Lease(key=key, pid=int(pid), started=started, boot=_boot(), url=url, port=port,
                 owner_pid=os.getpid(), owner_started=me, ready_by=time.time() + max(ready_budget_s, 0.0),
                 nonce=secrets.token_hex(16))


@contextlib.contextmanager
def held(key: str, *, wait_s: float, root: Optional[Path] = None) -> Iterator[bool]:
    """Hold *key*'s mutex across processes, waiting up to *wait_s* for another
    launcher to let go. Yields True when held; False when the wait ran out
    (the caller then must not start the sibling). Within one process a
    ``threading`` lock already serializes bring-ups; this is the lock between
    processes."""
    if _fcntl is None:
        yield True
        return
    fcntl = _fcntl
    _, lock_path = _paths(key, root)
    fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)

    def take() -> bool:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False

    try:
        got = take() or bool(adaptive_poll.until_sync(take, budget_s=wait_s, first_pause_s=_FIRST_PAUSE_S))
        try:
            yield got
        finally:
            if got:
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


__all__ = ["FOLDER", "Lease", "SCHEMA", "clear", "folder", "held", "in_flight", "is_live", "mark_served",
           "new_lease", "read", "running_after_serving", "write"]
