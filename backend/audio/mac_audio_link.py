"""
mac_audio_link - the backend's end of the channel to the Mac audio daemon.

``jarvis-audiod`` (``JARVIS-Apple/JARVISKit/Sources/jarvis-audiod``) owns the
Mac's microphone, echo cancellation, voice-activity / end-of-turn detection,
local speech-to-text, the raw biometric tap, and Daniel's playback. This module
is how the backend talks to it: it CONNECTS to the daemon's Unix socket (the
daemon is the long-lived owner of the hardware; backends come and go),
authenticates, sends the operator's configuration, and turns the daemon's
frames into events for whoever registers for them.

Protocol: ``docs/architecture/MAC_AUDIO_DAEMON_PROTOCOL.md``. The Swift twin of
the framing is ``JARVISAudio/Wire.swift``; both are tested against the same
vectors.

What it does NOT do (Phase B wires these, after step 3 lands):

* route ``turn_end`` text into the voice loop;
* hand ``voice_sample`` audio to the voice gate (``backend.core.voice_gate``),
  which must treat a contaminated segment as UNCERTAIN;
* answer ``barge_in_candidate`` with a fast speaker match, or pass
  ``barge_in`` to the cancel authority (``backend.core.command_cancel``) with
  the word-precise heard range.

Until then the hooks exist (:meth:`AudioDaemonLink.on`) and the defaults are
honest: a barge-in candidate nobody judges is answered by the daemon's own
timeout policy.

Licence boundary: the daemon never sends Daniel's audio. ``voice_sample`` is
the user's microphone (the raw tap) and ``barge_in_candidate`` the processed
tap; both live in memory here and are never written to disk. When this backend
runs on another host (WSL2), it is NOT this module that reaches the daemon:
only the Mac Body's backend does, and only text crosses the Body/Engine link.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import asyncio
import hashlib
import hmac
import json
import logging
import math
import os
import random
import secrets
import struct
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

logger = logging.getLogger("JARVIS.MacAudioLink")

PROTOCOL = "jarvis-audiod/1"
VERSION = 1
FLAG_HANDSHAKE = 0
FLAG_AUTHENTICATED = 1
_HEADER = struct.Struct(">IBBQ32sI")   # length, version, flags, seq, mac, json length

#: Settings the daemon reads, by the names it reads them under. Sent in the
#: ``configure`` frame so ONE surface (the operator's environment / .env, as
#: loaded by the backend) drives both processes.
SHARED_SETTINGS = (
    "JARVIS_BARGE_IN_ENABLED",        # backend/core/barge_in_policy.py
    "JARVIS_BARGEIN_COOLDOWN_MS",     # backend/audio/barge_in_controller.py
)
DAEMON_PREFIX = "JARVIS_AUDIOD_"
#: What the fast speaker match heard in a held onset (``barge_in_verdict``'s
#: ``speaker``): the owner, clearly someone else, or it could not tell.
BARGE_SPEAKER_OWNER = "owner"
BARGE_SPEAKER_OTHER = "other"
BARGE_SPEAKER_UNKNOWN = "unknown"
BARGE_SPEAKERS = (BARGE_SPEAKER_OWNER, BARGE_SPEAKER_OTHER, BARGE_SPEAKER_UNKNOWN)
#: Boot facts the daemon takes only from its own environment.
_BOOT_ONLY = ("JARVIS_AUDIOD_RUNTIME_DIR", "JARVIS_AUDIOD_MODELS_DIR")


# ---------------------------------------------------------------------------
# Paths and settings
# ---------------------------------------------------------------------------


def runtime_dir() -> Path:
    """Where the daemon's socket and channel key live (same rule as the daemon)."""
    raw = (os.environ.get("JARVIS_AUDIOD_RUNTIME_DIR") or "").strip()
    if raw:
        return Path(raw).expanduser()
    return _state_dirs().data_dir / "audiod"


def socket_path() -> Path:
    return runtime_dir() / "audiod.sock"


def key_path() -> Path:
    return runtime_dir() / "channel.key"


def _float_env(name: str, default: float, minimum: float = 0.0) -> float:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    try:
        return max(minimum, float(raw))
    except ValueError:
        logger.warning("[AudioLink] invalid %s=%r; using %s", name, raw, default)
        return default


def reconnect_base_s() -> float:
    return _float_env("JARVIS_AUDIOD_LINK_BACKOFF_BASE_S", 0.25, 0.01)


def reconnect_cap_s() -> float:
    return _float_env("JARVIS_AUDIOD_LINK_BACKOFF_CAP_S", 5.0, 0.05)


def handshake_timeout_s() -> float:
    return _float_env("JARVIS_AUDIOD_HANDSHAKE_TIMEOUT_S", 3.0, 0.1)


def heartbeat_s() -> float:
    """How often this side proves it is alive (the daemon presumes a
    controller gone after ``JARVIS_AUDIOD_HEARTBEAT_MISSES`` silent periods
    and lets a newer backend take its seat)."""
    return _float_env("JARVIS_AUDIOD_HEARTBEAT_MS", 1000.0, 50.0) / 1000.0


def max_frame_bytes() -> int:
    return int(_float_env("JARVIS_AUDIOD_OUTBOX_MAX_BYTES", float(16 << 20), float(1 << 16))) + (1 << 20)


def daemon_config(environ: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """The daemon's tunables from this process's environment: every
    ``JARVIS_AUDIOD_*`` (except boot paths), the settings shared with the
    host pipeline, and the declared voice persona. NEVER raises."""
    env = dict(os.environ if environ is None else environ)
    out: Dict[str, str] = {}
    for k, v in env.items():
        if (k.startswith(DAEMON_PREFIX) and k not in _BOOT_ONLY) or k in SHARED_SETTINGS:
            if str(v).strip():
                out[k] = str(v).strip()
    try:
        from backend.core.voice_persona import persona
        who = persona()
        out.setdefault("JARVIS_AUDIOD_VOICE_NAME", who.name)
        if who.locale:
            # The persona's locale is lower-cased; BCP-47 region is upper.
            lang, _, region = who.locale.partition("-")
            out.setdefault("JARVIS_AUDIOD_VOICE_LANGUAGE", f"{lang}-{region.upper()}" if region else lang)
    except Exception:  # noqa: BLE001 -- the daemon has its own defaults
        logger.debug("[AudioLink] persona unavailable", exc_info=True)
    return out


def load_key(path: Optional[Path] = None) -> bytes:
    """The channel key (hex file written by the daemon, 0600).

    Same parse as JARVISKit's ``DeviceAuth.decodeHexSecret``: surrounding
    whitespace and a ``0x`` prefix are tolerated, anything else non-hex is an
    error, and fewer than 32 bytes is refused."""
    p = path or key_path()
    raw = p.read_text(encoding="utf-8").strip()
    if raw[:2] in ("0x", "0X"):
        raw = raw[2:]
    key = bytes.fromhex(raw)
    if len(key) < 32:
        raise ValueError(f"{p}: channel key shorter than 32 bytes")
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


def session_keys(key: bytes, client_nonce: bytes, server_nonce: bytes) -> SessionKeys:
    def d(role: str) -> bytes:
        return hmac.new(key, f"{PROTOCOL}|{role}|".encode() + client_nonce + b"|" + server_nonce,
                        hashlib.sha256).digest()
    return SessionKeys(d("client"), d("server"), d("c2s"), d("s2c"))


#: ``speech_finished``'s measurements: wire name -> the name the turn trace
#: keeps (``turn_trace.line_finished``). The gap split is the daemon's
#: (``PlaybackQuality``): ``gap_queued_ms`` of the silence the buffers spent
#: waiting to be scheduled after they were rendered, ``gap_render_ms`` the
#: synthesizer was late for.
PLAYBACK_WIRE = {"playback_gaps": "gaps", "playback_gap_ms": "gap_ms", "played_ms": "played_ms",
                 "playback_gap_queued_ms": "gap_queued_ms", "playback_gap_render_ms": "gap_render_ms",
                 "playback_queue_wait_max_ms": "queue_wait_max_ms"}


def playback_quality(payload: Any) -> Dict[str, float]:
    """A ``speech_finished`` payload's measurements under the trace's names:
    finite, non-negative numbers only (a count as an int); anything else is
    left out. NEVER raises."""
    out: Dict[str, float] = {}
    if not isinstance(payload, dict):
        return out
    for wire, name in PLAYBACK_WIRE.items():
        v = payload.get(wire)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v)) and v >= 0:
            out[name] = int(v) if name == "gaps" else float(v)
    return out


def pcm_f32le(binary: bytes) -> "List[float]":
    """The float32 little-endian samples of an audio frame (small helper for
    consumers that do not use numpy)."""
    n = len(binary) // 4
    return list(struct.unpack(f"<{n}f", binary[:n * 4]))


# ---------------------------------------------------------------------------
# The link
# ---------------------------------------------------------------------------

Handler = Callable[[Frame], Optional[Awaitable[None]]]


class LinkRefused(Exception):
    """The daemon refused this backend (busy, superseded, auth failed)."""


@dataclass
class LinkStats:
    connects: int = 0
    disconnects: int = 0
    refused: int = 0
    frames_in: int = 0
    frames_out: int = 0
    last_error: str = ""
    last_status: Dict[str, Any] = field(default_factory=dict)


class AudioDaemonLink:
    """One backend's connection to ``jarvis-audiod``, kept up with backoff.

    ``await link.start()`` returns at once; the connection is made and remade
    in the background. ``on(type, handler)`` registers for daemon events;
    ``speak`` / ``stop`` / ``barge_in_verdict`` send commands (dropped with a
    log line, never queued, while disconnected — a sentence that waits for a
    reconnect is a sentence about the past).
    """

    def __init__(self, *, path: Optional[Path] = None, key_file: Optional[Path] = None,
                 config: Optional[Callable[[], Dict[str, str]]] = None) -> None:
        self._path = path
        self._key_file = key_file
        self._config = config or daemon_config
        self._handlers: Dict[str, List[Handler]] = {}
        self._writer: Optional[asyncio.StreamWriter] = None
        self._send_seq = 1
        self._keys: Optional[SessionKeys] = None
        self._task: Optional[asyncio.Task] = None
        self._stopping = False
        self._connected = asyncio.Event()
        self._attempt = 0
        self.stats = LinkStats()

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
        cap = min(reconnect_cap_s(), reconnect_base_s() * (2 ** (self._attempt - 1)))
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
                logger.info("[AudioLink] refused: %s", exc)
            except (OSError, asyncio.IncompleteReadError, WireError, asyncio.TimeoutError, ValueError) as exc:
                self.stats.last_error = f"{type(exc).__name__}: {exc}"
                logger.debug("[AudioLink] link down: %s", self.stats.last_error)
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
        path = self._path or socket_path()
        key = load_key(self._key_file or (path.parent / "channel.key"))
        reader, writer = await asyncio.wait_for(
            asyncio.open_unix_connection(path=str(path), limit=max_frame_bytes()),
            timeout=handshake_timeout_s())
        limit = max_frame_bytes()
        cn = secrets.token_bytes(32)
        writer.write(encode({"type": "hello", "proto": PROTOCOL, "client_nonce": cn.hex()}, seq=0, key=None))
        await writer.drain()
        ch = await asyncio.wait_for(read_frame(reader, key=None, expected_seq=0, limit=limit),
                                    timeout=handshake_timeout_s())
        if ch.type != "challenge" or ch.payload.get("proto") != PROTOCOL:
            raise LinkRefused(f"unexpected {ch.type or 'frame'} instead of a challenge")
        sn = bytes.fromhex(str(ch.payload.get("server_nonce") or ""))
        if len(sn) != 32:
            raise LinkRefused("bad server nonce")
        keys = session_keys(key, cn, sn)
        writer.write(encode({"type": "auth", "proof": keys.client_proof.hex()}, seq=0, key=None))
        await writer.drain()
        recv_seq = 1
        ok = await asyncio.wait_for(read_frame(reader, key=keys.s2c, expected_seq=recv_seq, limit=limit),
                                    timeout=handshake_timeout_s())
        recv_seq += 1
        if ok.type in ("busy", "superseded"):
            raise LinkRefused(f"{ok.type}: {ok.payload.get('reason', '')}")
        if ok.type != "authenticated" or not hmac.compare_digest(
                bytes.fromhex(str(ok.payload.get("server_proof") or "")), keys.server_proof):
            raise LinkRefused("the daemon could not prove it holds the channel key")
        self._writer, self._keys, self._send_seq = writer, keys, 1
        self._attempt = 0
        self.stats.connects += 1
        await self._send({"type": "configure", "config": self._config()})
        self._connected.set()
        logger.info("[AudioLink] attached to %s", path)
        pinger = asyncio.ensure_future(self._ping_loop())
        try:
            while True:
                f = await read_frame(reader, key=keys.s2c, expected_seq=recv_seq, limit=limit)
                recv_seq += 1
                self.stats.frames_in += 1
                if f.type in ("busy", "superseded"):
                    raise LinkRefused(f"{f.type}: {f.payload.get('reason', '')}")
                if f.type == "status":
                    self.stats.last_status = dict(f.payload)
                await self._dispatch(f)
        finally:
            pinger.cancel()

    async def _ping_loop(self) -> None:
        while True:
            await asyncio.sleep(heartbeat_s())
            try:
                if not await self._send({"type": "ping", "t": time.time() * 1000.0}):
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
                logger.exception("[AudioLink] handler for %s failed", f.type)

    async def _send(self, payload: Dict[str, Any], binary: bytes = b"") -> bool:
        w, k = self._writer, self._keys
        if w is None or k is None or w.is_closing():
            return False
        w.write(encode(payload, seq=self._send_seq, key=k.c2s, binary=binary))
        self._send_seq += 1
        self.stats.frames_out += 1
        await w.drain()
        return True

    # -- commands -------------------------------------------------------

    async def speak(self, request_id: str, text: str) -> bool:
        """Ask Daniel to say *text* for command *request_id*. False when the
        daemon is not attached (the sentence is not queued for later)."""
        sent = await self._send({"type": "speak", "request_id": str(request_id), "text": str(text)})
        if not sent:
            logger.info("[AudioLink] not attached: dropped speech for %s", request_id)
        return sent

    async def cue(self, request_id: str, kind: str = "heard") -> bool:
        """Ask the daemon for one non-verbal cue (its "heard" pulse) under
        *request_id*. It answers ``cue_played`` or ``cue_dropped``: a cue
        that cannot start at once (a line is playing, the user is speaking)
        is dropped there, never queued. False when the daemon is not attached."""
        return await self._send({"type": "cue", "request_id": str(request_id), "kind": str(kind)})

    async def stop(self, request_id: Optional[str] = None, reason: str = "backend_stop") -> bool:
        p: Dict[str, Any] = {"type": "stop", "reason": reason}
        if request_id:
            p["request_id"] = str(request_id)
        return await self._send(p)

    async def barge_in_verdict(self, barge_id: str, decision: str, speaker: str = BARGE_SPEAKER_UNKNOWN) -> bool:
        """Answer a held onset. *speaker* is what the match heard
        (:data:`BARGE_SPEAKERS`): only ``other`` -- clearly not the owner --
        lets the daemon learn the windows it measured meanwhile as echo."""
        if decision not in ("stop", "resume"):
            raise ValueError("decision is 'stop' or 'resume'")
        if speaker not in BARGE_SPEAKERS:
            raise ValueError(f"speaker is one of {BARGE_SPEAKERS}")
        return await self._send({"type": "barge_in_verdict", "barge_id": barge_id, "decision": decision,
                                 "speaker": speaker})

    async def request_status(self) -> bool:
        return await self._send({"type": "status"})

    async def set_asr_context(self, phrases: "List[str]", digest: str) -> bool:
        """Replace the phrases the daemon's speech recogniser favours (from
        the next utterance's onset). The list comes ranked and bounded from
        ``backend.voice.asr_context``. False when not attached."""
        return await self._send({"type": "asr_context", "phrases": [str(p) for p in phrases],
                                 "digest": str(digest)})

    async def set_turn_lexicon(self, lexicon: "Dict[str, Any]", digest: str) -> bool:
        """Replace the words the daemon reads a turn's completeness by (from
        the next decision; ``backend.voice.turn_lexicon``). False when not
        attached."""
        return await self._send({"type": "turn_lexicon", "lexicon": dict(lexicon), "digest": str(digest)})

    async def shutdown_daemon(self, reason: str = "supervisor") -> bool:
        return await self._send({"type": "shutdown", "reason": reason})


__all__ = ["AudioDaemonLink", "Frame", "LinkRefused", "LinkStats", "PROTOCOL", "SHARED_SETTINGS",
           "WireError", "daemon_config", "decode_body", "encode", "key_path", "load_key", "pcm_f32le",
           "read_frame", "runtime_dir", "session_keys", "socket_path"]
