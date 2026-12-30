"""
daemon_link - this process's end of the channel to one of JARVIS's Mac daemons.

``jarvis-audiod`` owns the microphone and ``jarvis-sightd`` the screen stream;
each serves one controller on a Unix socket in a folder only this user can
open. Both speak the same framing and handshake (``JARVISLink/Wire.swift`` and
``ControlServer.swift``; ``docs/architecture/MAC_AUDIO_DAEMON_PROTOCOL.md``)
under their own protocol names, so neither can be taken for the other. This is
the one Python side of it: the framing, the mutual proof of the channel key,
and :class:`DaemonLink`, which connects and stays connected.

What a daemon is told and what it says is its own link's
(``backend.audio.mac_audio_link``, ``backend.vision.sight_link``).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import random
import secrets
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Protocol

logger = logging.getLogger("JARVIS.DaemonLink")

VERSION = 1
FLAG_HANDSHAKE = 0
FLAG_AUTHENTICATED = 1
_HEADER = struct.Struct(">IBBQ32sI")   # length, version, flags, seq, mac, json length


def load_key(path: Path) -> bytes:
    """The channel key (hex file written by the daemon, 0600).

    Same parse as JARVISKit's ``DeviceAuth.decodeHexSecret``: surrounding
    whitespace and a ``0x`` prefix are tolerated, anything else non-hex is an
    error, and fewer than 32 bytes is refused."""
    raw = path.read_text(encoding="utf-8").strip()
    if raw[:2] in ("0x", "0X"):
        raw = raw[2:]
    key = bytes.fromhex(raw)
    if len(key) < 32:
        raise ValueError(f"{path}: channel key shorter than 32 bytes")
    return key


# ---------------------------------------------------------------------------
# Framing (the twin of Wire.swift)
# ---------------------------------------------------------------------------


class WireError(Exception):
    """The peer sent something the protocol does not allow."""


@dataclass(frozen=True)
class Frame:
    flags: int
    seq: int
    payload: Dict[str, Any]
    binary: bytes = b""

    @property
    def type(self) -> str:
        return str(self.payload.get("type") or "")


def _mac(key: bytes, flags: int, seq: int, js: bytes, binary: bytes) -> bytes:
    h = hmac.new(key, digestmod=hashlib.sha256)
    h.update(bytes([flags]))
    h.update(struct.pack(">Q", seq))
    h.update(struct.pack(">I", len(js)))
    h.update(js)
    h.update(binary)
    return h.digest()


def encode(payload: Dict[str, Any], *, seq: int, key: Optional[bytes], binary: bytes = b"") -> bytes:
    js = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    flags = FLAG_AUTHENTICATED if key is not None else FLAG_HANDSHAKE
    mac = _mac(key, flags, seq, js, binary) if key is not None else b"\x00" * 32
    body_len = 1 + 1 + 8 + 32 + 4 + len(js) + len(binary)
    return _HEADER.pack(body_len, VERSION, flags, seq, mac, len(js)) + js + binary


def decode_body(body: bytes, *, key: Optional[bytes], expected_seq: int) -> Frame:
    if len(body) < 46:
        raise WireError("short frame")
    version, flags, seq, mac, jlen = struct.unpack(">BBQ32sI", body[:46])
    if version != VERSION:
        raise WireError(f"version {version}")
    if 46 + jlen > len(body):
        raise WireError("json length")
    js, binary = body[46:46 + jlen], body[46 + jlen:]
    if key is not None:
        if flags != FLAG_AUTHENTICATED:
            raise WireError("unauthenticated frame after handshake")
        if not hmac.compare_digest(_mac(key, flags, seq, js, binary), mac):
            raise WireError("bad mac")
        if seq != expected_seq:
            raise WireError(f"sequence {seq}, expected {expected_seq}")
    elif flags != FLAG_HANDSHAKE:
        raise WireError("authenticated frame during handshake")
    try:
        payload = json.loads(js.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise WireError(f"json: {exc}") from exc
    if not isinstance(payload, dict):
        raise WireError("payload is not an object")
    return Frame(flags, seq, payload, binary)


async def read_frame(reader: asyncio.StreamReader, *, key: Optional[bytes], expected_seq: int,
                     limit: int) -> Frame:
    head = await reader.readexactly(4)
    (n,) = struct.unpack(">I", head)
    if n > limit:
        raise WireError(f"frame of {n} bytes exceeds {limit}")
    return decode_body(await reader.readexactly(n), key=key, expected_seq=expected_seq)


@dataclass(frozen=True)
class SessionKeys:
    client_proof: bytes
    server_proof: bytes
    c2s: bytes
    s2c: bytes


def session_keys(protocol: str, key: bytes, client_nonce: bytes, server_nonce: bytes) -> SessionKeys:
    def d(role: str) -> bytes:
        return hmac.new(key, f"{protocol}|{role}|".encode() + client_nonce + b"|" + server_nonce,
                        hashlib.sha256).digest()
    return SessionKeys(d("client"), d("server"), d("c2s"), d("s2c"))


# ---------------------------------------------------------------------------
# The link
# ---------------------------------------------------------------------------

Handler = Callable[[Frame], Optional[Awaitable[None]]]


class LinkRefused(Exception):
    """The daemon refused this process (busy, superseded, auth failed)."""


@dataclass
class LinkStats:
    connects: int = 0
    disconnects: int = 0
    refused: int = 0
    frames_in: int = 0
    frames_out: int = 0
    last_error: str = ""
    last_status: Dict[str, Any] = field(default_factory=dict)


class LinkLimits(Protocol):
    """How long a link waits and how much it takes, asked each time (a
    setting changed while it runs counts from then on)."""

    def reconnect_base_s(self) -> float: ...
    def reconnect_cap_s(self) -> float: ...
    def handshake_timeout_s(self) -> float: ...
    def heartbeat_s(self) -> float: ...
    def max_frame_bytes(self) -> int: ...


class DaemonLink:
    """This process's connection to one daemon, kept up with backoff.

    ``await link.start()`` returns at once; the connection is made and remade
    in the background. ``on(type, handler)`` registers for daemon events; a
    lost connection is the event ``link_down``. A subclass names its
    :attr:`protocol`, where the socket is, and what it says first.
    """

    #: The protocol this link speaks, version and all (the daemon's own name for it).
    protocol = ""
    #: Who speaks in the log lines.
    title = "DaemonLink"

    def __init__(self, limits: LinkLimits, *, path: Optional[Path] = None,
                 key_file: Optional[Path] = None) -> None:
        self._limits = limits
        self._path = path
        self._key_file = key_file
        self._handlers: Dict[str, List[Handler]] = {}
        self._writer: Optional[asyncio.StreamWriter] = None
        self._send_seq = 1
        self._keys: Optional[SessionKeys] = None
        self._task: Optional[asyncio.Task] = None
        self._stopping = False
        self._connected = asyncio.Event()
        self._attempt = 0
        self.stats = LinkStats()

    def _socket_path(self) -> Path:
        """Where the daemon's socket is, when none was given."""
        raise NotImplementedError

    async def _greet(self) -> None:
        """What this side says first on a new connection (nothing, here)."""

    # -- registration ---------------------------------------------------

    def on(self, frame_type: str, handler: Handler) -> None:
        self._handlers.setdefault(frame_type, []).append(handler)

    def off(self, frame_type: str, handler: Handler) -> None:
        try:
            self._handlers.get(frame_type, []).remove(handler)
        except ValueError:
            pass

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def wait_connected(self, timeout: float) -> bool:
        try:
            await asyncio.wait_for(self._connected.wait(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    # -- lifecycle --------------------------------------------------------

    async def start(self) -> None:
        if self._task is None or self._task.done():
            self._stopping = False
            self._task = asyncio.ensure_future(self._run())

    async def close(self) -> None:
        self._stopping = True
        w = self._writer
        if w is not None:
            w.close()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
        self._task = None

    def _backoff(self) -> float:
        self._attempt += 1
        cap = min(self._limits.reconnect_cap_s(), self._limits.reconnect_base_s() * (2 ** (self._attempt - 1)))
        return random.uniform(cap / 2.0, cap)

    async def _run(self) -> None:
        while not self._stopping:
            try:
                await self._session()
            except asyncio.CancelledError:
                raise
            except LinkRefused as exc:
                self.stats.refused += 1
                self.stats.last_error = str(exc)
                logger.info("[%s] refused: %s", self.title, exc)
            except (OSError, asyncio.IncompleteReadError, WireError, asyncio.TimeoutError, ValueError) as exc:
                self.stats.last_error = f"{type(exc).__name__}: {exc}"
                logger.debug("[%s] link down: %s", self.title, self.stats.last_error)
            finally:
                if self._writer is not None:
                    self.stats.disconnects += 1
                    try:
                        self._writer.close()
                    except Exception:  # noqa: BLE001
                        pass
                self._writer = None
                self._keys = None
                self._connected.clear()
                await self._dispatch(Frame(FLAG_AUTHENTICATED, 0, {"type": "link_down",
                                                                   "error": self.stats.last_error}))
            if self._stopping:
                return
            await asyncio.sleep(self._backoff())

    async def _session(self) -> None:
        path = self._path or self._socket_path()
        key = load_key(self._key_file or (path.parent / "channel.key"))
        limit = self._limits.max_frame_bytes()
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(path=str(path), limit=limit),
            timeout=self._limits.handshake_timeout_s())
        keys = await self._handshake(reader, writer, key, limit)
        self._writer, self._keys, self._send_seq = writer, keys, 1
        self._attempt = 0
        self.stats.connects += 1
        await self._greet()
        self._connected.set()
        logger.info("[%s] attached to %s", self.title, path)
        pinger = asyncio.ensure_future(self._ping_loop())
        try:
            await self._read(reader, keys, limit)
        finally:
            pinger.cancel()

    async def _handshake(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, key: bytes,
                         limit: int) -> SessionKeys:
        """Both sides prove they hold the channel key; the session's keys."""
        async def answer(from_key: Optional[bytes], seq: int) -> Frame:
            return await asyncio.wait_for(read_frame(reader, key=from_key, expected_seq=seq, limit=limit),
                                          timeout=self._limits.handshake_timeout_s())

        cn = secrets.token_bytes(32)
        writer.write(encode({"type": "hello", "proto": self.protocol, "client_nonce": cn.hex()}, seq=0, key=None))
        await writer.drain()
        ch = await answer(None, 0)
        if ch.type != "challenge" or ch.payload.get("proto") != self.protocol:
            raise LinkRefused(f"unexpected {ch.type or 'frame'} instead of a challenge")
        sn = bytes.fromhex(str(ch.payload.get("server_nonce") or ""))
        if len(sn) != 32:
            raise LinkRefused("bad server nonce")
        keys = session_keys(self.protocol, key, cn, sn)
        writer.write(encode({"type": "auth", "proof": keys.client_proof.hex()}, seq=0, key=None))
        await writer.drain()
        ok = await answer(keys.s2c, 1)
        self._raise_if_refused(ok)
        if ok.type != "authenticated" or not hmac.compare_digest(
                bytes.fromhex(str(ok.payload.get("server_proof") or "")), keys.server_proof):
            raise LinkRefused("the daemon could not prove it holds the channel key")
        return keys

    @staticmethod
    def _raise_if_refused(f: Frame) -> None:
        if f.type in ("busy", "superseded"):
            raise LinkRefused(f"{f.type}: {f.payload.get('reason', '')}")

    async def _read(self, reader: asyncio.StreamReader, keys: SessionKeys, limit: int) -> None:
        """Every frame, to whoever registered for it, until the connection ends."""
        recv_seq = 2                                   # 1 was the daemon's proof
        while True:
            f = await read_frame(reader, key=keys.s2c, expected_seq=recv_seq, limit=limit)
            recv_seq += 1
            self.stats.frames_in += 1
            self._raise_if_refused(f)
            if f.type == "status":
                self.stats.last_status = dict(f.payload)
            await self._dispatch(f)

    async def _ping_loop(self) -> None:
        while True:
            await asyncio.sleep(self._limits.heartbeat_s())
            try:
                if not await self.send({"type": "ping", "t": time.time() * 1000.0}):
                    return
            except (OSError, ConnectionError):
                return

    async def _dispatch(self, f: Frame) -> None:
        for h in list(self._handlers.get(f.type, ())) + list(self._handlers.get("*", ())):
            try:
                r = h(f)
                if asyncio.iscoroutine(r):
                    await r
            except Exception:  # noqa: BLE001 -- one bad consumer never drops the link
                logger.exception("[%s] handler for %s failed", self.title, f.type)

    async def send(self, payload: Dict[str, Any], binary: bytes = b"") -> bool:
        w, k = self._writer, self._keys
        if w is None or k is None or w.is_closing():
            return False
        w.write(encode(payload, seq=self._send_seq, key=k.c2s, binary=binary))
        self._send_seq += 1
        self.stats.frames_out += 1
        await w.drain()
        return True


__all__ = ["DaemonLink", "FLAG_AUTHENTICATED", "FLAG_HANDSHAKE", "Frame", "Handler", "LinkLimits", "LinkRefused",
           "LinkStats", "SessionKeys", "VERSION", "WireError", "decode_body", "encode", "load_key", "read_frame",
           "session_keys"]
