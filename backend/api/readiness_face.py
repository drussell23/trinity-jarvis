"""readiness_face - the supervisor's readiness, as JARVIS's face shows it.

The native HUD (``JARVIS-Apple/JARVISHUD``) draws one presence on the halo and
the menu-bar icon: green when JARVIS is ready, yellow while it starts or runs
degraded, red when it is not there. It learns the first two from the event
stream it reads (``/api/stream/{device}``): daemon frames carrying a
``lifecycle`` of SYSTEM_HYDRATING / SYSTEM_READY / SYSTEM_DEGRADED, which its
``SystemStatusStore`` decodes.

In ``unified_supervisor.py`` nothing published them. Only the service-mode
surface did (``progressive_hydration.HydrationOrchestrator``), for its own
subsystem list; an interactive boot sent the face no lifecycle at all, so a
face could tell only whether a socket was open, not whether anything behind
it could answer.

The supervisor already has ONE readiness authority -- the boot DAG and its
tiers (``backend.core.progressive_readiness``). This module is its projection
for the face, and nothing else:

* **what** -- below ``JARVIS_FACE_READY_TIER`` (default ``ACTIVE_LOCAL``: the
  tier at which commands, voice and queries are served) the body is
  HYDRATING, naming what it is still doing; at or above it, READY -- or
  DEGRADED when a node that tier required failed (a tier advances on failure
  too), naming which. A DAG nothing has written to says nothing: a process
  whose boot is not driven by the supervisor (the service surface) keeps its
  own lifecycle source.
* **live** -- a state listener on the authority publishes each change onto the
  EventStream channel the governance bridge already uses, rendered by the
  bridge's own renderer (one wire shape), only when what the face would show
  changes.
* **on connect** -- the device stream's cold-start reconciliation appends the
  CURRENT projection (not history): a face that connects after the body is
  ready is told so at once, without waiting for a change that may never come.

Every entry point NEVER raises.
"""
from __future__ import annotations

import asyncio
import logging
import os
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("JARVIS.ReadinessFace")

READY_TIER_ENV = "JARVIS_FACE_READY_TIER"
_DEFAULT_READY_TIER = "ACTIVE_LOCAL"
#: How the face's lifecycle events are attributed (``op_id``).
_OP_ID = "readiness"


def ready_tier() -> Any:
    """The tier at which the face shows JARVIS as ready (``JARVIS_FACE_READY_TIER``,
    a ``ReadinessTier`` name; unset or unknown: ACTIVE_LOCAL, logged)."""
    from backend.core.progressive_readiness import ReadinessTier
    raw = (os.environ.get(READY_TIER_ENV) or "").strip().upper()
    if raw:
        try:
            return ReadinessTier[raw]
        except KeyError:
            logger.warning("[ReadinessFace] %s=%r is not a readiness tier (%s); using %s", READY_TIER_ENV, raw,
                           ", ".join(t.name for t in ReadinessTier), _DEFAULT_READY_TIER)
    return ReadinessTier[_DEFAULT_READY_TIER]


def _names(names: List[str]) -> str:
    return ", ".join(n.replace("_", " ") for n in names)


def lifecycle(readiness: Any) -> Optional[Tuple[str, str, str]]:
    """``(kind, message, state)`` for the face from the readiness authority,
    or None when its DAG is empty (this process's boot is not the
    supervisor's to describe). NEVER raises."""
    from backend.api.progressive_hydration import SYSTEM_DEGRADED, SYSTEM_HYDRATING, SYSTEM_READY
    try:
        snap = readiness.snapshot()
        if not snap.get("nodes"):
            return None
        tier = readiness.tier
        if tier < ready_tier():
            pending = list(snap.get("pending") or [])
            return (SYSTEM_HYDRATING, _names(pending) if pending else "booting", tier.name.lower())
        failed = sorted(n for n, status in readiness.tier_outcomes(tier).items() if status == "failed")
        if failed:
            return (SYSTEM_DEGRADED, f"{_names(failed)} failed", tier.name.lower())
        return (SYSTEM_READY, "ready", tier.name.lower())
    except Exception:  # noqa: BLE001
        logger.debug("[ReadinessFace] readiness unreadable", exc_info=True)
        return None


def payload(readiness: Any) -> Optional[Dict[str, Any]]:
    """The daemon-frame payload for the face, rendered by the governance
    bridge's renderer (the one wire shape the HUD decodes). NEVER raises."""
    state = lifecycle(readiness)
    if state is None:
        return None
    try:
        from backend.api.governance_sse_bridge import GovernanceSSEBridge
        from backend.api.progressive_hydration import HYDRATION_TOPIC, lifecycle_event
        kind, message, tier = state
        event = SimpleNamespace(topic=HYDRATION_TOPIC,
                                payload=lifecycle_event(kind, state=tier, op_id=_OP_ID, message=message))
        return GovernanceSSEBridge._render(event)
    except Exception:  # noqa: BLE001
        logger.debug("[ReadinessFace] render failed", exc_info=True)
        return None


def cold_frames() -> List[str]:
    """The current projection as reconciliation frames for a face that has
    just connected (no ``id:``, so the Last-Event-ID cursor never moves).
    NEVER raises."""
    try:
        from backend.api.sse_contract import render_jarviskit_frame
        from backend.core.progressive_readiness import get_readiness
        p = payload(get_readiness())
        return [render_jarviskit_frame(None, "daemon", p)] if p is not None else []
    except Exception:  # noqa: BLE001
        logger.debug("[ReadinessFace] cold frames unavailable", exc_info=True)
        return []


class ReadinessFacePublisher:
    """Publishes each change of the projection onto the face's stream."""

    def __init__(self) -> None:
        self._last: Optional[Tuple[str, str, str]] = None
        self._installed = False
        self.stats: Dict[str, int] = {"published": 0, "no_stream": 0, "errors": 0}

    @property
    def installed(self) -> bool:
        return self._installed

    def install(self) -> bool:
        """Listen to the readiness authority. Idempotent. NEVER raises."""
        if self._installed:
            return True
        try:
            from backend.core.progressive_readiness import get_readiness
            readiness = get_readiness()
            readiness.on_state_change(self._changed)
            self._installed = True
            self._last = lifecycle(readiness)   # what a connecting face is told
            return True
        except Exception:  # noqa: BLE001
            logger.debug("[ReadinessFace] install failed", exc_info=True)
            return False

    def _changed(self, readiness: Any) -> None:
        state = lifecycle(readiness)
        if state is None or state == self._last:
            return
        self._last = state
        p = payload(readiness)
        if p is None:
            return
        try:
            asyncio.get_running_loop().create_task(self._send(p))
        except RuntimeError:
            # Changed off the loop: a face that connects is told by cold_frames().
            pass

    async def _send(self, p: Dict[str, Any]) -> None:
        try:
            from backend.api.governance_sse_bridge import _SSE_CHANNEL
            from backend.core.event_stream import get_event_stream_if_initialized
            es = get_event_stream_if_initialized()
            if es is None:
                self.stats["no_stream"] += 1
                return
            if await es.broadcast_event(_SSE_CHANNEL, p) > 0:
                self.stats["published"] += 1
            else:
                self.stats["no_stream"] += 1
        except Exception:  # noqa: BLE001
            self.stats["errors"] += 1
            logger.debug("[ReadinessFace] publish failed", exc_info=True)


_PUBLISHER: Optional[ReadinessFacePublisher] = None


def install_readiness_face() -> ReadinessFacePublisher:
    """The process's publisher, listening. Idempotent. NEVER raises."""
    global _PUBLISHER
    if _PUBLISHER is None:
        _PUBLISHER = ReadinessFacePublisher()
    _PUBLISHER.install()
    return _PUBLISHER


def reset_readiness_face() -> None:
    """Testing seam."""
    global _PUBLISHER
    _PUBLISHER = None


__all__ = ["READY_TIER_ENV", "ReadinessFacePublisher", "cold_frames", "install_readiness_face", "lifecycle",
           "payload", "ready_tier", "reset_readiness_face"]
