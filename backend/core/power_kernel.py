"""power_kernel - the kernel's side of :mod:`backend.core.power_leases`.

What the kernel's own surfaces ask of the registry, and where the registry's
answer goes, in one place:

* **The microphone listening** (``voice_listening_ac``, an idle lease): taken
  when the Mac audio daemon owns the microphone after boot, for the life of
  the kernel. On mains it keeps the system from idle sleep; on battery it
  counts for nothing (the policy).
* **A voice turn** (``active_turn``, a task lease): taken the moment the
  voice surface leaves idle (hearing, thinking, speaking), renewed at each
  change of that state, let go when it is idle again. A turn stuck in one
  state past its TTL expires.
* **O+V beside the kernel**: told when the Mac must be spared, and when that
  ends (:meth:`backend.core.ov_sibling.OvSibling.on_power`).
* **The faces**: every change goes to the HUD as an ``event:power`` frame
  (and is replayed to a face that connects, :func:`cold_frames`).
* **Speech**: through the one speech function, ``safe_say``.

Voice enrollment, Ghost Hands and O+V's own operations take their leases
where they run. NEVER raises.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Dict, List, Optional

from backend.core import power_leases

logger = logging.getLogger(__name__)

POWER_EVENT = "power"
_STOPS: List[Callable[[], Any]] = []


def payload(state: power_leases.PowerState) -> Dict[str, Any]:
    """The HUD's ``event:power`` payload (``PowerEvent`` in JARVISKit)."""
    return {"type": POWER_EVENT, "command_id": POWER_EVENT, **state.record()}


def cold_frames() -> List[str]:
    """The current power state for a face that has just connected (no ``id:``,
    so its cursor never moves). NEVER raises."""
    try:
        state = power_leases.get().state()
        if state is None:
            return []
        from backend.api.sse_contract import render_jarviskit_frame
        return [render_jarviskit_frame(None, POWER_EVENT, payload(state))]
    except Exception:  # noqa: BLE001
        logger.debug("[PowerKernel] cold frames unavailable", exc_info=True)
        return []


async def _to_faces(state: power_leases.PowerState) -> None:
    try:
        from backend.api.governance_sse_bridge import _SSE_CHANNEL
        from backend.core.event_stream import get_event_stream_if_initialized
        stream = get_event_stream_if_initialized()
        if stream is not None:
            await stream.broadcast_event(_SSE_CHANNEL, payload(state))
    except Exception:  # noqa: BLE001
        logger.debug("[PowerKernel] the faces were not told", exc_info=True)


async def _say(text: str) -> None:
    try:
        from backend.core.supervisor.unified_voice_orchestrator import safe_say
        await safe_say(text, wait=False, source="power_lease")
    except Exception:  # noqa: BLE001
        logger.debug("[PowerKernel] not said: %s", text, exc_info=True)


class VoiceTurns:
    """The voice surface's state, as the ``active_turn`` lease. The surface
    tells from whatever thread noted the change; the lease is handled on the
    registry's loop."""

    def __init__(self, registry: power_leases.Registry, loop: asyncio.AbstractEventLoop) -> None:
        self._registry, self._loop = registry, loop
        self._lease: Optional[power_leases.Lease] = None

    def changed(self, state: str) -> None:
        if not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self.apply, state)

    def apply(self, state: str) -> None:
        from backend.core import voice_activity
        lease = self._lease
        if state == voice_activity.IDLE:
            if lease is not None:
                self._registry.release(lease)
            self._lease = None
        elif lease is None or lease.ended:
            self._lease = self._registry.acquire("active_turn", state)
        else:
            lease.scope = state
            self._registry.renew(lease)


async def begin(*, owns_microphone: Callable[[], bool]) -> Optional[power_leases.Registry]:
    """Start the registry for this kernel and connect its surfaces. Called
    once the Mac audio daemon has decided whether it owns the microphone.
    The registry, or None when it could not start (said)."""
    try:
        registry = power_leases.get()
        registry.speak_with(_say)
        await registry.start()
        registry.watch(_to_faces)
        loop = asyncio.get_running_loop()
        from backend.core import voice_activity
        turns = VoiceTurns(registry, loop)
        _STOPS.append(voice_activity.on_change(turns.changed))
        if owns_microphone():
            registry.acquire("voice_listening_ac", "jarvis-audiod")
        from backend.core import ov_sibling
        sibling = ov_sibling.get()
        registry.watch(lambda state: sibling.on_power(state.yielded, kind=state.spared))
        state = registry.state()
        logger.info("[PowerKernel] %s", state.badge() if state is not None else "started")
        return registry
    except Exception as exc:  # noqa: BLE001
        logger.warning("[PowerKernel] keeping the Mac awake is not available (%s: %s)", type(exc).__name__, exc)
        return None


async def end() -> None:
    """Let go of everything (macOS would drop it with the process anyway)."""
    while _STOPS:
        try:
            _STOPS.pop()()
        except Exception:  # noqa: BLE001
            pass
    try:
        await power_leases.get().stop()
    except Exception:  # noqa: BLE001
        logger.debug("[PowerKernel] stop failed", exc_info=True)


__all__ = ["POWER_EVENT", "VoiceTurns", "begin", "cold_frames", "end", "payload"]
