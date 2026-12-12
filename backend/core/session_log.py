"""
session_log - every kernel run leaves its full output in a file.

Run through scripts/windows/jarvis.ps1, the kernel's output was redirected to
a log; run directly (``python3.11 unified_supervisor.py``) it went to the
console only, so whatever went wrong scrolled away with nothing to read
afterwards. When this process writes to an interactive console, its stdout
and stderr are teed into ``<log_dir>/<name>-<timestamp>.log`` -- the same
directory and naming the launcher uses, so ``jarvis.ps1 logs`` finds either.
When output is already going somewhere else (a file, a pipe), the caller
chose where it goes and nothing is added.

The console keeps everything it had: ``fileno``, ``isatty``, ``buffer`` and
``encoding`` are the console's, so faulthandler and rich rendering behave
exactly as before. The file gets the same text with terminal escape
sequences removed.

The terminal's file descriptors (:func:`_adopt_terminal`): ``sys.stdout`` is
not the only way to the terminal. Native code (macOS frameworks log with
NSLog), C libraries and child processes write to file descriptors 1 and 2
directly, past every Python stream -- under a live region those lines land
ON it, the cursor moves, and the next frame leaves a second copy of the
region in the scrollback (2026-11-16: "[CoreML] Loaded model ..." glued to
the status line, the boot region drawn twice). So this process keeps the
terminal for itself -- Python's streams are moved onto the terminal's own
duplicated descriptors -- and descriptors 1 and 2 become a channel a pump
thread reads line by line into the same one stream every other writer holds.
Those lines are then above the region, and in the session log, which never
had them.

The terminal can go while the process runs (:func:`hung_up`): its window is
closed. Measured on this Mac (2026-11-18): the process is sent SIGHUP, and
from then on every write to the terminal fails at once with ``EIO``. A
shutdown is mostly writing -- each ``print`` that raised ended the step it
was in. So a terminal that is gone is written to no more, and everything
still goes to the session log: the account of the shutdown is kept where
someone can read it, and no writer fails for want of a reader.

What the file keeps is SCRUBBED (:class:`_LogWriter`). The terminal shows
what was said; the file outlives the run, so every line bound for it first
passes the one redactor memory uses (``egress_redactor.redact_text`` with its
spoken tier): a key, a code read aloud, a password said to JARVIS is not
left in a log. Reading a line for secrets takes about a quarter of a
millisecond (measured on real logs, 2026-11-22), and a line is written from
whatever thread logged it -- the event loop among them -- so the reading is
done by ONE writer thread, in order, and a writer only hands its text over.
What is still queued is written before the process ends, however it ends
short of being killed: at interpreter exit, and before ``os._exit``.
"""
from __future__ import annotations

import atexit
import codecs
import contextlib
import errno
import io
import logging
import os
import queue
import re
import select
import shutil
import socket
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, TextIO

_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\r(?!\n)")


#: The live region's writer while one is pinned below the scrollback
#: (:func:`routed_above`), else None: every line bound for the terminal goes
#: through it, so it lands above the region and the region is redrawn below.
_above: Optional[Callable[["_Terminal", str], None]] = None
_terminals: Dict[int, "_Terminal"] = {}
_terminals_lock = threading.Lock()

#: Why the terminal is gone ('' while it is there): its window was closed
#: (SIGHUP) or a write to it said so.
_gone = ""
_active_path: Optional[Path] = None
#: What a write to a terminal that is no longer there fails with.
_GONE_ERRNOS = frozenset(e for e in (getattr(errno, n, None) for n in ("EIO", "ENXIO", "EPIPE", "EBADF"))
                         if e is not None)


def hung_up(why: str) -> None:
    """The terminal is gone (*why*: its window closed, SIGHUP): it is written
    to no more, and the session log keeps everything. Safe in a signal
    handler. NEVER raises."""
    global _gone
    if not _gone:
        _gone = str(why or "the terminal is gone")


def terminal_gone() -> str:
    """Why the terminal is gone, or '' while it is there."""
    return _gone


def _write_failed(exc: BaseException) -> bool:
    """Was *exc* a write to a terminal that is no longer there? Then it is
    marked gone, and the caller carries on."""
    if isinstance(exc, OSError) and exc.errno in _GONE_ERRNOS:
        hung_up(f"a write to the terminal failed ({errno.errorcode.get(exc.errno, exc.errno)})")
        return True
    return False


def active_path() -> Optional[Path]:
    """The session log this process writes, or None."""
    return _active_path


class _Terminal(io.TextIOBase):
    """The terminal itself: the ONE stream every writer to it holds.

    A live region redrawn in place (the supervisor's status region) owns the
    bottom rows; a line written under it is overwritten by the next frame and
    leaves a copy of the region in the scrollback. The region used to find
    the writers and swap their streams -- ``sys.stdout``, ``sys.stderr`` and
    every logging ``StreamHandler`` it could reach on a logger. A handler it
    could not reach wrote under it: since the console handler moved behind
    the log queue (2026-11-13), that was every log line.

    So the writers do not change and are not searched for. Each holds this
    stream for the life of the process, and the region declares itself here
    (:func:`routed_above`): while it lives, a write is handed to it; before
    and after, it goes straight to the terminal. Nothing here is copied into
    the session log -- that is the tee's job, and the log handler's.
    """

    def __init__(self, raw: TextIO) -> None:
        super().__init__()
        self.raw = raw

    def write(self, text: str) -> int:
        text = text if isinstance(text, str) else str(text)
        if _gone:
            return len(text)                          # nobody to show it to: the log has it
        above = _above
        if above is not None:
            try:
                above(self, text)
                return len(text)
            except Exception:  # noqa: BLE001 -- a broken region never loses a line
                if _gone:
                    return len(text)
        try:
            n = self.raw.write(text)
        except OSError as exc:
            if _write_failed(exc):
                return len(text)
            raise
        return n if isinstance(n, int) else len(text)

    def flush(self) -> None:
        try:
            self.raw.flush()
        except (OSError, ValueError):
            pass

    def isatty(self) -> bool:
        return bool(getattr(self.raw, "isatty", lambda: False)())

    def fileno(self) -> int:
        return self.raw.fileno()

    def writable(self) -> bool:
        return True

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return getattr(self.raw, "encoding", "utf-8")

    @property
    def errors(self) -> Optional[str]:  # type: ignore[override]
        return getattr(self.raw, "errors", None)

    @property
    def buffer(self):  # noqa: D401 -- binary writes go to the terminal as they are
        return self.raw.buffer


def terminal_of(stream: TextIO) -> TextIO:
    """The one :class:`_Terminal` over *stream* (made on first use); *stream*
    itself when it already is one, or is not an interactive console -- a file
    or a pipe is nobody's terminal, and has no region to write above."""
    if isinstance(stream, _Terminal):
        return stream
    try:
        interactive = bool(stream) and stream.isatty()
    except (ValueError, OSError):
        interactive = False
    if not interactive:
        return stream
    with _terminals_lock:
        terminal = _terminals.get(id(stream))
        if terminal is None or terminal.raw is not stream:
            terminal = _terminals[id(stream)] = _Terminal(stream)
        return terminal


def raw_of(stream: TextIO) -> TextIO:
    """The real stream under *stream* (a tee, a terminal, or itself): what
    the live region draws on, past its own routing."""
    stream = stream.console if isinstance(stream, _Tee) else stream
    return stream.raw if isinstance(stream, _Terminal) else stream


@contextlib.contextmanager
def routed_above(writer: Callable[["_Terminal", str], None]) -> Iterator[None]:
    """While this holds, everything written to the terminal is handed to
    *writer* (the live region: it prints whole lines above itself) with the
    terminal stream it was written to. ``sys.stdout`` / ``sys.stderr`` are
    made terminal streams for the duration if a caller left them raw. One
    region at a time: a second is refused."""
    global _above
    if _above is not None:
        raise RuntimeError("the terminal already has a live region")
    saved = (sys.stdout, sys.stderr)
    for name, stream in (("stdout", saved[0]), ("stderr", saved[1])):
        if not isinstance(stream, (_Tee, _Terminal)):
            setattr(sys, name, terminal_of(stream))
    _above = writer
    try:
        yield
    finally:
        _above = None
        for name, stream, was in (("stdout", sys.stdout, saved[0]), ("stderr", sys.stderr, saved[1])):
            if isinstance(stream, _Terminal) and stream.raw is was:
                setattr(sys, name, was)


#: Written in place of a line that could not be read for secrets.
WITHHELD = "[line withheld: it could not be checked for secrets]"


def drain_budget_s() -> float:
    """How long an exit waits for the session log to be written out
    (``JARVIS_SESSION_LOG_DRAIN_S``)."""
    try:
        value = float(os.environ.get("JARVIS_SESSION_LOG_DRAIN_S", "") or 5.0)
    except ValueError:
        return 5.0
    return value if value > 0 else 5.0


def scrubbed_line(line: str) -> str:
    """*line* as the session log keeps it: terminal escapes out, and every
    secret out -- through the one redactor. A line that cannot be read is
    not kept as it was (:data:`WITHHELD`). NEVER raises."""
    line = _ANSI.sub("", line)
    if not line.strip():
        return line
    try:
        from backend.core.redaction.egress_redactor import redact_text
        clean, report = redact_text(line, spoken=True)
    except Exception:  # noqa: BLE001 -- fail closed
        return WITHHELD + ("\n" if line.endswith("\n") else "")
    if report.dropped:
        return WITHHELD + ("\n" if line.endswith("\n") else "")
    return clean


class _LogWriter:
    """The one writer of a session log file: lines in the order they were
    handed over, each scrubbed first (:func:`scrubbed_line`), on a thread of
    its own. :meth:`put` never touches the file and never waits."""

    def __init__(self, log: TextIO) -> None:
        self._log = log
        self._queue: "queue.SimpleQueue[Optional[tuple]]" = queue.SimpleQueue()
        self._state = threading.Condition()
        self._pending = 0
        self._partial: Dict[int, str] = {}           # per stream: text not yet ended by a newline
        self._thread: Optional[threading.Thread] = None
        self._pid = os.getpid()

    def put(self, source: int, text: str) -> None:
        """Hand over *text* written to stream *source* (stdout and stderr are
        each assembled into whole lines: a cue and its secret are on one line)."""
        if not text or os.getpid() != self._pid:
            return                                   # a forked child has no writer thread: it writes nothing here
        with self._state:
            self._pending += 1
            if self._thread is None:
                self._thread = threading.Thread(target=self._run, name="session-log", daemon=True)
                self._thread.start()
        self._queue.put((source, text))

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is not None:
                    self._take(*item)
            except Exception:  # noqa: BLE001 -- the log's writer outlives a line it could not write
                pass
            finally:
                with self._state:
                    self._pending -= 1
                    if self._pending <= 0:
                        self._flush_file()
                        self._state.notify_all()

    def _take(self, source: int, text: str) -> None:
        text = self._partial.pop(source, "") + text
        whole, _, rest = text.rpartition("\n")
        if rest:
            self._partial[source] = rest
        if whole or text.endswith("\n"):
            self._write("".join(scrubbed_line(line) for line in (whole + "\n").splitlines(keepends=True)))

    def _write(self, text: str) -> None:
        try:
            self._log.write(text)
        except (OSError, ValueError):                # log closed or disk full: the console still works
            pass

    def _flush_file(self) -> None:
        try:
            self._log.flush()
        except (OSError, ValueError):
            pass

    def drain(self, budget_s: Optional[float] = None, *, final: bool = False) -> bool:
        """Wait until every whole line handed over is in the file. True when
        it is; False when the budget ran out. Text with no newline yet stays
        with the writer -- its line is read for secrets when it is whole, and
        a secret must not be cut in two by a flush -- unless this is the
        *final* drain (the process is ending: what there is, is the line).
        Safe from any thread but the writer's own."""
        if os.getpid() != self._pid or threading.current_thread() is self._thread:
            return False
        deadline = time.monotonic() + (drain_budget_s() if budget_s is None else budget_s)
        with self._state:
            while self._pending > 0:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self._state.wait(left)
            if final:
                for source in list(self._partial):
                    self._write(scrubbed_line(self._partial.pop(source)))
            self._flush_file()
        return True


_writers: Dict[int, _LogWriter] = {}
_writers_lock = threading.Lock()


def _writer_of(log: TextIO) -> _LogWriter:
    """The writer of *log*: one per file, shared by every stream teed into it."""
    with _writers_lock:
        writer = _writers.get(id(log))
        if writer is None or writer._log is not log:
            writer = _writers[id(log)] = _LogWriter(log)
        return writer


def drain(budget_s: Optional[float] = None, *, final: bool = False) -> bool:
    """Write out every whole line bound for a session log (every writer);
    with *final*, the text that has no newline yet as well. True when all
    of it is in its file within the budget. NEVER raises."""
    with _writers_lock:
        writers = list(_writers.values())
    done = True
    for writer in writers:
        try:
            done = writer.drain(budget_s, final=final) and done
        except Exception:  # noqa: BLE001
            done = False
    return done


_exit_hooked = False


def _drain_at_exit() -> None:
    """Whatever ends this process short of a kill leaves its log whole: the
    interpreter's own exit (``atexit``), and ``os._exit`` -- which skips
    every finaliser, and is how a shutdown that will not end is ended."""
    global _exit_hooked
    if _exit_hooked:
        return
    _exit_hooked = True
    atexit.register(lambda: drain(final=True))
    hard_exit = os._exit

    def exit_after_the_log(code: int = 0) -> None:
        try:
            drain(final=True)
        finally:
            hard_exit(code)
    os._exit = exit_after_the_log  # type: ignore[assignment]


class _Tee(io.TextIOBase):
    """A console stream that also appends what it shows to a log file."""

    def __init__(self, console: TextIO, log: TextIO) -> None:
        self._console = terminal_of(console)
        self._log = log
        self._writer = _writer_of(log)

    def write(self, text: str) -> int:
        # The console is the terminal's one stream (terminal_of): a terminal
        # that is gone is absorbed there, and the line still reaches the log.
        n = self._console.write(text)
        self.record(text)
        return n if isinstance(n, int) else len(text)

    def record(self, text: str) -> None:
        """Append *text* to the log only (the console already has it) --
        scrubbed, by the log's one writer; this only hands it over."""
        self._writer.put(id(self), text)

    @property
    def console(self) -> TextIO:
        """The console stream underneath the tee."""
        return self._console

    def flush(self) -> None:
        # The console only: the log is flushed by its one writer whenever it
        # has written what it was handed (:func:`drain` waits for that).
        self._console.flush()

    def isatty(self) -> bool:
        return self._console.isatty()

    def fileno(self) -> int:
        return self._console.fileno()

    def writable(self) -> bool:
        return True

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return getattr(self._console, "encoding", "utf-8")

    @property
    def errors(self) -> Optional[str]:  # type: ignore[override]
        return getattr(self._console, "errors", None)

    @property
    def buffer(self):  # noqa: D401 -- binary writes go to the console only
        return self._console.buffer


def _keep() -> int:
    try:
        return max(1, int(os.environ.get("JARVIS_SESSION_LOG_KEEP", "20")))
    except ValueError:
        return 20


def _prune(directory: Path, name: str, keep: Optional[int] = None) -> None:
    keep = _keep() if keep is None else max(0, keep)
    logs = sorted(directory.glob(f"{name}-*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in logs[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


def console_of(stream: TextIO) -> TextIO:
    """The terminal under *stream*, past the session log: a tee's console,
    else the terminal stream over *stream* (itself when it is no terminal).

    For a writer whose lines reach the log another way (the console log
    handler: the log has its own handler). Still the terminal's ONE stream:
    a live region puts these lines above itself like any other. The region
    itself draws on :func:`raw_of`.
    """
    return stream.console if isinstance(stream, _Tee) else terminal_of(stream)


class SessionLogHandler(logging.Handler):
    """Every log record into the session log, whatever the terminal shows.

    The terminal is a VIEW (backend/core/console_view): it may show only
    warnings and the narrative while the log keeps every record. Records
    therefore reach the log through this handler and the terminal through
    its own handler on the bare console -- not through the tee, which would
    make the log only as complete as the terminal.
    """

    def __init__(self, tee: "_Tee", level: int = logging.NOTSET) -> None:
        super().__init__(level)
        self._tee = tee

    def emit(self, record: logging.LogRecord) -> None:
        if getattr(record, "console_only", False):
            return  # a view action: an expansion re-shows what the log already has
        try:
            self._tee.record(self.format(record) + "\n")
        except Exception:  # noqa: BLE001 -- logging never raises into its caller
            self.handleError(record)


def session_log_handler(stream: TextIO, level: int = logging.NOTSET) -> Optional[logging.Handler]:
    """A handler writing records to the session log behind *stream*, or None
    when *stream* has no session log (output already goes where the caller
    sent it)."""
    return SessionLogHandler(stream, level) if isinstance(stream, _Tee) else None


_active: Optional[_Tee] = None


# ---------------------------------------------------------------------------
# The terminal's file descriptors
# ---------------------------------------------------------------------------

def fd_routing_enabled() -> bool:
    """``JARVIS_TERMINAL_FD_ROUTING`` (default on, POSIX only)."""
    flag = (os.environ.get("JARVIS_TERMINAL_FD_ROUTING") or "true").strip().lower()
    return os.name == "posix" and flag not in ("0", "false", "no", "off")


def _fd_number(name: str, default: float, floor: float) -> float:
    try:
        return max(floor, float((os.environ.get(name) or "").strip() or default))
    except ValueError:
        return default


class _AdoptedTerminal:
    """Descriptors 1 and 2 made a channel into this process, and the pump
    that reads it (module docstring). Built by :func:`_adopt_terminal`."""

    def __init__(self, kept: Dict[int, int], reader: socket.socket) -> None:
        self._kept = kept                      # fd -> the terminal's own duplicate
        self._reader = reader
        self._sink: Optional[Callable[[str], None]] = None
        self._thread: Optional[threading.Thread] = None
        self._restored = False
        self._lock = threading.Lock()
        # Written to at restore: wakes the pump out of its wait, so it reads
        # what is left and ends, instead of being frozen mid-line when the
        # interpreter shuts its daemon threads down.
        self._wake_r, self._wake_w = os.pipe()

    def start(self, sink: Callable[[str], None]) -> None:
        """Hand every whole line that arrives to *sink* (with its newline)."""
        self._sink = sink
        self._thread = threading.Thread(target=self._pump, name="terminal-fd-pump", daemon=True)
        self._thread.start()
        atexit.register(self.restore)

    def _emit(self, text: str) -> None:
        sink = self._sink
        if sink is None or not text:
            return
        try:
            sink(text)
        except Exception:  # noqa: BLE001 -- a line that cannot be shown is still not lost: the terminal itself
            try:
                os.write(self._kept[min(self._kept)], text.encode("utf-8", "replace"))
            except OSError:
                pass

    def _pump(self) -> None:
        # A writer may leave a line unfinished (a prompt, a progress line):
        # it is said once nothing more has come for a moment.
        quiet = _fd_number("JARVIS_TERMINAL_FD_PARTIAL_S", 0.25, 0.01)
        decode = codecs.getincrementaldecoder("utf-8")("replace")
        pending = ""
        while True:
            try:
                ready, _, _ = select.select([self._reader, self._wake_r], [], [], quiet if pending else None)
            except (OSError, ValueError):
                break
            if not ready:
                self._emit(pending + "\n")
                pending = ""
                continue
            ending = self._wake_r in ready or self._restored
            data = b""
            try:
                if ending:
                    # The process is ending and descriptors 1 and 2 are the
                    # terminal's again: everything still in the channel, now.
                    self._reader.setblocking(False)
                    while True:
                        chunk = self._reader.recv(65536)
                        if not chunk:
                            break
                        data += chunk
                else:
                    data = self._reader.recv(65536)
            except (BlockingIOError, InterruptedError):
                pass                                   # drained
            except (OSError, ValueError):
                ending = True
            if not data and not ending:
                break                                  # every writer closed the channel
            *whole, pending = (pending + decode.decode(data)).split("\n")
            if whole:
                self._emit("\n".join(whole) + "\n")
            if ending:
                break
        if pending:
            self._emit(pending + "\n")

    def restore(self) -> None:
        """Give descriptors 1 and 2 back to the terminal, and have the pump
        say what was still in the channel -- THEN return (the process is
        ending). Idempotent.

        The pump is woken and JOINED: it drains the channel itself, in order,
        through the one stream. Draining here beside a pump still running
        lost lines -- the pump had taken one off the channel, was a daemon
        thread, and was frozen by the interpreter's shutdown before it wrote
        it (the last words of a process, 6 runs in 25). What a pump that
        does not end in time left behind is written straight to the
        terminal."""
        with self._lock:
            if self._restored:
                return
            self._restored = True
        for fd, kept in self._kept.items():
            try:
                os.dup2(kept, fd)                      # later writes go straight to the terminal
            except OSError:
                pass
        try:
            os.write(self._wake_w, b"\0")
        except OSError:
            pass
        pump = self._thread
        if pump is not None and pump is not threading.current_thread():
            pump.join(_fd_number("JARVIS_TERMINAL_FD_DRAIN_S", 2.0, 0.1))
        left = b""
        try:
            self._reader.setblocking(False)
            while True:
                chunk = self._reader.recv(65536)
                if not chunk:
                    break
                left += chunk
        except (OSError, ValueError):
            pass
        if left:
            try:
                os.write(self._kept[min(self._kept)], left)
            except OSError:
                pass


def _adopt_terminal() -> Optional[_AdoptedTerminal]:
    """Keep the terminal for this process's own stream: ``sys.stdout`` /
    ``sys.stderr`` move onto duplicates of the terminal's descriptors, and
    descriptors 1 and 2 -- what native code and child processes write to --
    become a channel read by :class:`_AdoptedTerminal`. None where it does
    not apply (not POSIX, switched off, stdout not a terminal) or cannot be
    done; nothing is changed then. NEVER raises.

    The channel is a socket pair with a large buffer
    (``JARVIS_TERMINAL_FD_BUFFER_BYTES``), not a pipe: the pump is a Python
    thread, and a native writer that fills the channel while holding the
    interpreter lock would wait on a reader that cannot run. A pipe holds
    64 KiB; this holds megabytes.

    faulthandler writes a crash's traceback to ``sys.stderr.fileno()`` --
    the terminal's own descriptor -- so a crash is still printed by the
    signal handler itself, not left in a channel nobody will read."""
    if not fd_routing_enabled():
        return None
    reader = writer = None
    kept: Dict[int, int] = {}
    try:
        fds = [fd for fd in (1, 2) if os.isatty(fd)]
        if 1 not in fds:
            return None
        sys.stdout.flush()
        sys.stderr.flush()
        reader, writer = socket.socketpair()
        wanted = int(_fd_number("JARVIS_TERMINAL_FD_BUFFER_BYTES", 4 * 1024 * 1024, 65536))
        for sock, option in ((writer, socket.SO_SNDBUF), (reader, socket.SO_RCVBUF)):
            try:
                sock.setsockopt(socket.SOL_SOCKET, option, wanted)
            except OSError:
                pass                              # the system's own limit stands
        streams = {1: ("stdout", sys.stdout), 2: ("stderr", sys.stderr)}
        for fd in fds:
            kept[fd] = os.dup(fd)                 # not inherited by child processes
        moved = {}
        for fd in fds:
            name, was = streams[fd]
            moved[name] = open(kept[fd], "w", buffering=1, closefd=False,  # noqa: SIM115 -- lives as long as the process
                               encoding=getattr(was, "encoding", None) or "utf-8",
                               errors=getattr(was, "errors", None) or "replace")
        for fd in fds:
            os.dup2(writer.fileno(), fd)
        writer.close()
        for name, stream in moved.items():
            setattr(sys, name, stream)
        return _AdoptedTerminal(kept, reader)
    except Exception:  # noqa: BLE001 -- the run goes on with the terminal as it was
        for sock in (reader, writer):
            try:
                if sock is not None:
                    sock.close()
            except OSError:
                pass
        return None


def terminal_size() -> os.terminal_size:
    """The size of the terminal this process draws on -- asked of the
    terminal's own descriptor (descriptor 1 may be the channel above, which
    has no size). ``(0, 0)`` when there is no terminal."""
    for stream in (sys.stdout, sys.stderr):
        try:
            return os.get_terminal_size(raw_of(stream).fileno())
        except (OSError, ValueError, AttributeError):
            continue
    return shutil.get_terminal_size(fallback=(0, 0))


def log_only(text: str) -> None:
    """Append *text* to this run's session log without showing it -- a line
    the terminal's view leaves out. Independent of what ``sys.stdout`` is at
    the moment (a live region routes it through a proxy); a no-op when the
    run has no session log."""
    if _active is not None:
        _active.record(text if text.endswith("\n") else text + "\n")


def new_session_log(name: str) -> Path:
    """A fresh ``<log_dir>/<name>-<timestamp>.log`` path (directory made, old
    logs pruned to ``JARVIS_SESSION_LOG_KEEP``) -- the one naming every
    launcher shares: the console tee below, ``jarvis.ps1 start`` (same
    pattern), and ``--restart``'s detached runner, which sends the kernel's
    output straight into it. Raises OSError when the directory cannot be made."""
    from backend.core.host_platform import log_dir

    directory = log_dir()
    directory.mkdir(parents=True, exist_ok=True)
    _prune(directory, name, keep=_keep() - 1)  # room for the one made here
    return directory / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.log"


def start_session_log(name: str) -> Optional[Path]:
    """Tee this process's console output to a new session log; return its path.

    Returns None when output is not an interactive console (it already goes
    where the caller sent it) or when no log can be opened -- a run is never
    refused for want of a log file.
    """
    if isinstance(sys.stdout, _Tee) or not (sys.stdout and sys.stdout.isatty()):
        return None
    try:
        path = new_session_log(name)
        log = open(path, "a", encoding="utf-8", errors="replace", buffering=1)  # noqa: SIM115
    except OSError as exc:
        print(f"[KERNEL] session log unavailable ({exc}); console only", file=sys.stderr)
        return None
    global _active, _active_path
    _active_path = path
    adopted = _adopt_terminal()
    sys.stdout = _active = _Tee(sys.stdout, log)
    sys.stderr = _Tee(sys.stderr, log)
    _drain_at_exit()
    if adopted is not None:
        # What native code and child processes write: the same stream as
        # every other writer -- above a live region, and in the log.
        adopted.start(_active.write)
    # Said before any logger exists (a boot that dies in its imports still
    # names its record), in the narrative's own quiet style.
    shown = str(path).replace(str(Path.home()), "~", 1)
    print(f"\033[2m· session log  {shown}\033[0m")
    return path


__all__ = ["SessionLogHandler", "WITHHELD", "active_path", "console_of", "drain", "hung_up", "log_only",
           "new_session_log", "raw_of", "scrubbed_line",
           "routed_above", "session_log_handler", "start_session_log", "terminal_gone", "terminal_of",
           "terminal_size"]
