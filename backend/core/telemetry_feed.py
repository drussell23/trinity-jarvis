"""
telemetry_feed - the kernel's TelemetryBus, served to other processes.

WHY THIS EXISTS
---------------
The live dashboard (``backend/core/tui``) ran INSIDE the kernel, as a Textual
app on a daemon thread. Textual is a terminal application: it wants the main
thread (it installs signal handlers -- off the main thread that raised
``ValueError: signal only works in main thread``, and the app died as
"Driver must be in application mode", 2026-11-10), it puts the terminal in raw
mode (so Ctrl+C reaches it as a key, not as SIGINT to the kernel), and it
owns the screen the kernel writes its own log to. A dashboard cannot share a
process with the thing it watches without taking something from it.

So the kernel stays headless and keeps its own signal handling, and the
dashboard is a separate process (``unified_supervisor.py --live-dashboard``) that
reads this feed. Ctrl+C in the dashboard ends the dashboard.

THE FEED
--------
A Unix domain socket beside the kernel's IPC socket (``telemetry.sock`` in
the kernel's locks directory), mode 0600 -- the same trust boundary as
``kernel.sock``. One JSON object per line:

    {"feed": "telemetry", "version": 1, "kernel_pid": ..., "replay": N,
     "heartbeat_s": ...}                       first line, once
    {"envelope": {...TelemetryEnvelope...}}    N replayed, then live
    {"heartbeat": <epoch>, "dropped": n}       when nothing else was sent

* The kernel is never held by a dashboard. Each client has its own bounded
  queue; when a client falls behind, its OLDEST lines are dropped (and
  counted, and the count is sent), never the kernel's bus. A write that
  cannot drain within the bound ends that client.
* A dashboard opened mid-session is not empty: the last envelopes
  (``JARVIS_TELEMETRY_FEED_REPLAY``) are replayed first.
* Liveness both ways: the kernel sends a heartbeat whenever it has been
  quiet for ``heartbeat_s``; a client that hears nothing for
  ``JARVIS_TELEMETRY_FEED_MISSED_BEATS`` heartbeats has lost the kernel (a
  wedged or stopped kernel holds the socket open and sends nothing).
* One kernel owns the socket: a socket file that a live feed answers on is
  not taken over; one nobody answers on is stale and replaced; and on stop
  the file is removed only if it is still the one this feed created.

Python 3.9+ (``asyncio.wait_for``, never ``asyncio.timeout``). NEVER raises
into the kernel.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from collections import deque
from dataclasses import fields
from pathlib import Path
from typing import Any, Deque, Dict, Optional, Set

from backend.core.module_identity import unify as _unify_module_identity

_unify_module_identity(__name__)

logger = logging.getLogger(__name__)

FEED_NAME = "telemetry"
#: The wire format's version. A client refuses a feed of another major version.
PROTOCOL_VERSION = 1
#: The socket's file name inside the kernel's locks directory.
SOCKET_NAME = "telemetry.sock"


def _env_float(name: str, default: float) -> float:
    raw = (os.environ.get(name) or "").strip()
    try:
        value = float(raw) if raw else default
    except ValueError:
        return default
    return value if value > 0 else default


def _env_int(name: str, default: int) -> int:
    return int(_env_float(name, float(default)))


def heartbeat_s() -> float:
    """``JARVIS_TELEMETRY_FEED_HEARTBEAT_S``: the longest the kernel stays
    silent on the feed (default 5 s)."""
    return _env_float("JARVIS_TELEMETRY_FEED_HEARTBEAT_S", 5.0)


def missed_beats() -> int:
    """``JARVIS_TELEMETRY_FEED_MISSED_BEATS``: heartbeats a client may miss
    before it treats the kernel as gone (default 3)."""
    return max(1, _env_int("JARVIS_TELEMETRY_FEED_MISSED_BEATS", 3))


def io_timeout_s() -> float:
    """``JARVIS_TELEMETRY_FEED_IO_TIMEOUT_S``: the bound on one connect or
    one write on the feed (default 5 s)."""
    return _env_float("JARVIS_TELEMETRY_FEED_IO_TIMEOUT_S", 5.0)


def max_line_bytes() -> int:
    """``JARVIS_TELEMETRY_FEED_MAX_LINE``: the largest line either side
    accepts (default 1 MiB). A larger envelope is not sent; it is counted."""
    return max(4096, _env_int("JARVIS_TELEMETRY_FEED_MAX_LINE", 1 << 20))


def feed_socket_path(locks_dir: Path) -> Path:
    """Where the feed listens: beside the kernel's IPC socket."""
    return Path(locks_dir) / SOCKET_NAME


# -- the wire format (both sides) ----------------------------------------------

def encode(message: Dict[str, Any]) -> bytes:
    """One feed line. Payloads are the kernel's own data: anything JSON
    cannot hold is written as its ``str``."""
    return (json.dumps(message, default=str, separators=(",", ":")) + "\n").encode("utf-8")


def encode_envelope(envelope: Any) -> bytes:
    return encode({"envelope": envelope.to_dict()})


_ENVELOPE_FIELDS: Optional[tuple] = None


def envelope_from_dict(data: Dict[str, Any]) -> Any:
    """A ``TelemetryEnvelope`` rebuilt from its wire form. Raises
    ``ValueError`` on a line that is not one (a missing field), ignores
    fields it does not know (a newer kernel may add some)."""
    global _ENVELOPE_FIELDS
    from backend.core.telemetry_contract import TelemetryEnvelope

    if _ENVELOPE_FIELDS is None:
        _ENVELOPE_FIELDS = tuple(f.name for f in fields(TelemetryEnvelope))
    if not isinstance(data, dict):
        raise ValueError("envelope is not an object")
    missing = [name for name in _ENVELOPE_FIELDS if name not in data]
    if missing:
        raise ValueError(f"envelope lacks {', '.join(missing)}")
    return TelemetryEnvelope(**{name: data[name] for name in _ENVELOPE_FIELDS})


def check_hello(hello: Any) -> Dict[str, Any]:
    """The feed's first line, validated: a socket that is not this feed, or
    a feed of another protocol major version, is refused with why."""
    if not isinstance(hello, dict) or hello.get("feed") != FEED_NAME:
        raise ValueError(f"not a JARVIS telemetry feed: {str(hello)[:120]}")
    if "refused" in hello:
        raise ConnectionRefusedError(str(hello["refused"]))
    if int(hello.get("version", -1)) != PROTOCOL_VERSION:
        raise ValueError(f"feed protocol v{hello.get('version')} (this dashboard speaks v{PROTOCOL_VERSION})")
    return hello


async def _answers(path: Path) -> bool:
    """Does a live feed answer on *path*? (Connect only; nothing is read.)"""
    try:
        _, writer = await asyncio.wait_for(asyncio.open_unix_connection(str(path)), timeout=io_timeout_s())
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), timeout=io_timeout_s())
    except Exception:  # noqa: BLE001
        pass
    return True


# -- the kernel side -------------------------------------------------------------

class _Client:
    """One connected dashboard: its own bounded queue, dropping its oldest."""

    def __init__(self, depth: int) -> None:
        self.queue: Deque[bytes] = deque()
        self.depth = depth
        self.dropped = 0
        self.ready = asyncio.Event()

    def offer(self, line: bytes) -> None:
        if len(self.queue) >= self.depth:
            self.queue.popleft()
            self.dropped += 1
        self.queue.append(line)
        self.ready.set()


class TelemetryFeed:
    """Serves a ``TelemetryBus`` on a Unix socket. NEVER raises from
    ``start``/``stop``; a feed that cannot start leaves the kernel as it was."""

    def __init__(self, socket_path: Path, bus: Any = None) -> None:
        self.socket_path = Path(socket_path)
        self._bus = bus
        self._server: Optional[asyncio.AbstractServer] = None
        self._clients: Set[_Client] = set()
        self._tasks: Set[asyncio.Task] = set()
        self._replay: Deque[bytes] = deque(maxlen=max(0, _env_int("JARVIS_TELEMETRY_FEED_REPLAY", 200)))
        self._inode: Optional[int] = None
        self.stats: Dict[str, int] = {"served": 0, "refused": 0, "oversize": 0, "slow_dropped": 0}

    @property
    def running(self) -> bool:
        return self._server is not None

    async def start(self) -> bool:
        if self._server is not None:
            return True
        try:
            if self._bus is None:
                from backend.core.telemetry_contract import get_telemetry_bus

                self._bus = get_telemetry_bus()
            self.socket_path.parent.mkdir(parents=True, exist_ok=True)
            if self.socket_path.exists() or self.socket_path.is_symlink():
                if await _answers(self.socket_path):
                    logger.warning("[TelemetryFeed] another feed already answers at %s: not taking it over",
                                   self.socket_path)
                    return False
                self.socket_path.unlink()               # stale: its kernel is gone
            # Created owner-only: the umask is narrowed around bind so the
            # socket never exists, even briefly, with wider permissions.
            old_umask = os.umask(0o177)
            try:
                self._server = await asyncio.start_unix_server(
                    self._serve, path=str(self.socket_path), limit=max_line_bytes())
            finally:
                os.umask(old_umask)
            self._inode = self.socket_path.stat().st_ino
            self._bus.subscribe("*", self._on_envelope)
            logger.info("[TelemetryFeed] serving the telemetry bus at %s (dashboard: "
                        "unified_supervisor.py --live-dashboard)", self.socket_path)
            return True
        except Exception as exc:  # noqa: BLE001 -- a feed never takes the kernel down
            logger.warning("[TelemetryFeed] could not start at %s: %s: %s", self.socket_path,
                           type(exc).__name__, exc)
            await self._close_server()
            return False

    async def _on_envelope(self, envelope: Any) -> None:
        """The bus's subscriber: never blocks the bus (no I/O here)."""
        try:
            line = encode_envelope(envelope)
        except Exception:  # noqa: BLE001
            return
        if len(line) > max_line_bytes():
            self.stats["oversize"] += 1
            return
        self._replay.append(line)
        for client in tuple(self._clients):
            client.offer(line)

    def _bus_metrics(self) -> Dict[str, Any]:
        try:
            return dict(self._bus.get_metrics())
        except Exception:  # noqa: BLE001
            return {}

    async def _write(self, writer: asyncio.StreamWriter, data: bytes) -> None:
        writer.write(data)
        await asyncio.wait_for(writer.drain(), timeout=io_timeout_s())

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        client: Optional[_Client] = None
        try:
            limit = max(1, _env_int("JARVIS_TELEMETRY_FEED_MAX_CLIENTS", 4))
            hello: Dict[str, Any] = {"feed": FEED_NAME, "version": PROTOCOL_VERSION, "kernel_pid": os.getpid(),
                                     "heartbeat_s": heartbeat_s()}
            if len(self._clients) >= limit:
                self.stats["refused"] += 1
                await self._write(writer, encode({**hello, "refused": f"{limit} dashboard(s) already attached"}))
                return
            client = _Client(depth=max(1, _env_int("JARVIS_TELEMETRY_FEED_CLIENT_QUEUE", 1000)))
            replay = tuple(self._replay)
            self._clients.add(client)                   # live lines queue behind the replay
            self.stats["served"] += 1
            await self._write(writer, encode({**hello, "replay": len(replay), "bus": self._bus_metrics()}))
            for line in replay:
                await self._write(writer, line)
            beat = heartbeat_s()
            reported = 0
            while True:
                if not client.queue:
                    client.ready.clear()
                    try:
                        await asyncio.wait_for(client.ready.wait(), timeout=beat)
                    except asyncio.TimeoutError:
                        await self._write(writer, encode({"heartbeat": time.time(), "dropped": client.dropped,
                                                          "bus": self._bus_metrics()}))
                        continue
                if client.dropped != reported:
                    reported = client.dropped
                    await self._write(writer, encode({"lag": {"dropped": client.dropped}}))
                while client.queue:
                    await self._write(writer, client.queue.popleft())
        except asyncio.CancelledError:
            raise
        except (asyncio.TimeoutError, ConnectionError, OSError) as exc:
            # A dashboard that stopped reading (suspended, wedged) or left.
            if isinstance(exc, asyncio.TimeoutError):
                self.stats["slow_dropped"] += 1
            logger.debug("[TelemetryFeed] dashboard detached: %s", type(exc).__name__)
        except Exception:  # noqa: BLE001
            logger.debug("[TelemetryFeed] dashboard session failed", exc_info=True)
        finally:
            if client is not None:
                self._clients.discard(client)
            if task is not None:
                self._tasks.discard(task)
            writer.close()

    async def _close_server(self) -> None:
        server, self._server = self._server, None
        if server is not None:
            server.close()
            try:
                await asyncio.wait_for(server.wait_closed(), timeout=io_timeout_s())
            except Exception:  # noqa: BLE001
                pass

    async def stop(self) -> None:
        """Detach from the bus, end every session, remove OUR socket file."""
        try:
            if self._bus is not None and hasattr(self._bus, "unsubscribe"):
                self._bus.unsubscribe("*", self._on_envelope)
            for task in tuple(self._tasks):
                task.cancel()
            if self._tasks:
                await asyncio.wait(tuple(self._tasks), timeout=io_timeout_s())
            await self._close_server()
            try:
                if self._inode is not None and self.socket_path.stat().st_ino == self._inode:
                    self.socket_path.unlink()
            except FileNotFoundError:
                pass
            self._inode = None
        except Exception:  # noqa: BLE001
            logger.debug("[TelemetryFeed] stop incomplete", exc_info=True)

    def status(self) -> Dict[str, Any]:
        return {"running": self.running, "socket": str(self.socket_path), "clients": len(self._clients),
                "replay": len(self._replay), **self.stats}


__all__ = ["FEED_NAME", "PROTOCOL_VERSION", "SOCKET_NAME", "TelemetryFeed", "check_hello", "encode",
           "encode_envelope", "envelope_from_dict", "feed_socket_path", "heartbeat_s", "io_timeout_s",
           "max_line_bytes", "missed_beats"]
