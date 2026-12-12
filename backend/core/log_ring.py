"""
log_ring - the last records the process logged, kept in memory.

WHY
---
What a running kernel has just said was only ever where its stdout went. A
kernel started from a terminal says it to that terminal; one started by a
launcher says it to whatever file the launcher chose, if it chose one. Asked
"what went wrong?" five minutes into a run, the answer depended on how the
process had been launched -- and for a plain ``python3 unified_supervisor.py``
there was nothing to read at all (2026-11-09: a boot reported as "full of
errors" could not be examined; every earlier diagnosis in that session had
needed ``> file 2>&1`` remembered at launch).

WHAT
----
One ``logging.Handler`` on the root logger holding the last N records
(``JARVIS_LOG_RING_SIZE``) in a ``collections.deque``:

* every stdlib record any module emits reaches it by propagation -- no
  module is taught about it;
* a line that never became a record (``UnifiedLogger`` printing to a
  terminal) is handed to :meth:`LogRing.note`, so the ring holds the same
  lines whichever way they were shown;
* a record is DETACHED before it is kept: its message is resolved, its
  traceback formatted into text, and ``exc_info`` / ``args`` dropped. The
  stack trace survives; the frames, locals and arguments it would have
  pinned in memory for the life of the ring do not;
* :meth:`LogRing.export` / :meth:`LogRing.dump` give the records (filtered by
  level, age, count) as plain data or as a JSON-lines file, on request -- the
  kernel serves this over its IPC socket (``--dump-logs``) -- and
  :meth:`LogRing.dump_at_exit` writes them once more when the process ends,
  so a kernel that died still left its last words;
* :func:`flush_on_request` is the same dump, SYNCHRONOUS and loop-free, for
  the one case IPC cannot serve: an event loop that is not running its
  callbacks. ``kill -USR1 <pid>`` reaches it (``backend.core.fault_reporting``
  arms the signal) and it also writes every thread's stack beside the ring
  (``kernel_stacks_<pid>.txt``), which is what says WHERE the loop is stuck.

Standard library only; safe to install at import time. Emitting never
raises and never logs (a handler that logged would feed itself).
"""
from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import atexit
import collections
import faulthandler
import json
import logging
import os
import threading
import time
import traceback
from pathlib import Path
from typing import Any, Deque, Dict, List, Optional, Union

RING_SIZE_ENV = "JARVIS_LOG_RING_SIZE"
RING_DIR_ENV = "JARVIS_LOG_RING_DIR"
_DEFAULT_SIZE = 1000


def ring_capacity() -> int:
    """``JARVIS_LOG_RING_SIZE``: records kept (default 1000). A value that is
    not a positive integer is the default."""
    raw = (os.environ.get(RING_SIZE_ENV) or "").strip()
    try:
        value = int(raw) if raw else _DEFAULT_SIZE
    except ValueError:
        return _DEFAULT_SIZE
    return value if value > 0 else _DEFAULT_SIZE


def dump_dir() -> Path:
    """Where dumps are written: ``JARVIS_LOG_RING_DIR``, else ``~/.jarvis/logs``."""
    raw = (os.environ.get(RING_DIR_ENV) or "").strip()
    return Path(raw).expanduser() if raw else _state_dirs().data_dir / "logs"


def default_dump_path(pid: Optional[int] = None) -> Path:
    """This process's dump file (one per process: a later kernel never
    overwrites what an earlier one left)."""
    return dump_dir() / f"kernel_log_ring_{pid if pid is not None else os.getpid()}.jsonl"


def level_number(level: Union[int, str, None]) -> int:
    """A level given as a number or a name (``"error"``); unknown: 0 (everything)."""
    if level is None or level == "":
        return 0
    if isinstance(level, int):
        return level
    text = str(level).strip()
    if text.lstrip("-").isdigit():
        return int(text)
    value = getattr(logging, text.upper(), None)      # logging.ERROR, logging.WARNING, ...
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


class LogRing(logging.Handler):
    """The last ``capacity`` log records of this process, detached."""

    def __init__(self, capacity: Optional[int] = None) -> None:
        super().__init__(level=logging.NOTSET)
        self.capacity = capacity if capacity and capacity > 0 else ring_capacity()
        self._records: Deque[logging.LogRecord] = collections.deque(maxlen=self.capacity)
        # Re-entrant: a flush asked for by a signal runs in the main thread
        # BETWEEN two bytecodes of whatever it was doing -- possibly `emit`,
        # holding this lock. A plain lock would deadlock the flush on itself.
        self._ring_lock = threading.RLock()
        self.seen = 0
        self._exit_path: Optional[Path] = None
        self._traceback = logging.Formatter()

    # -- taking records ---------------------------------------------------

    def _detached(self, record: logging.LogRecord) -> logging.LogRecord:
        """A copy that holds text only: nothing it references can keep a
        frame, a local or an argument object alive."""
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 -- a bad format string is still a line worth keeping
            message = f"{record.msg!r} % {record.args!r}"
        exc_text = record.exc_text
        if not exc_text and record.exc_info:
            try:
                exc_text = self._traceback.formatException(record.exc_info)
            except Exception:  # noqa: BLE001
                exc_text = "".join(traceback.format_exception_only(*record.exc_info[:2]))
        stack = record.stack_info
        kept = logging.LogRecord(record.name, record.levelno, record.pathname, record.lineno, message, None, None,
                                 record.funcName, stack)
        kept.created, kept.msecs, kept.relativeCreated = record.created, record.msecs, record.relativeCreated
        kept.thread, kept.threadName = record.thread, record.threadName
        kept.process, kept.processName = record.process, record.processName
        kept.exc_text = exc_text or None
        return kept

    def emit(self, record: logging.LogRecord) -> None:
        try:
            kept = self._detached(record)
            with self._ring_lock:
                self._records.append(kept)
                self.seen += 1
        except Exception:  # noqa: BLE001 -- the ring must never be why a log call failed
            pass

    def note(self, name: str, level: int, message: str, *, exc_text: Optional[str] = None) -> None:
        """A line that was shown without becoming a stdlib record."""
        try:
            kept = logging.LogRecord(name, level, "", 0, str(message), None, None)
            kept.exc_text = exc_text
            with self._ring_lock:
                self._records.append(kept)
                self.seen += 1
        except Exception:  # noqa: BLE001
            pass

    # -- giving them back ---------------------------------------------------

    def records(self, *, min_level: Union[int, str, None] = None, since: Optional[float] = None,
                limit: Optional[int] = None) -> List[logging.LogRecord]:
        """The kept records, oldest first: at or above *min_level*, created
        at or after *since* (epoch seconds), the last *limit* of those."""
        floor = level_number(min_level)
        with self._ring_lock:
            snapshot = list(self._records)
        out = [r for r in snapshot if r.levelno >= floor and (since is None or r.created >= since)]
        return out[-limit:] if limit and limit > 0 else out

    @staticmethod
    def as_dict(record: logging.LogRecord) -> Dict[str, Any]:
        d: Dict[str, Any] = {"ts": record.created, "level": record.levelname, "logger": record.name,
                             "msg": record.msg, "pid": record.process, "thread": record.threadName}
        if record.pathname:
            d["where"] = f"{record.pathname}:{record.lineno} in {record.funcName}"
        if record.exc_text:
            d["exc"] = record.exc_text
        if record.stack_info:
            d["stack"] = record.stack_info
        return d

    def export(self, **filters: Any) -> List[Dict[str, Any]]:
        """:meth:`records` as plain, JSON-serialisable data."""
        return [self.as_dict(r) for r in self.records(**filters)]

    def status(self) -> Dict[str, Any]:
        with self._ring_lock:
            snapshot = list(self._records)
        by_level: Dict[str, int] = {}
        for r in snapshot:
            by_level[r.levelname] = by_level.get(r.levelname, 0) + 1
        return {"capacity": self.capacity, "held": len(snapshot), "seen": self.seen,
                "dropped": max(0, self.seen - len(snapshot)), "by_level": by_level,
                "with_traceback": sum(1 for r in snapshot if r.exc_text),
                "oldest": snapshot[0].created if snapshot else None,
                "newest": snapshot[-1].created if snapshot else None}

    def dump(self, path: Union[str, Path, None] = None, **filters: Any) -> Dict[str, Any]:
        """Write the records as JSON lines (atomically: a reader never sees
        half a file) and say where, and what is in it. Blocking file I/O: a
        caller on an event loop runs it in a thread."""
        target = Path(path).expanduser() if path else default_dump_path()
        rows = self.export(**filters)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            for row in rows:
                f.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        os.replace(tmp, target)
        return {"path": str(target), "records": len(rows), "written_at": time.time(),
                "errors": sum(1 for r in rows if level_number(r["level"]) >= logging.ERROR),
                "tracebacks": sum(1 for r in rows if "exc" in r), **self.status()}

    def dump_at_exit(self, path: Union[str, Path, None] = None) -> Path:
        """Write the ring once more when this process ends (idempotent; the
        last call's *path* wins). A process that is killed outright (SIGKILL)
        cannot; everything else leaves its last records behind."""
        first = self._exit_path is None
        self._exit_path = Path(path).expanduser() if path else default_dump_path()
        if first:
            atexit.register(self._dump_on_exit)
        return self._exit_path

    def _dump_on_exit(self) -> None:
        try:
            if self._exit_path is not None:
                self.dump(self._exit_path)
        except Exception:  # noqa: BLE001 -- the interpreter is going away
            pass


_RING: Optional[LogRing] = None
_INSTALL_LOCK = threading.Lock()
_FLUSHING = threading.Lock()


def stacks_path(pid: Optional[int] = None) -> Path:
    """Where a requested flush writes every thread's stack, beside the ring."""
    return dump_dir() / f"kernel_stacks_{pid if pid is not None else os.getpid()}.txt"


def flush_on_request(source: str = "") -> Optional[Dict[str, Any]]:
    """Write the ring -- and every thread's stack -- to this process's files,
    NOW, in the calling thread. No event loop, no logging, no waiting: this
    is what runs when the loop that would have served ``--dump-logs`` is the
    thing that is stuck. Called from a signal handler (the main thread,
    between two bytecodes) and from a watcher thread (when the main thread
    is not executing bytecodes at all); whichever comes second while the
    first is still writing does nothing. NEVER raises."""
    ring = _RING
    if ring is None or not _FLUSHING.acquire(blocking=False):
        return None
    try:
        ring.note("jarvis.log_ring", logging.WARNING,
                  f"log ring flushed on request ({source or 'signal'}): the event loop may not be serving IPC")
        out = ring.dump()
        try:
            target = stacks_path()
            with open(target, "w", encoding="utf-8") as f:
                f.write(f"# every thread of pid {os.getpid()} at {time.strftime('%Y-%m-%d %H:%M:%S')} "
                        f"(requested via {source or 'signal'})\n")
                f.flush()
                faulthandler.dump_traceback(file=f, all_threads=True)
            out["stacks"] = str(target)
        except Exception:  # noqa: BLE001 -- the ring is written either way
            pass
        try:
            # And where the operator is looking. Taken HERE, with the GIL
            # held: the signal's C-level handler dumps only its own thread,
            # because walking the others without the GIL can crash the process.
            faulthandler.dump_traceback(all_threads=True)
        except Exception:  # noqa: BLE001 -- no stderr fileno
            pass
        return out
    except Exception:  # noqa: BLE001
        return None
    finally:
        _FLUSHING.release()


def get_log_ring() -> Optional[LogRing]:
    """The installed ring, or None before :func:`install`."""
    return _RING


def install(logger: Optional[logging.Logger] = None) -> LogRing:
    """Attach the process's ring to *logger* (the root logger). Idempotent:
    one ring, attached once, however many times and from wherever it is
    asked for."""
    global _RING
    target = logger if logger is not None else logging.getLogger()
    with _INSTALL_LOCK:
        if _RING is None:
            _RING = LogRing()
        if _RING not in target.handlers:
            target.addHandler(_RING)
        return _RING


def uninstall() -> None:
    """Testing seam: detach and forget the ring."""
    global _RING
    with _INSTALL_LOCK:
        if _RING is not None:
            for name in [None, *list(logging.root.manager.loggerDict)]:
                lg = logging.getLogger(name)
                if _RING in lg.handlers:
                    lg.removeHandler(_RING)
        _RING = None


__all__ = ["LogRing", "RING_DIR_ENV", "RING_SIZE_ENV", "default_dump_path", "dump_dir", "flush_on_request",
           "get_log_ring", "install", "level_number", "ring_capacity", "stacks_path", "uninstall"]
