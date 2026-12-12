"""
log_queue - a log record costs its emitter an enqueue; one thread does the writing.

WHY
---
2026-11-13 03:26, the first instant of a spoken turn: the event loop froze
for 0.61 s inside ``logger.info`` (``asr_context.py:359``), waiting for
``logging``'s handler lock. Another thread held it while its record was
written to stdout -- a pipe to ``tee`` and a terminal that, on a swapping
Mac, drain slowly. A ``StreamHandler`` writes on the thread that logs, under
a lock every other thread's records wait on: any thread's slow write is
every thread's stall, the event loop's included.

WHAT
----
:class:`QueuedSinks` is the stdlib ``QueueHandler``/``QueueListener`` pair
around the handlers that do I/O (the *sinks*): emitting resolves the record
(message, traceback text) and puts it on a queue -- no lock shared with a
writer -- and ONE daemon listener thread runs the sinks, in order, with
their own levels and filters.

* **Bounded** (``JARVIS_LOG_QUEUE_MAX``; 0 = unbounded): an output that
  stops draining (a terminal suspended, a full disk) costs records, never
  memory without end or a blocked emitter. What was dropped is counted and
  said, once room returns, as one WARNING record -- and the in-memory log
  ring (``core.log_ring``, a direct handler) still has every record.
* **Drains on close**: ``close()`` stops the listener after the queue is
  empty, then closes the sinks; ``logging.shutdown`` (at exit) closes this
  handler before the sinks it was built after, so the last records are
  written.
* **flush() means written**: it waits until every record queued before it
  has been through the sinks (``JARVIS_LOG_QUEUE_FLUSH_TIMEOUT_S`` at most),
  for a caller that must see its output -- a test reading the terminal, a
  process about to hand its terminal on. :func:`flush_all` does it for
  every queue on the root logger.

The kernel's console / stdout and session-log handlers sit behind one
(``supervisor_ipc.configure_context_logging``); the self-development
engine's rotating file log is one too (``headless_telemetry``).

Standard library only. Emitting never raises into the caller.
"""
from __future__ import annotations

import logging
import logging.handlers
import os
import queue
import threading
import time
from typing import Any, Optional, Sequence

CAPACITY_ENV = "JARVIS_LOG_QUEUE_MAX"
FLUSH_TIMEOUT_ENV = "JARVIS_LOG_QUEUE_FLUSH_TIMEOUT_S"
_DEFAULT_CAPACITY = 50_000
_DEFAULT_FLUSH_TIMEOUT_S = 2.0


def queue_capacity() -> int:
    """Records the queue holds before it drops (0: unbounded)."""
    raw = (os.environ.get(CAPACITY_ENV) or "").strip()
    try:
        value = int(raw) if raw else _DEFAULT_CAPACITY
    except ValueError:
        value = _DEFAULT_CAPACITY
    return max(value, 0)


def flush_timeout_s() -> float:
    raw = (os.environ.get(FLUSH_TIMEOUT_ENV) or "").strip()
    try:
        value = float(raw) if raw else _DEFAULT_FLUSH_TIMEOUT_S
    except ValueError:
        value = _DEFAULT_FLUSH_TIMEOUT_S
    return max(value, 0.0)


class QueuedSinks(logging.handlers.QueueHandler):
    """Emitters enqueue; a daemon listener thread runs *sinks*."""

    def __init__(self, *sinks: logging.Handler, capacity: Optional[int] = None) -> None:
        cap = queue_capacity() if capacity is None else max(int(capacity), 0)
        # A Queue (not a SimpleQueue) whatever the bound: the listener marks
        # each record done, which is what flush() waits on.
        record_queue: "queue.Queue[Any]" = queue.Queue(maxsize=cap)
        super().__init__(record_queue)
        self.sinks: Sequence[logging.Handler] = tuple(sinks)
        self.capacity = cap
        self.dropped = 0
        self._unreported = 0
        self._count_lock = threading.Lock()          # the drop counters only: never held across I/O
        self.listener = logging.handlers.QueueListener(record_queue, *self.sinks, respect_handler_level=True)
        self.listener.start()                        # a daemon thread: never holds the process open
        self._closed = False

    # -- emitting (any thread) ---------------------------------------------------------------
    def enqueue(self, record: logging.LogRecord) -> None:
        if self._closed:
            # No listener any more (closed, or the process is ending): written
            # here, on the caller's thread, rather than lost in a queue no
            # thread reads.
            for sink in self.sinks:
                try:
                    if record.levelno >= sink.level:
                        sink.handle(record)
                except Exception:  # noqa: BLE001 -- logging never raises into its caller
                    pass
            return
        notice = self._drop_notice()
        if notice is not None and not self._put(notice):
            with self._count_lock:
                self._unreported += 1                 # still no room: said with the next one
        if not self._put(record):
            with self._count_lock:
                self.dropped += 1
                self._unreported += 1

    def _put(self, record: logging.LogRecord) -> bool:
        try:
            self.queue.put_nowait(record)
            return True
        except queue.Full:
            return False

    def _drop_notice(self) -> Optional[logging.LogRecord]:
        """One record saying how many were dropped since the last notice."""
        with self._count_lock:
            if not self._unreported:
                return None
            count, self._unreported = self._unreported, 0
        notice = logging.LogRecord(
            "backend.core.log_queue", logging.WARNING, __file__, 0,
            f"[LogQueue] {count} log record(s) were not written: the output was not draining "
            f"(queue of {self.capacity}); the in-memory log ring still has them", None, None)
        return notice

    def flush(self, timeout: Optional[float] = None) -> bool:
        """Wait until every record queued so far has been through the sinks,
        then flush them. True when it was; False past *timeout*
        (``JARVIS_LOG_QUEUE_FLUSH_TIMEOUT_S``). Never raises. Not to be
        called on the event loop: it waits for the writer."""
        if self._closed or self.listener._thread is None:
            return True
        limit = flush_timeout_s() if timeout is None else max(float(timeout), 0.0)
        record_queue = self.queue
        done = True
        with record_queue.all_tasks_done:
            end = time.monotonic() + limit
            while record_queue.unfinished_tasks:
                left = end - time.monotonic()
                if left <= 0:
                    done = False
                    break
                record_queue.all_tasks_done.wait(left)
        for sink in self.sinks:
            try:
                sink.flush()
            except Exception:  # noqa: BLE001
                pass
        return done

    # -- the end -------------------------------------------------------------------------------
    def close(self) -> None:
        """Write what is queued, stop the listener, close the sinks. Idempotent."""
        if self._closed:
            return super().close()
        self._closed = True
        try:
            self.listener.stop()                     # enqueues its sentinel and joins: the queue drains
        except Exception:  # noqa: BLE001 -- teardown is best effort
            pass
        for sink in self.sinks:
            try:
                sink.close()
            except Exception:  # noqa: BLE001
                pass
        super().close()

    def status(self) -> dict:
        return {"capacity": self.capacity, "queued": self.queue.qsize(), "dropped": self.dropped,
                "sinks": [type(s).__name__ for s in self.sinks]}


def flush_all(timeout: Optional[float] = None) -> bool:
    """:meth:`QueuedSinks.flush` for every queue on the root logger -- and
    then the session log's own writer, which the records were handed on to
    (``session_log._LogWriter`` reads each line for secrets before the file
    has it). True when all were written in time."""
    queued = all([h.flush(timeout) for h in logging.getLogger().handlers if isinstance(h, QueuedSinks)])
    try:
        from backend.core import session_log
        return session_log.drain(timeout) and queued
    except Exception:  # noqa: BLE001 -- no session log to wait for
        return queued


__all__ = ["CAPACITY_ENV", "FLUSH_TIMEOUT_ENV", "QueuedSinks", "flush_all", "flush_timeout_s", "queue_capacity"]
