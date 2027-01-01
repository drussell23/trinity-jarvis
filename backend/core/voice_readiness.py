"""voice_readiness -- the checklist's "Voice" line follows the voice.

The pre-flight checklist exercised the voice once, at boot. A voice that was
not ready then (a busy Mac, the audio service still warming its speaker)
stayed "not ready" on the checklist for the session, whatever happened next:
on 2026-12-27 JARVIS answered aloud for twelve minutes under a checklist
that said its voice did not work.

:func:`follow` keeps asking until the voice passes, then says so and puts it
in the one statement of health (``health_snapshot.amended``):

* at once when the audio service says its voice changed
  (:func:`voice_changed`, from the voice loop's ``voice.health``);
* otherwise after a wait from the policy (``voice_readiness``):
  ``retry_first_s``, growing by ``retry_backoff`` to ``retry_max_s``.

It ends when the voice passes, or with its task (the kernel's shutdown).
Standard library only at import. NEVER raises (a cancellation passes).
"""
from __future__ import annotations

import asyncio
import logging
import sys
from typing import Any, Awaitable, Callable, Dict, Optional

logger = logging.getLogger(__name__)

SECTION = "voice_readiness"
KEY = "voice"
#: What holds where the policy cannot be read.
_FALLBACK = {"retry_first_s": 2.0, "retry_backoff": 2.0, "retry_max_s": 60.0}
#: The loop's event that says "the audio service's voice changed", by loop.
_changed: Dict[int, asyncio.Event] = {}


def policy() -> Dict[str, float]:
    """``voice_readiness``: each key a positive number, else its fallback."""
    try:
        from backend.core import policy_file
        found = policy_file.section(SECTION)
    except Exception:  # noqa: BLE001 -- no policy: it still follows the voice
        found = {}
    out = dict(_FALLBACK)
    for key in out:
        value = found.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
            out[key] = float(value)
    out["retry_backoff"] = max(1.0, out["retry_backoff"])
    return out


def daemon_voice_state() -> str:
    """What the audio service last said of its own voice ("ready",
    "starting", "degraded", "missing"), "" when no audio service runs here.
    Reads a module already loaded: a question never starts the service."""
    for name in ("backend.audio.mac_audio_daemon", "audio.mac_audio_daemon"):
        try:
            loop = getattr(sys.modules.get(name), "voice_loop", lambda: None)()
            state = (getattr(loop, "voice_health", None) or {}).get("state")
            if state:
                return str(state)
        except Exception:  # noqa: BLE001
            continue
    return ""


def _event() -> asyncio.Event:
    loop = asyncio.get_running_loop()
    return _changed.setdefault(id(loop), asyncio.Event())


def voice_changed() -> None:
    """The audio service said its voice changed: whoever follows the voice
    looks now. Called on the loop; outside one it is nothing."""
    try:
        _event().set()
    except RuntimeError:
        pass


async def _changed_within(wait: float) -> bool:
    """Wait *wait* seconds, or less when the voice changes (True then)."""
    event = _event()
    try:
        await asyncio.wait_for(event.wait(), timeout=wait)
    except asyncio.TimeoutError:
        return False
    event.clear()
    return True


async def follow(probe: Callable[[float], Awaitable[Any]], *, limit: float,
                 said: Optional[Callable[[Any], None]] = None) -> bool:
    """Until *probe* (the checklist's voice probe) passes: ask again when the
    voice changes, else after the policy's wait; each answer amends the
    statement of health, and the pass is told to *said*. True when it passed."""
    from backend.core import health_snapshot
    found = policy()
    wait = found["retry_first_s"]
    while True:
        changed = await _changed_within(wait)
        try:
            outcome = await asyncio.wait_for(probe(limit), timeout=limit)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 -- not an answer: asked again
            logger.debug("[VoiceReadiness] probe failed", exc_info=True)
            outcome = None
        if outcome is not None:
            health_snapshot.amended(KEY, outcome)
            if getattr(outcome.status, "value", outcome.status) == "go":
                _tell(said, outcome)
                return True
        wait = found["retry_first_s"] if changed else min(found["retry_max_s"], wait * found["retry_backoff"])


def _tell(said: Optional[Callable[[Any], None]], outcome: Any) -> None:
    logger.info("[VoiceReadiness] the voice is ready: %s", getattr(outcome, "detail", ""))
    try:
        if said is not None:
            said(outcome)
    except Exception:  # noqa: BLE001 -- the statement of health already holds it
        logger.debug("[VoiceReadiness] not said", exc_info=True)


def needs_following(report: Any) -> bool:
    """Does *report* hold a voice item that was exercised and did not pass?"""
    for result in getattr(report, "results", ()):
        if result.item.key == KEY:
            return getattr(result.outcome.status, "value", "") in ("no_go", "limited")
    return False


__all__ = ["KEY", "SECTION", "daemon_voice_state", "follow", "needs_following", "policy", "voice_changed"]
