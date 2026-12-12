"""Mic → UDS telemetry bridge, and the client-side smoother that consumes it.

Where this sits
---------------
``audio_state_ipc`` records the operator-signed boundary: the daemonized
supervisor owns the audio hardware absolutely; the ``ov`` cockpit is a thin
client that subscribes to audio STATE over a Unix socket and renders. So the
visualizer cannot read the mic — it is in the wrong process — and the amplitude
has to cross the boundary as data.

Three hops, each with a different constraint:

1. **Audio thread** — ``AudioBus.register_mic_consumer`` delivers AEC-cleaned
   16kHz frames and documents that the callback "must be fast and
   non-blocking". So this hop does exactly one thing: hand a zero-copy view to
   the existing :class:`AudioBroadcastTap` mailbox. No RMS, no serialization,
   no socket.
2. **Consumer side** — drains the mailbox, computes RMS, and offers it to the
   silence gate (``ui/scope_gate``: voice only, at most ``scope_max_hz``, one
   settle, then nothing), which publishes over the EXISTING UDS bridge. A
   heartbeat says the stream is alive while the gate is silent. Off the audio
   thread entirely.
3. **Client side** — :class:`LevelSmoother` interpolates between received
   samples so the oscilloscope stays fluid even though the transport is
   deliberately lossy.

Why the transport may drop
--------------------------
``StreamWriter.write`` never blocks; it buffers without bound. At 20 FPS a
lagging cockpit would therefore grow the DAEMON's memory indefinitely — the
failure is unbounded queueing, not a deadlock. ``_broadcast_lossy`` reads the
transport's real write-buffer depth and sheds frames above a watermark. For
amplitude that is strictly correct: the newest sample is the only useful one,
so a stale frame is worse than no frame.

State events keep the delivered path. Dropping a ``VAD_ACTIVE`` would corrupt
the client's model; dropping an amplitude sample costs one frame of animation.
"""

from __future__ import annotations

import logging
import os
import time
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


def bridge_enabled() -> bool:
    return os.environ.get(
        "JARVIS_MIC_TELEMETRY_ENABLED", "true",
    ).strip().lower() in ("1", "true", "yes", "on")


class MicTelemetryBridge:
    """Registers as an AudioBus mic consumer and publishes RMS over the UDS.

    Deliberately split across two threads: ``on_mic_frame`` runs on the audio
    thread and is O(1); ``drain`` runs anywhere else and does the arithmetic
    and the I/O."""

    def __init__(
        self,
        *,
        server: Any = None,
        tap: Any = None,
        clock: Optional[Callable[[], float]] = None,
        gate: Any = None,
        read_settings: Optional[Callable[[], Any]] = None,
    ) -> None:
        from backend.core.ouroboros.ui import scope_gate
        self._server = server
        self._clock = clock or time.monotonic
        # One gate for every producer in the process (the phantom tap uses it
        # too): what counts as voice, the rate cap and the settle live there.
        self._gate = gate if gate is not None else scope_gate.default_gate()
        self._settings = read_settings or scope_gate.settings
        self._last_heartbeat = float("-inf")
        self._heartbeat_frames = 0
        self._registered_bus: Any = None
        if tap is not None:
            self._tap = tap
        else:
            from backend.voice.audio_broadcast_tap import get_default_tap
            self._tap = get_default_tap()
        self._unsub: Optional[Callable[[], None]] = None
        self.frames_seen = 0
        self.published = 0
        self.gated = 0

    # -- hop 1: the audio thread (MUST stay O(1)) -----------------------

    def on_mic_frame(self, frame: Any) -> None:
        """AudioBus mic consumer. Hands a zero-copy view to the mailbox and
        returns. No RMS here — the callback contract says fast and
        non-blocking, and the audio thread is the one place that must never
        wait on anything."""
        try:
            self.frames_seen += 1
            self._tap.offer(frame, sample_rate=16000)
        except Exception:  # noqa: BLE001 — telemetry NEVER perturbs capture
            pass

    def attach(self, bus: Any) -> bool:
        """Register with a live AudioBus. Returns True iff registered."""
        if not bridge_enabled() or bus is None:
            return False
        try:
            bus.register_mic_consumer(self.on_mic_frame)
            self._registered_bus = bus
            logger.info("[MicTelemetry] attached to AudioBus mic plane")
            return True
        except Exception:  # noqa: BLE001
            logger.debug("[MicTelemetry] attach failed", exc_info=True)
            return False

    def detach(self) -> None:
        bus, self._registered_bus = self._registered_bus, None
        if bus is None:
            return
        try:
            bus.unregister_mic_consumer(self.on_mic_frame)
        except Exception:  # noqa: BLE001
            pass

    # -- hop 2: consumer side (RMS + rate cap + publish) ----------------

    def drain(self, *, plane: str = "user") -> Optional[float]:
        """Reduce the pending frame and offer it to the silence gate. Returns
        the level published (normalized; ``0.0`` is the settle), or None when
        nothing was pending or the gate held it back. Runs OFF the audio
        thread. NEVER raises."""
        try:
            chunk = self._tap.take()
            if chunk is None:
                return None
            from backend.core.ouroboros.ui import scope_gate
            from backend.core.ouroboros.ui.audio_scope import rms
            sent = scope_gate.publish(self._server, rms(chunk), plane, gate=self._gate)
            if sent is None:
                self.gated += 1
            else:
                self.published += 1
            return sent
        except Exception:  # noqa: BLE001
            return None

    def heartbeat(self) -> Optional[str]:
        """Every ``audio_scope.heartbeat_ms``, tell the cockpit this stream
        is alive and what it is doing: ``capturing`` (frames arrived since the
        last heartbeat), ``idle`` (none did) or ``degraded`` (the socket is
        shedding samples). The state sent, or None. NEVER raises.

        Without it a silent room and a dead stream look the same: the gate
        sends nothing in both."""
        try:
            found = self._settings()
            now = self._clock()
            if found is None or self._server is None or now - self._last_heartbeat < found.heartbeat_s:
                return None
            state = "capturing" if self.frames_seen > self._heartbeat_frames else "idle"
            if getattr(self._server, "telemetry_degraded", False):
                state = "degraded"
            self._last_heartbeat, self._heartbeat_frames = now, self.frames_seen
            self._server.publish_heartbeat(state)
            return state
        except Exception:  # noqa: BLE001
            return None

    def stats(self) -> dict:
        return {
            "frames_seen": self.frames_seen,
            "published": self.published,
            "gated": self.gated,
        }


# --------------------------------------------------------------------------
# IoC binding
# --------------------------------------------------------------------------

_BRIDGE: Optional["MicTelemetryBridge"] = None


def ensure_attached(server: Any = None) -> Optional["MicTelemetryBridge"]:
    """Idempotently bind the bridge to the live AudioBus singleton.

    Inversion of control WITHOUT touching either collaborator: AudioBus already
    publishes ``get_audio_bus_safe()`` and ``register_mic_consumer``, so the
    bridge pulls its dependency at the moment one exists rather than having it
    pushed in. Nothing is injected into the supervisor's init flow and AudioBus
    is not modified.

    Why lazy rather than a lifecycle subscription: AudioBus exposes NO
    ready-hook — there is no ``on_audio_bus_ready`` to subscribe to, and adding
    one would mean editing the hardware owner to serve a visualizer. So this is
    called from a path that already runs periodically and self-heals: if the
    bus does not exist yet (or was torn down and rebuilt), the next call
    attaches. ``register_mic_consumer`` already de-duplicates, so repeated
    calls are safe.

    Returns the attached bridge, or None when no bus is available yet. NEVER
    raises — a visualizer must not be able to break audio bring-up."""
    global _BRIDGE
    if not bridge_enabled():
        return None
    try:
        from backend.audio.audio_bus import get_audio_bus_safe
        bus = get_audio_bus_safe()
        if bus is None:
            return None
        if _BRIDGE is None:
            _BRIDGE = MicTelemetryBridge(server=server)
        elif server is not None and _BRIDGE._server is None:
            _BRIDGE._server = server          # server arrived after the bus
        if _BRIDGE._registered_bus is not bus:
            # Covers first attach AND re-attach after a bus restart.
            _BRIDGE.detach()
            _BRIDGE.attach(bus)
        return _BRIDGE
    except Exception:  # noqa: BLE001
        return None


def get_bridge() -> Optional["MicTelemetryBridge"]:
    return _BRIDGE


def reset_bridge() -> None:
    """Test seam — drop the singleton so suites cannot bleed into each other."""
    global _BRIDGE
    if _BRIDGE is not None:
        _BRIDGE.detach()
    _BRIDGE = None


def pump_once(server: Any = None, *, plane: str = "user") -> Optional[float]:
    """One attach-and-drain tick. The single call a host loop needs: it binds
    on first use, re-binds after a bus restart, offers at most one sample to
    the silence gate, and sends the heartbeat when one is due. NEVER raises."""
    try:
        bridge = ensure_attached(server)
        if bridge is None:
            return None
        sent = bridge.drain(plane=plane)
        bridge.heartbeat()
        return sent
    except Exception:  # noqa: BLE001
        return None


async def run_telemetry(server: Any, *, read: Optional[Callable[[], Any]] = None,
                        sleep: Optional[Callable[[float], Any]] = None) -> None:
    """The supervisor's telemetry loop: one :func:`pump_once` per frame at
    ``audio_scope.scope_max_hz``, read each tick so a policy edit applies at
    once. Ends when no ``audio_scope`` policy holds (``scope_gate.settings``
    has said why): with no meaning for voice, quiet and stale there is
    nothing honest to send, and the cockpit -- reading the same file -- shows
    no scope. Cancellation propagates."""
    import asyncio
    from backend.core.ouroboros.ui import scope_gate
    read = read or scope_gate.settings
    sleep = sleep or asyncio.sleep
    while True:
        found = read()
        if found is None:
            return
        pump_once(server, plane="user")
        await sleep(found.frame_s)


# --------------------------------------------------------------------------
# hop 3: client side
# --------------------------------------------------------------------------


def _smoothing() -> float:
    """EMA factor. 0 = frozen, 1 = no smoothing. 0.35 tracks speech onsets
    without visibly stepping when frames are dropped."""
    try:
        return min(1.0, max(0.01, float(
            os.environ.get("JARVIS_MIC_TELEMETRY_SMOOTHING", "0.35"),
        )))
    except (TypeError, ValueError):
        return 0.35


class LevelSmoother:
    """Interpolates between received samples so a lossy transport still looks
    fluid.

    Two mechanisms, because dropped frames and a dead stream need opposite
    treatment:

    * **EMA toward the last received level** — fills the visual gap between
      sparse samples without inventing detail.
    * **Decay toward zero after a silence timeout** — if the daemon stops
      sending entirely (client detached, supervisor died), the meter must fall
      to a flat baseline rather than freeze on the last value. A frozen
      waveform reads as "live and loud" and is the worst possible failure for a
      monitor.
    """

    def __init__(
        self,
        *,
        alpha: Optional[float] = None,
        silence_timeout_s: float = 0.5,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        self._alpha = alpha if alpha is not None else _smoothing()
        self._timeout = max(0.05, float(silence_timeout_s))
        self._clock = clock or time.monotonic
        self._target = 0.0
        self._current = 0.0
        self._last_rx = float("-inf")

    def observe(self, level: float) -> float:
        """Record a received sample."""
        try:
            self._target = min(1.0, max(0.0, float(level)))
        except (TypeError, ValueError):
            return self._current
        self._last_rx = self._clock()
        return self.value()

    def value(self) -> float:
        """Current interpolated level. Call this per UI frame."""
        now = self._clock()
        target = self._target
        if (now - self._last_rx) > self._timeout:
            # Stream went quiet — fall to baseline instead of freezing.
            target = 0.0
        self._current += (target - self._current) * self._alpha
        if abs(self._current) < 1e-4:
            self._current = 0.0
        return min(1.0, max(0.0, self._current))

    def reset(self) -> None:
        self._target = self._current = 0.0
        self._last_rx = float("-inf")


def parse_rms_frame(msg: Any) -> Optional[tuple]:
    """``(level, plane)`` from a decoded UDS frame, or None if it is not an RMS
    frame. Tolerant by design: an unknown/short payload is simply not ours."""
    try:
        from backend.core.ouroboros.governance.comms.duplex.audio_state_ipc import (
            MSG_RMS_LEVEL,
        )
        if not isinstance(msg, dict) or msg.get("type") != MSG_RMS_LEVEL:
            return None
        level = float(msg.get("level", 0.0) or 0.0)
        plane = str(msg.get("plane", "user") or "user")
        return (min(1.0, max(0.0, level)), plane)
    except Exception:  # noqa: BLE001
        return None


__all__ = [
    "LevelSmoother",
    "ensure_attached",
    "get_bridge",
    "pump_once",
    "reset_bridge",
    "MicTelemetryBridge",
    "bridge_enabled",
    "parse_rms_frame",
]
