"""
Supervisor IPC — Unix Domain Socket client-server multiplexing (v293.0).

Implements the Control Plane / UI Plane distinction described in the Unified
Control Plane engineering directive:

  Control Plane (daemon):
    - Binds ~/.jarvis/supervisor.sock
    - Broadcasts structured events (logs, health snapshots, status changes)
      to every connected client over newline-delimited JSON

  UI Plane (terminal client):
    - Connects to the socket if a daemon is already running
    - Renders the live event stream with ANSI formatting on TTY,
      or plain JSON when stdout is a pipe / launchd log file

Wire protocol:
  daemon → client:  {"type": "log"|"health"|"status"|"shutdown", ...}
  client → daemon:  {"cmd": "ping"|"shutdown"|"status"}

Usage (called from unified_supervisor.py main()):
  ipc = SupervisorIPC()
  is_daemon = ipc.try_bind_sync()      # sync probe, no asyncio needed
  if not is_daemon:
      asyncio.run(ipc.attach_as_client())
      sys.exit(0)
  # else: we are the daemon — bind async server in async_main, wire log handler
"""

from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import asyncio
import contextlib
import json
import logging
import os
import signal
import socket as _socket_mod
import sys
import time
from pathlib import Path
from typing import Callable, Iterator, Optional, Set

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SOCKET_PATH: Path = _state_dirs().data_dir / "supervisor.sock"

# ANSI escape codes for TTY rendering
_RESET   = "\033[0m"
_BOLD    = "\033[1m"
_DIM     = "\033[2m"
_RED     = "\033[91m"
_YELLOW  = "\033[93m"
_GREEN   = "\033[92m"
_CYAN    = "\033[96m"
_BLUE    = "\033[94m"
_MAGENTA = "\033[95m"
_WHITE   = "\033[97m"

_LEVEL_COLORS = {
    "DEBUG":    _DIM + _WHITE,
    "INFO":     _CYAN,
    "WARNING":  _YELLOW,
    "ERROR":    _RED,
    "CRITICAL": _BOLD + _RED,
}

_TYPE_COLORS = {
    "health":   _GREEN,
    "status":   _BLUE,
    "shutdown": _MAGENTA,
}


# ---------------------------------------------------------------------------
# Event rendering
# ---------------------------------------------------------------------------

def _render_event(event: dict, color: bool) -> None:
    """Render a structured daemon event to stdout."""
    etype = event.get("type", "log")
    ts    = event.get("ts", time.time())
    ts_str = time.strftime("%H:%M:%S", time.localtime(ts))

    if etype == "log":
        from backend.core.console_view import render, shows
        level  = event.get("level", "INFO")
        logger = event.get("logger", "")
        msg    = event.get("msg", "")
        tone   = event.get("tone")
        levelno = logging.getLevelName(level)
        # The viewer shows what the daemon's terminal shows; a pipe (no
        # colour) still receives every event, as before.
        if color and not shows(levelno if isinstance(levelno, int) else logging.INFO, tone):
            return
        if color and tone:
            print(render(msg, tone, suffix=event.get("suffix", ""), body=event.get("body", "")),
                  flush=True)
        elif color:
            lc = _LEVEL_COLORS.get(level, _WHITE)
            print(f"{_DIM}{ts_str}{_RESET} {lc}{level:<8}{_RESET} {_DIM}{logger}{_RESET} {msg}",
                  flush=True)
        else:
            print(json.dumps(event), flush=True)

    elif etype == "health":
        components = event.get("components", {})
        if color:
            parts = []
            for name, state in components.items():
                sc = _GREEN if state in ("healthy", "ready") else _YELLOW if state == "degraded" else _RED
                parts.append(f"{name}={sc}{state}{_RESET}")
            print(f"{_DIM}{ts_str}{_RESET} {_GREEN}[health]{_RESET} " + "  ".join(parts),
                  flush=True)
        else:
            print(json.dumps(event), flush=True)

    elif etype == "status":
        phase = event.get("phase", "")
        pid   = event.get("pid", "")
        if color:
            print(f"{_DIM}{ts_str}{_RESET} {_BLUE}[status]{_RESET} "
                  f"phase={_BOLD}{phase}{_RESET}  pid={pid}", flush=True)
        else:
            print(json.dumps(event), flush=True)

    elif etype == "shutdown":
        if color:
            print(f"{_DIM}{ts_str}{_RESET} {_MAGENTA}[shutdown]{_RESET} "
                  f"{event.get('reason', 'daemon exiting')}", flush=True)
        else:
            print(json.dumps(event), flush=True)

    else:
        # Unknown event type — passthrough
        if color:
            print(f"{_DIM}{ts_str}{_RESET} {event}", flush=True)
        else:
            print(json.dumps(event), flush=True)


# ---------------------------------------------------------------------------
# IPC log handler — broadcasts all Python log records to connected clients
# ---------------------------------------------------------------------------

class _IPCLogHandler(logging.Handler):
    """Logging handler that forwards records to the IPC broadcast channel."""

    def __init__(self, ipc: "SupervisorIPC") -> None:
        super().__init__()
        self._ipc = ipc

    def emit(self, record: logging.LogRecord) -> None:
        try:
            if getattr(record, "console_only", False):
                return  # a view action of this terminal, not an event of the daemon
            event: dict = {
                "type":   "log",
                "ts":     record.created,
                "level":  record.levelname,
                "logger": record.name,
                "msg":    record.getMessage(),
            }
            # A narrative line (backend/core/console_view) stays one for the
            # viewer, which applies the same view as the daemon's terminal.
            tone = getattr(record, "console_tone", None)
            if tone:
                event["tone"] = tone
                event["suffix"] = getattr(record, "console_suffix", "") or ""
                event["body"] = getattr(record, "console_body", "") or ""
            # Run in the supervisor's event loop without blocking the caller
            loop = self._ipc._loop
            if loop is not None and loop.is_running():
                asyncio.run_coroutine_threadsafe(self._ipc.broadcast(event), loop)
        except Exception:
            pass  # Never let a log handler crash the supervisor


# ---------------------------------------------------------------------------
# Viewer role
# ---------------------------------------------------------------------------

@contextlib.contextmanager
def viewer_signals() -> Iterator[None]:
    """
    Give Ctrl+C back to the Python default while this process only watches
    or waits on a daemon.

    Importing the kernel installs its shutdown machinery on SIGINT (the
    central SignalDispatcher, with shutdown_hook's forensic handler on it)
    before main() knows whether this process will BE the kernel. In a
    process that is only watching, that machinery swallowed Ctrl+C: asyncio
    never saw the interrupt, the watch could not be detached, and each press
    dumped kernel shutdown diagnostics. With the default handler restored,
    ``asyncio.run`` takes Ctrl+C as a cancellation of the watch. The
    previous handlers come back on exit, so a launch that goes on to become
    the kernel (after a handover) still has them.
    """
    saved = {}
    for name in ("SIGINT", "SIGBREAK"):          # SIGBREAK: Ctrl+Break on Windows
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            saved[sig] = signal.signal(sig, signal.default_int_handler)
        except (ValueError, OSError):
            pass                                  # not the main thread: nothing to own
    try:
        yield
    finally:
        for sig, handler in saved.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError, TypeError):
                pass


@contextlib.contextmanager
def _owner_hangs_up() -> Iterator[None]:
    """While a viewer that ran --restart watches: its terminal closing (SIGHUP)
    stops the kernel it started (``daemon_handover.ask_owned_kernel_to_stop``),
    then ends the viewer as a hang-up would. A viewer that only attached keeps
    the default. The previous handler comes back on exit."""
    hup = getattr(signal, "SIGHUP", None)
    from backend.core import daemon_handover
    if hup is None or daemon_handover.owned_runner() is None:
        yield
        return

    def hung_up(signum: int, _frame: object) -> None:
        daemon_handover.ask_owned_kernel_to_stop(signal.SIGTERM)
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    try:
        saved = signal.signal(hup, hung_up)
    except (ValueError, OSError):                 # not the main thread: nothing to own
        yield
        return
    try:
        yield
    finally:
        try:
            signal.signal(hup, saved)
        except (ValueError, OSError, TypeError):
            pass


# ---------------------------------------------------------------------------
# Main IPC class
# ---------------------------------------------------------------------------

class SupervisorIPC:
    """
    Unix Domain Socket IPC for the JARVIS supervisor.

    Lifecycle:
      1. Call try_bind_sync() synchronously to test whether a daemon is
         already running before entering an asyncio event loop.
      2a. If NOT daemon: call asyncio.run(attach_as_client()) — blocks until
          the daemon exits or the user presses Ctrl+C.
      2b. If daemon: call await start_server() once the asyncio loop is
          running, then install_log_handler() to wire the broadcast channel
          into Python's logging system.
      3. Call await close() during graceful shutdown.
    """

    def __init__(self) -> None:
        self._clients: Set[asyncio.StreamWriter] = set()
        self._server: Optional[asyncio.Server] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        # The daemon's own way to stop (the kernel's request_shutdown); a
        # stream ``shutdown`` used to set a process-wide flag the kernel never
        # waited on, so "asked over the stream" stopped nothing.
        self._shutdown_handler: Optional[Callable[[str], object]] = None
        #: Clients that asked for this process's operator keys (``keys``):
        #: told the table whenever it changes.
        self._key_subscribers: Set[asyncio.StreamWriter] = set()
        self._is_tty: bool = False
        try:
            self._is_tty = os.isatty(sys.stdout.fileno())
        except Exception:
            self._is_tty = False

    def set_shutdown_handler(self, handler: Optional[Callable[[str], object]]) -> None:
        """What a client's ``{"cmd": "shutdown"}`` calls, with its origin."""
        self._shutdown_handler = handler

    # ------------------------------------------------------------------
    # Sync probe (called BEFORE asyncio.run)
    # ------------------------------------------------------------------

    def try_bind_sync(self) -> bool:
        """
        Synchronously check whether a daemon socket already exists and is live.

        Returns True  → this process should become the daemon (socket was
                         stale or absent; stale file removed).
        Returns False → a live daemon exists; caller should attach as client.
        """
        sock_path = str(SOCKET_PATH)

        if SOCKET_PATH.exists():
            # Try connecting — if it succeeds the daemon is live
            from backend.core.portable_ipc import connect_unix_sync
            try:
                connect_unix_sync(sock_path, timeout=1.0).close()
                return False  # Live daemon found
            except (ConnectionRefusedError, OSError):
                # Stale socket — remove it so we can bind
                try:
                    SOCKET_PATH.unlink(missing_ok=True)
                except OSError:
                    pass
                return True
        return True

    # ------------------------------------------------------------------
    # Daemon path: start server and accept clients
    # ------------------------------------------------------------------

    async def start_server(self) -> None:
        """Bind the UDS and start accepting client connections (daemon only)."""
        self._loop = asyncio.get_running_loop()
        SOCKET_PATH.parent.mkdir(parents=True, exist_ok=True)
        # Remove any leftover socket file (should have been cleaned by try_bind_sync,
        # but defend against races in multi-instance edge cases)
        try:
            SOCKET_PATH.unlink(missing_ok=True)
        except OSError:
            pass
        self._server = await asyncio.start_unix_server(
            self._handle_client, path=str(SOCKET_PATH)
        )
        from backend.core.console_view import watch_keys
        watch_keys(self._keys_changed)
        logging.getLogger(__name__).info(
            "[IPC] Daemon socket bound at %s", SOCKET_PATH
        )

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        """Handle a single connected client: read commands, keep writing events."""
        self._clients.add(writer)
        try:
            while not reader.at_eof():
                try:
                    raw = await asyncio.wait_for(reader.readline(), timeout=30.0)
                except asyncio.TimeoutError:
                    # Send a keepalive ping so idle clients don't time out
                    await self._write_event(writer, {"type": "ping", "ts": time.time()})
                    continue

                if not raw:
                    break

                try:
                    cmd = json.loads(raw.decode().strip())
                    await self._handle_command(cmd, writer)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    pass  # Ignore malformed commands

        except (ConnectionResetError, BrokenPipeError, asyncio.IncompleteReadError):
            pass
        finally:
            self._clients.discard(writer)
            self._key_subscribers.discard(writer)
            from backend.core.console_view import set_remote_listener
            set_remote_listener(_client_id(writer), False)
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    async def _handle_command(self, cmd: dict, writer: asyncio.StreamWriter) -> None:
        action = cmd.get("cmd", "")
        if action in ("keys", "keys_listening", "key"):
            await self._handle_key_command(action, cmd, writer)
        elif action == "ping":
            await self._write_event(writer, {"type": "pong", "ts": time.time()})
        elif action == "status":
            from backend.core.async_offload import call_off_loop
            from backend.core.daemon_handover import code_identity
            await self._write_event(writer, {
                "type": "status_response",
                "ts":   time.time(),
                "pid":  os.getpid(),
                # What this daemon runs, so a launch from a newer checkout
                # replaces it instead of attaching (daemon_handover). On the
                # offload pool, not asyncio's default executor: a busy boot
                # queued this cheap read for 14.7 s behind unrelated work and
                # the launcher attached to the old kernel (2026-10-15).
                "code": await call_off_loop(code_identity),
            })
        elif action == "shutdown":
            handler = self._shutdown_handler
            if handler is not None:
                try:
                    handler("stream")
                except Exception:  # noqa: BLE001 -- a client cannot crash the daemon
                    logging.getLogger(__name__).warning(
                        "[SupervisorIPC] shutdown handler failed", exc_info=True)
            # The process-wide flag too, for what waits on it.
            try:
                from backend.core.shutdown_event import get_shutdown_event
                get_shutdown_event().set()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Operator keys for attached terminals (console_view)
    # ------------------------------------------------------------------

    async def _handle_key_command(self, action: str, cmd: dict, writer: asyncio.StreamWriter) -> None:
        """An attached terminal's keys: ``keys`` subscribes it to this
        process's operator keys (answered with the table now); ``keys_listening``
        says whether its keyboard answers them; ``key`` presses one -- with
        the terminal it came from -- off the loop (an action may read files)."""
        from backend.core import console_view as cv
        if action == "keys":
            self._key_subscribers.add(writer)
            await self._write_event(writer, _keys_event())
        elif action == "keys_listening":
            cv.set_remote_listener(_client_id(writer), bool(cmd.get("on")))
        elif action == "key":
            from backend.core.async_offload import call_off_loop
            await call_off_loop(cv.press_operator_key, str(cmd.get("key") or ""), origin=str(cmd.get("tty") or ""))

    def _keys_changed(self) -> None:
        """console_view's watcher: from any thread, tell the subscribers."""
        loop = self._loop
        if loop is None or loop.is_closed() or not self._key_subscribers:
            return
        try:
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self._send_keys()))
        except RuntimeError:
            pass                                    # the loop is closing

    async def _send_keys(self) -> None:
        event = _keys_event()
        dead = {w for w in list(self._key_subscribers) if not await self._write_event(w, event)}
        self._key_subscribers -= dead

    async def broadcast(self, event: dict) -> None:
        """Broadcast a structured event to all connected clients."""
        if not self._clients:
            return
        dead: Set[asyncio.StreamWriter] = set()
        for writer in list(self._clients):
            if not await self._write_event(writer, event):
                dead.add(writer)
        self._clients -= dead

    @staticmethod
    async def _write_event(writer: asyncio.StreamWriter, event: dict) -> bool:
        """Write one newline-delimited JSON event. Returns False if write failed."""
        try:
            writer.write((json.dumps(event) + "\n").encode())
            await writer.drain()
            return True
        except (ConnectionResetError, BrokenPipeError, OSError):
            return False

    def install_log_handler(self, min_level: int = logging.INFO) -> None:
        """
        Install a logging.Handler on the root logger that forwards all records
        at or above min_level to every connected IPC client.
        Call this once the asyncio loop is running (after start_server).
        """
        handler = _IPCLogHandler(self)
        handler.setLevel(min_level)
        logging.getLogger().addHandler(handler)

    async def broadcast_health(self, components: dict) -> None:
        """Convenience: broadcast a health snapshot."""
        await self.broadcast({"type": "health", "ts": time.time(), "components": components})

    async def broadcast_status(self, phase: str) -> None:
        """Convenience: broadcast a phase transition."""
        await self.broadcast({"type": "status", "ts": time.time(),
                               "phase": phase, "pid": os.getpid()})

    async def broadcast_shutdown(self, reason: str = "graceful") -> None:
        """Notify all clients the daemon is exiting, then drain connections."""
        await self.broadcast({"type": "shutdown", "ts": time.time(), "reason": reason})
        # Give clients a moment to receive the shutdown event
        await asyncio.sleep(0.2)

    # ------------------------------------------------------------------
    # Client path: connect and stream events to terminal
    # ------------------------------------------------------------------

    def attach(self) -> int:
        """
        Watch the running daemon from this process until it exits or the
        user presses Ctrl+C. The blocking entry point for a launch that found
        a daemon -- or a restart in progress: it declares the process a viewer
        first (``viewer_signals``, CLI-only mode), so Ctrl+C detaches instead
        of running the kernel's shutdown machinery, and exiting cleans up
        nothing it does not own.
        """
        from backend.core.process_roles import VIEWER, declare_role
        from backend.core.resilience.graceful_shutdown import set_cli_only_mode
        set_cli_only_mode(True)   # a viewer started nothing, so it cleans up nothing
        declare_role(VIEWER)      # ...and no kernel's cleanup takes it for an orphan
        from backend.core import daemon_handover
        stopping = False
        with viewer_signals(), _owner_hangs_up():
            try:
                outcome = asyncio.run(self.follow())
            except KeyboardInterrupt:
                outcome = "stopped"
                # The terminal that ran --restart owns that kernel: Ctrl+C
                # stops it, and this goes on following its shutdown (a second
                # Ctrl+C only stops watching). Any other viewer just detaches.
                if daemon_handover.ask_owned_kernel_to_stop(signal.SIGINT) is not None:
                    stopping = True
                    self._say("Stopping JARVIS (this terminal started it). Ctrl+C again only stops watching.")
                    try:
                        outcome = asyncio.run(self.follow())
                    except KeyboardInterrupt:
                        outcome = "stopped"
        if outcome == "stopped":
            self._say("Detached — JARVIS finishes shutting down on its own." if stopping
                      else "Detached — the daemon keeps running.", dim=True)
        return 0

    def _say(self, text: str, *, dim: bool = False) -> None:
        if not self._is_tty:
            print(f"[JARVIS] {text}", flush=True)
        elif dim:
            print(f"\n{_DIM}[JARVIS] {text}{_RESET}", flush=True)
        else:
            print(f"\n{_CYAN}[JARVIS]{_RESET} {text}", flush=True)

    async def follow(self) -> str:
        """
        Watch the daemon, and the kernel that replaces it.

        A kernel that goes away during a restart (handed over, then its
        successor booting) is not the end of the watch: while a successor is
        expected (``daemon_handover.successor_expected``) the viewer waits for
        it to answer and attaches again. Returns how the watch finally ended
        (see ``relay``); ``closed`` when no daemon answered and none is coming.
        """
        from backend.core.daemon_handover import (
            settle_poll_s, await_daemon, successor_expected,
        )
        watched = False
        while True:
            if not await await_daemon(SOCKET_PATH):
                if not watched:
                    print("[JARVIS] No kernel answered, and none is starting — "
                          "its session log says why.", flush=True)
                return "closed"
            if watched:
                print(f"{_CYAN}[JARVIS]{_RESET} Following the new kernel." if self._is_tty
                      else "[JARVIS] Following the new kernel.", flush=True)
            outcome = await self.attach_as_client()
            watched = True
            if outcome == "stopped":
                return outcome
            if not await asyncio.to_thread(successor_expected):
                return outcome
            await asyncio.sleep(settle_poll_s())  # the old kernel is still letting go

    async def attach_as_client(self) -> str:
        """
        Connect to the running daemon and stream events to stdout.
        Blocks until the daemon exits or the user presses Ctrl+C; returns
        how the watch ended (see ``relay``).
        """
        from backend.core.console_view import ConsoleKeys, key_hint
        keys = ConsoleKeys()
        listening = self._is_tty and keys.start()
        if self._is_tty:
            print(f"{_CYAN}[JARVIS]{_RESET} Daemon already running — attaching to live stream. "
                  f"Press {_BOLD}Ctrl+C{_RESET} to detach (daemon keeps running)."
                  + (f" Keys: {key_hint()}." if listening else ""))
        # This keyboard is the operator's as much as the daemon's own: its
        # operator keys (voice calibration) answer here too, sent back.
        forwarder = OperatorKeyForwarder() if listening else None
        try:
            outcome = await self.relay(forwarder=forwarder)
        finally:
            if forwarder is not None:
                forwarder.detach()
            keys.stop()
        if outcome == "closed" and self._is_tty:
            print(f"\n{_DIM}[JARVIS] Daemon connection closed.{_RESET}")
        return outcome

    async def relay(
        self,
        stop_when: Optional[Callable[[], bool]] = None,
        silence_s: Optional[float] = None,
        forwarder: Optional["OperatorKeyForwarder"] = None,
    ) -> str:
        """
        Render the daemon's event stream until it ends. Returns why:
        ``shutdown`` (the daemon announced its exit), ``closed`` (the stream
        ended or could not be opened), ``stopped`` (``stop_when()`` became
        true) or ``silent`` (no event other than keepalive pings for
        ``silence_s`` seconds).
        """
        color = self._is_tty
        try:
            reader, writer = await asyncio.open_unix_connection(str(SOCKET_PATH))
        except (FileNotFoundError, ConnectionRefusedError, OSError) as exc:
            print(f"[JARVIS] Could not connect to daemon socket: {exc}", file=sys.stderr)
            return "closed"

        if forwarder is not None:
            forwarder.attach(writer)
        # Poll often enough to notice stop_when, never longer than the silence window.
        tick = min(1.0, silence_s) if silence_s else (1.0 if stop_when else None)
        quiet_since = time.monotonic()
        try:
            while True:
                if stop_when is not None and stop_when():
                    return "stopped"
                try:
                    raw = await (asyncio.wait_for(reader.readline(), timeout=tick)
                                 if tick else reader.readline())
                except asyncio.TimeoutError:
                    if silence_s and time.monotonic() - quiet_since >= silence_s:
                        return "silent"
                    continue
                if not raw:
                    return "closed"
                line = raw.decode(errors="replace").strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError:
                    print(line, flush=True)
                    quiet_since = time.monotonic()
                    continue
                if event.get("type") == "ping":
                    if silence_s and time.monotonic() - quiet_since >= silence_s:
                        return "silent"
                    continue
                quiet_since = time.monotonic()
                if event.get("type") == "keys":
                    if forwarder is not None:
                        forwarder.update(event.get("keys") or [])
                    continue
                _render_event(event, color=color)
                if event.get("type") == "shutdown":
                    return "shutdown"
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            return "closed"
        except asyncio.CancelledError:
            return "stopped"
        finally:
            try:
                writer.close()
                await writer.wait_closed()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    async def close(self) -> None:
        """Shut down the server and remove the socket file."""
        if self._server is not None:
            self._server.close()
            try:
                await self._server.wait_closed()
            except Exception:
                pass
        try:
            SOCKET_PATH.unlink(missing_ok=True)
        except OSError:
            pass
        logging.getLogger(__name__).debug("[IPC] Socket closed and unlinked.")


# ---------------------------------------------------------------------------
# Context-aware log formatter (Task 3)
# ---------------------------------------------------------------------------

def _client_id(writer: asyncio.StreamWriter) -> str:
    return f"ipc-client-{id(writer)}"


def _keys_event() -> dict:
    from backend.core.console_view import operator_keys
    return {"type": "keys", "ts": time.time(),
            "keys": [{"key": k, "name": n} for k, n in operator_keys().items()]}


class OperatorKeyForwarder:
    """An attached terminal's side of the operator keys: holds the daemon's
    table as keys of this terminal (``console_view.hold_keys``) and sends each
    press back over the stream, with this terminal's tty. The daemon answers
    only keys that are operator keys there at that moment."""

    OWNER = "attached_daemon"

    def __init__(self) -> None:
        self._writer: Optional[asyncio.StreamWriter] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._announced = False

    def attach(self, writer: asyncio.StreamWriter) -> None:
        self._writer, self._loop = writer, asyncio.get_running_loop()
        self._send({"cmd": "keys_listening", "on": True})
        self._send({"cmd": "keys"})

    def update(self, keys: list) -> None:
        from backend.core.console_view import hold_keys
        table = {str(k.get("key") or "")[:1]: (self._press(str(k.get("key") or "")[:1]), str(k.get("name") or ""))
                 for k in keys if isinstance(k, dict) and k.get("key")}
        hold_keys(self.OWNER, table)
        if table and not self._announced:
            self._announced = True
            print(f"{_DIM}[JARVIS] keys from the daemon: "
                  f"{' · '.join(f'{k} {name}' for k, (_a, name) in table.items())}{_RESET}", flush=True)

    def _press(self, key: str) -> Callable[[], None]:
        def press() -> None:
            from backend.voice_unlock.raw_tap_enrollment import controlling_tty
            loop = self._loop
            if loop is not None and not loop.is_closed():
                loop.call_soon_threadsafe(self._send, {"cmd": "key", "key": key, "tty": controlling_tty()})
        return press

    def _send(self, cmd: dict) -> None:
        writer = self._writer
        if writer is None or writer.is_closing():
            return
        try:
            writer.write((json.dumps(cmd) + "\n").encode())
        except (ConnectionResetError, BrokenPipeError, OSError):
            pass

    def detach(self) -> None:
        from backend.core.console_view import release_keys
        release_keys(self.OWNER)
        self._writer = None


class _AnsiFormatter(logging.Formatter):
    """ANSI-colored log formatter for interactive TTY sessions. A narrative
    record (backend/core/console_view) is shown as its narrative line."""

    _FMT = "%(asctime)s.%(msecs)03d  %(levelname)-8s  %(name)s  %(message)s"
    _DATE = "%H:%M:%S"

    def format(self, record: logging.LogRecord) -> str:
        from backend.core.console_view import render_record
        narrative = render_record(record)
        if narrative is not None:
            return narrative
        # An ordinary record: one line format for every writer, the
        # kernel's and a module's alike (console_view.render_plain).
        from backend.core.console_view import render_plain
        return render_plain(record)


class _JsonFormatter(logging.Formatter):
    """Structured JSON log formatter for launchd / file output."""

    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts":      record.created,
            "level":   record.levelname,
            "logger":  record.name,
            "msg":     record.getMessage(),
            "pid":     record.process,
        }
        # A narrative record (backend/core/console_view) says what kind of
        # line it is -- a finished phase, what the user asked, the answer --
        # and how long it took: what a terminal draws as its glyph and suffix.
        for key in ("console_tone", "console_suffix"):
            value = getattr(record, key, "")
            if value:
                out[key.replace("console_", "")] = value
        return json.dumps(out)


def configure_context_logging(root_level: int = logging.INFO) -> None:
    """
    Configure the root logger with a context-aware formatter (Task 3).

    TTY (interactive terminal) → the terminal VIEW (backend/core/console_view:
    the narrative plus records at the view's threshold, ANSI colored) on the
    bare console, and EVERY record into the session log through its own
    handler -- so the log stays complete however quiet the terminal is.
    Non-TTY (launchd / file redirect) → strict JSON, one object per line,
    unfiltered: there the output IS the record.

    Idempotent: a second call replaces what the first installed.
    """
    from backend.core.console_view import ConsoleFilter, WithheldRecorder, applies
    from backend.core.log_queue import QueuedSinks
    from backend.core.session_log import SessionLogHandler, console_of, session_log_handler

    # The same test UnifiedLogger applies to its own lines (console_view.applies).
    is_tty: bool = applies(sys.stdout)

    root = logging.getLogger()
    # Remove what a previous call installed (and any bare StreamHandler) to
    # avoid double-logging; a previous queue drains into its sinks first.
    for previous in [h for h in root.handlers if isinstance(h, QueuedSinks)]:
        root.removeHandler(previous)
        previous.close()
    root.handlers = [h for h in root.handlers
                     if not (isinstance(h, logging.StreamHandler)
                             and not isinstance(h, logging.FileHandler))
                     and not isinstance(h, (SessionLogHandler, WithheldRecorder))]

    # The handlers that WRITE (to the console, a pipe, the session log) run
    # on one listener thread behind a queue (core.log_queue): a thread that
    # logs -- the event loop included -- never waits for another thread's
    # write (0.61 s of a spoken turn, 2026-11-13). What only keeps records
    # in memory stays direct, in order.
    sinks: list = []
    if is_tty:
        handler = logging.StreamHandler(console_of(sys.stdout))
        handler.setFormatter(_AnsiFormatter(_AnsiFormatter._FMT, datefmt=_AnsiFormatter._DATE))
        handler.addFilter(ConsoleFilter())
        plain = logging.Formatter(_AnsiFormatter._FMT, datefmt=_AnsiFormatter._DATE)
        session = session_log_handler(sys.stdout, root_level)
        if session is not None:
            session.setFormatter(plain)
            sinks.append(session)
        # What the view leaves out, kept for the boot phases' folds.
        withheld = WithheldRecorder(root_level)
        withheld.setFormatter(plain)
        root.addHandler(withheld)
    else:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(_JsonFormatter())

    handler.setLevel(root_level)
    sinks.append(handler)
    queued = QueuedSinks(*sinks)
    queued.setLevel(root_level)
    root.addHandler(queued)
    root.setLevel(root_level)
    _route_library_output()


#: Warnings meant for the people who maintain the code (an API going away, a
#: Python version a library will stop supporting): kept in the record, at
#: INFO -- the operator cannot act on them. Every other category is a warning.
_DEVELOPER_NOTICES = (DeprecationWarning, PendingDeprecationWarning, FutureWarning, ImportWarning, ResourceWarning)

#: What a library writes to the terminal on its own, by its own documented
#: switch -- set for the kernel unless the operator set it: transformers'
#: advisory warnings ("layers were not sharded"), progress bars (tqdm draws
#: under the status region and into the session log), pygame's banner.
_LIBRARY_ENV_DEFAULTS = {
    "TRANSFORMERS_VERBOSITY": "error",
    "TQDM_DISABLE": "1",
    "PYGAME_HIDE_SUPPORT_PROMPT": "1",
}


def _warning_as_record(message, category, filename, lineno, file=None, line=None) -> None:
    """``warnings.showwarning`` for the kernel: a warning is a log record
    (logger ``py.warnings``), shown, withheld and logged like any other --
    it used to be written raw to stderr, past the terminal's view, in a
    format of its own."""
    level = logging.INFO if issubclass(category, _DEVELOPER_NOTICES) else logging.WARNING
    logging.getLogger("py.warnings").log(level, "%s: %s  (%s:%s)", category.__name__, message,
                                         os.path.basename(str(filename)), lineno)


def _route_library_output() -> None:
    """Third-party output goes through the same handlers as JARVIS's own
    (one writer on the terminal): Python warnings become records; the
    libraries that print by themselves are told not to, by their own switch."""
    import warnings
    warnings.showwarning = _warning_as_record
    for name, value in _LIBRARY_ENV_DEFAULTS.items():
        os.environ.setdefault(name, value)
