"""scope_gate -- what the audio scope counts as voice, quiet and stale, and
the producers' silence gate.

Both ends of the scope read one policy section (``audio_scope`` in
``brain_selection_policy.yaml``): the supervisor's producers (the mic bridge
and Karen's phantom tap) decide what to send, and the cockpit decides what it
shows, with the same numbers.

Why a gate. The producers published a level every frame for as long as a
microphone was open -- room tone included -- so a quiet room cost twenty
socket writes and twenty cockpit frames a second, forever. The gate sends:

* a voiced sample (raw RMS at or above ``noise_floor`` and above the room
  gate the normalizer learns), at most ``scope_max_hz`` a second;
* nothing for the quiet samples between words;
* exactly one ``0.0`` once it has been quiet for ``decay_ms`` -- the settle;
* then nothing until voice comes back.

Liveness is not inferred from levels: the mic bridge sends a heartbeat every
``heartbeat_ms`` (see ``MicTelemetryBridge.heartbeat``), so a silent room and
a dead stream can never look alike.

Levels leave here NORMALIZED (0..1 against the source's own decaying peak),
which is what the cockpit has always assumed. The bridge used to send raw RMS
-- about 0.01-0.1 for speech -- so even a working scope barely left its
baseline.

Without a policy that holds, the gate sends nothing and says so once: the
cockpit reads the same file, so it shows no scope rather than a wrong one.
"""
from __future__ import annotations

import logging
import math
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

from backend.core.ouroboros.ui.audio_scope import AdaptiveNormalizer

logger = logging.getLogger(__name__)

SECTION = "audio_scope"
_SECONDS = {"decay_ms": "decay_s", "heartbeat_ms": "heartbeat_s", "stale_ms": "stale_s"}
_said: set = set()


@dataclass(frozen=True)
class ScopeSettings:
    """The ``audio_scope`` policy section, validated."""
    noise_floor: float
    decay_s: float
    heartbeat_s: float
    stale_s: float
    max_hz: float
    history_samples: int

    @property
    def frame_s(self) -> float:
        """The shortest gap between two samples or two frames."""
        return 1.0 / self.max_hz


def _positive(raw: Dict[str, Any], key: str) -> float:
    value = raw.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value <= 0:
        raise ValueError(f"{SECTION}.{key} is not a positive number: {value!r}")
    return float(value)


def parse(raw: Any) -> ScopeSettings:
    """*raw* as settings; ValueError naming what does not hold."""
    if not isinstance(raw, dict):
        raise ValueError(f"{SECTION} is not a mapping")
    history = raw.get("history_samples")
    if isinstance(history, bool) or not isinstance(history, int) or history < 2:
        raise ValueError(f"{SECTION}.history_samples is not a whole number of at least 2: {history!r}")
    found = ScopeSettings(noise_floor=_positive(raw, "noise_floor"), max_hz=_positive(raw, "scope_max_hz"),
                          history_samples=history,
                          **{name: _positive(raw, key) / 1000.0 for key, name in _SECONDS.items()})
    if not found.noise_floor < 1:
        raise ValueError(f"{SECTION}.noise_floor must be below full scale (1): {found.noise_floor}")
    if not found.heartbeat_s < found.stale_s:
        raise ValueError(f"{SECTION}: heartbeat_ms must be shorter than stale_ms, or every stream reads stale")
    if not found.frame_s <= found.decay_s:
        raise ValueError(f"{SECTION}: decay_ms is shorter than one frame at scope_max_hz")
    return found


def say_once(message: str) -> None:
    """Warn once per distinct message (a reader runs many times a second)."""
    if message not in _said:
        _said.add(message)
        logger.warning("[audio_scope] %s", message)


def settings() -> Optional[ScopeSettings]:
    """The policy now; None (said once) when it does not hold."""
    try:
        from backend.core import policy_file
        return parse(policy_file.section(SECTION))
    except Exception as exc:  # noqa: BLE001 -- no scope beats a wrong one
        say_once(f"{SECTION} not read ({exc}); no audio scope is sent or shown")
        return None


def _raw(level: Any) -> float:
    try:
        value = abs(float(level))
    except (TypeError, ValueError):
        return 0.0
    return value if math.isfinite(value) else 0.0


@dataclass
class _Plane:
    normalizer: AdaptiveNormalizer = field(default_factory=AdaptiveNormalizer)
    last_voice: float = -math.inf
    last_sent: float = -math.inf
    settled: bool = True


class SilenceGate:
    """Per plane (``user``, ``system``): which levels go on the socket."""

    def __init__(self, *, read: Callable[[], Optional[ScopeSettings]] = settings,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._read = read
        self._clock = clock
        self._planes: Dict[str, _Plane] = {}
        self._lock = threading.Lock()

    def offer(self, level: Any, plane: str = "user") -> Optional[float]:
        """The normalized level to send for *level*, or None to send nothing
        (module docstring). Never raises."""
        found = self._read()
        if found is None:
            return None
        now = self._clock()
        with self._lock:
            state = self._planes.setdefault(str(plane or "user"), _Plane())
            value = state.normalizer.normalize(_raw(level))
            voiced = value > 0 and _raw(level) >= found.noise_floor
            if voiced:
                state.last_voice, state.settled = now, False
            return _decide(state, value if voiced else None, now, found)


def _decide(state: _Plane, voiced: Optional[float], now: float, found: ScopeSettings) -> Optional[float]:
    """What to send for this sample: *voiced* (rate-capped), the one settle
    once quiet has lasted ``decay_s``, or nothing. A quiet sample inside the
    decay window is never sent -- the cockpit would read its 0.0 as the
    settle, and the scope would blink out between two syllables."""
    if state.settled:
        return None
    if voiced is None:
        if now - state.last_voice < found.decay_s:
            return None
        state.settled = True
        return 0.0
    if now - state.last_sent < found.frame_s:
        return None
    state.last_sent = now
    return voiced


_GATE: Optional[SilenceGate] = None
_GATE_LOCK = threading.Lock()


def default_gate() -> SilenceGate:
    """The process's one gate, shared by every producer in it."""
    global _GATE
    with _GATE_LOCK:
        if _GATE is None:
            _GATE = SilenceGate()
        return _GATE


def publish(server: Any, level: Any, plane: str, gate: Optional[SilenceGate] = None) -> Optional[float]:
    """Offer *level* to *gate* (the process's own by default) and publish
    what it lets through on *server* (an ``AudioStateBroadcaster``); the value
    sent, or None. The one way a producer puts a level on the socket. Never
    raises."""
    try:
        value = (gate or default_gate()).offer(level, plane)
        if value is not None and server is not None:
            server.publish_rms(value, plane)
        return value
    except Exception:  # noqa: BLE001 -- telemetry never perturbs audio
        logger.debug("[audio_scope] publish failed", exc_info=True)
        return None


def reset_for_tests() -> None:
    global _GATE
    with _GATE_LOCK:
        _GATE = None
    _said.clear()


__all__ = ["SECTION", "ScopeSettings", "SilenceGate", "default_gate", "parse", "publish", "reset_for_tests",
           "say_once", "settings"]
