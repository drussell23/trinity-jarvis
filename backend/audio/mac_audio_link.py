"""
mac_audio_link - the backend's end of the channel to the Mac audio daemon.

``jarvis-audiod`` (``JARVIS-Apple/JARVISKit/Sources/jarvis-audiod``) owns the
Mac's microphone, echo cancellation, voice-activity / end-of-turn detection,
local speech-to-text, the raw biometric tap, and Daniel's playback. This module
is how the backend talks to it: it CONNECTS to the daemon's Unix socket (the
daemon is the long-lived owner of the hardware; backends come and go),
authenticates, sends the operator's configuration, and turns the daemon's
frames into events for whoever registers for them.

Protocol: ``docs/architecture/MAC_AUDIO_DAEMON_PROTOCOL.md``. The framing,
the handshake and the connection itself are :mod:`backend.core.daemon_link`,
the Python twin of ``JARVISLink/Wire.swift``; both are tested against the same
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
import logging
import math
import os
import struct
import sys
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

try:
    from backend.core import daemon_link
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import daemon_link  # type: ignore[no-redef]

# The framing and handshake, shared with the sight daemon's link.
FLAG_AUTHENTICATED, Frame, Handler = daemon_link.FLAG_AUTHENTICATED, daemon_link.Frame, daemon_link.Handler
LinkRefused, LinkStats, SessionKeys = daemon_link.LinkRefused, daemon_link.LinkStats, daemon_link.SessionKeys
WireError, decode_body, encode = daemon_link.WireError, daemon_link.decode_body, daemon_link.encode
read_frame = daemon_link.read_frame

logger = logging.getLogger("JARVIS.MacAudioLink")

PROTOCOL = "jarvis-audiod/1"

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
    """The channel key (:func:`daemon_link.load_key`); the daemon's own by default."""
    return daemon_link.load_key(path or key_path())


def session_keys(key: bytes, client_nonce: bytes, server_nonce: bytes) -> SessionKeys:
    return daemon_link.session_keys(PROTOCOL, key, client_nonce, server_nonce)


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


class AudioDaemonLink(daemon_link.DaemonLink):
    """One backend's connection to ``jarvis-audiod``, kept up with backoff.

    ``speak`` / ``stop`` / ``barge_in_verdict`` send commands (dropped with a
    log line, never queued, while disconnected — a sentence that waits for a
    reconnect is a sentence about the past).
    """

    protocol = PROTOCOL
    title = "AudioLink"

    def __init__(self, *, path: Optional[Path] = None, key_file: Optional[Path] = None,
                 config: Optional[Callable[[], Dict[str, str]]] = None) -> None:
        super().__init__(sys.modules[__name__], path=path, key_file=key_file)  # type: ignore[arg-type]
        self._config = config or daemon_config

    def _socket_path(self) -> Path:
        return socket_path()

    async def _greet(self) -> None:
        await self.send({"type": "configure", "config": self._config()})

    # -- commands -------------------------------------------------------

    async def speak(self, request_id: str, text: str) -> bool:
        """Ask Daniel to say *text* for command *request_id*. False when the
        daemon is not attached (the sentence is not queued for later)."""
        sent = await self.send({"type": "speak", "request_id": str(request_id), "text": str(text)})
        if not sent:
            logger.info("[AudioLink] not attached: dropped speech for %s", request_id)
        return sent

    async def cue(self, request_id: str, kind: str = "heard") -> bool:
        """Ask the daemon for one non-verbal cue (its "heard" pulse) under
        *request_id*. It answers ``cue_played`` or ``cue_dropped``: a cue
        that cannot start at once (a line is playing, the user is speaking)
        is dropped there, never queued. False when the daemon is not attached."""
        return await self.send({"type": "cue", "request_id": str(request_id), "kind": str(kind)})

    async def stop(self, request_id: Optional[str] = None, reason: str = "backend_stop") -> bool:
        p: Dict[str, Any] = {"type": "stop", "reason": reason}
        if request_id:
            p["request_id"] = str(request_id)
        return await self.send(p)

    async def barge_in_verdict(self, barge_id: str, decision: str, speaker: str = BARGE_SPEAKER_UNKNOWN) -> bool:
        """Answer a held onset. *speaker* is what the match heard
        (:data:`BARGE_SPEAKERS`): only ``other`` -- clearly not the owner --
        lets the daemon learn the windows it measured meanwhile as echo."""
        if decision not in ("stop", "resume"):
            raise ValueError("decision is 'stop' or 'resume'")
        if speaker not in BARGE_SPEAKERS:
            raise ValueError(f"speaker is one of {BARGE_SPEAKERS}")
        return await self.send({"type": "barge_in_verdict", "barge_id": barge_id, "decision": decision,
                                 "speaker": speaker})

    async def audio_restart_reply(self, ask_id: str, quiet: bool, why: str) -> bool:
        """Answer the daemon's ``audio_restart_ask``: may it let go of the
        microphone for a moment now (*why* not, otherwise)."""
        return await self.send({"type": "audio_restart_reply", "ask_id": str(ask_id), "quiet": bool(quiet),
                                "why": str(why)})

    async def request_status(self) -> bool:
        return await self.send({"type": "status"})

    async def set_asr_context(self, phrases: "List[str]", digest: str) -> bool:
        """Replace the phrases the daemon's speech recogniser favours (from
        the next utterance's onset). The list comes ranked and bounded from
        ``backend.voice.asr_context``. False when not attached."""
        return await self.send({"type": "asr_context", "phrases": [str(p) for p in phrases],
                                 "digest": str(digest)})

    async def set_turn_lexicon(self, lexicon: "Dict[str, Any]", digest: str) -> bool:
        """Replace the words the daemon reads a turn's completeness by (from
        the next decision; ``backend.voice.turn_lexicon``). False when not
        attached."""
        return await self.send({"type": "turn_lexicon", "lexicon": dict(lexicon), "digest": str(digest)})

    async def shutdown_daemon(self, reason: str = "supervisor") -> bool:
        return await self.send({"type": "shutdown", "reason": reason})


__all__ = ["AudioDaemonLink", "Frame", "LinkRefused", "LinkStats", "PROTOCOL", "SHARED_SETTINGS",
           "WireError", "daemon_config", "decode_body", "encode", "key_path", "load_key", "pcm_f32le",
           "read_frame", "runtime_dir", "session_keys", "socket_path"]
