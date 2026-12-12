"""
local_model_residency - JARVIS's local model leaves RAM while the Mac is thrashing.

WHY
---
2026-11-09, a 16 GB Mac with swap 92% full: the operator heard crackle and
stop-start speech while JARVIS's local J-Prime (Ollama, ``jarvis-prime``,
2.1 GB loaded with ``mmap = false`` -- all of it anonymous RAM) generated for
45 s and then 33 s during the conversation. On a machine that is paging,
a local model is the largest thing JARVIS can give back.

WHAT
----
The memory detector (``memory_quantizer``) already judges thrashing from
page-ins and calls its thrash callbacks on every state change. This module
is one of them:

* ``thrashing`` / ``emergency``: when J-Prime is served by an Ollama on this
  machine (its host is loopback AND ``/api/ps`` answers -- evidence, never a
  port assumed), the local model is PARKED and every model Ollama has loaded
  is unloaded (``keep_alive: 0``); a local endpoint that is not an Ollama is
  never parked: :func:`parked_reason` tells the J-Prime
  client to refuse local requests at once, so nothing loads 2 GB back in
  while the pressure lasts (callers fall back as they do for any J-Prime
  failure);
* ``healthy``: unparked. Nothing is preloaded -- the next request loads it.

A remote J-Prime (a GPU host) is never touched. NEVER raises into the
detector; the unload runs as its own task so the detector's loop is not held.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import time
from dataclasses import dataclass, field
from typing import Any, List, Optional, Set

logger = logging.getLogger("JARVIS.LocalModelResidency")

PRESSURE_STATES = ("thrashing", "emergency")


class LocalModelParked(RuntimeError):
    """A request to the local J-Prime while memory is thrashing: refused at
    once, so the model is not loaded back into a Mac that is paging."""


@dataclass
class _State:
    #: Pressure seen, the unload under way (not yet parked: parking waits for
    #: the evidence that the endpoint IS a local Ollama).
    pressure: bool = False
    parked: bool = False
    reason: str = ""
    since: float = 0.0
    unloaded: List[str] = field(default_factory=list)
    registered_with: int = 0
    tasks: Set[asyncio.Task] = field(default_factory=set)


_STATE = _State()


def is_loopback(host: str) -> bool:
    """*host* names this machine (a loopback address, or a name resolving to one)."""
    h = (host or "").strip().strip("[]")
    if not h:
        return False
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        pass
    try:
        return all(ipaddress.ip_address(info[4][0]).is_loopback
                   for info in socket.getaddrinfo(h, None))
    except OSError:
        return False


def parked_reason(host: str) -> str:
    """Why a request to a J-Prime at *host* must not run now ("" when it may):
    only a local endpoint is parked, and only while memory is thrashing."""
    if _STATE.parked and is_loopback(host):
        return _STATE.reason
    return ""


def status() -> dict:
    return {"parked": _STATE.parked, "reason": _STATE.reason, "since": _STATE.since or None,
            "unloaded": list(_STATE.unloaded)}


def _endpoint() -> Optional[tuple]:
    """(host, port) of the J-Prime the client is configured for."""
    try:
        from backend.core.prime_client import PrimeClientConfig

        cfg = PrimeClientConfig()
        return cfg.prime_host, int(cfg.prime_port)
    except Exception:  # noqa: BLE001
        return None


async def _ollama_loaded(session: Any, root: str) -> Optional[List[str]]:
    """The models an Ollama at *root* has loaded; None when *root* is not an Ollama."""
    try:
        async with session.get(f"{root}/api/ps") as r:
            if r.status != 200:
                return None
            body = await r.json(content_type=None)
    except Exception:  # noqa: BLE001
        return None
    models = (body or {}).get("models")
    if not isinstance(models, list):
        return None
    return [str(m.get("name") or m.get("model") or "") for m in models if isinstance(m, dict)]


async def _unload_local(why: str) -> None:
    import aiohttp

    ep = _endpoint()
    if ep is None or not is_loopback(ep[0]):
        return
    root = f"http://{ep[0]}:{ep[1]}"
    timeout = aiohttp.ClientTimeout(total=_unload_timeout_s())
    async with aiohttp.ClientSession(timeout=timeout) as session:
        loaded = await _ollama_loaded(session, root)
        if loaded is None:
            logger.debug("[Residency] %s is not an Ollama: nothing to unload", root)
            return
        if not _STATE.pressure:                 # memory recovered while we looked
            return
        # Evidence: a local Ollama serves J-Prime. Park it before unloading, so
        # no request reloads it between the two.
        _STATE.parked, _STATE.reason = True, f"memory {why}: the local model is parked"
        freed: List[str] = []
        for name in (n for n in loaded if n):
            try:
                async with session.post(f"{root}/api/generate", json={"model": name, "keep_alive": 0}) as r:
                    if r.status == 200:
                        freed.append(name)
            except Exception as exc:  # noqa: BLE001
                logger.warning("[Residency] could not unload %s: %s: %s", name, type(exc).__name__, exc)
        _STATE.unloaded = freed
        logger.warning("[Residency] memory %s: unloaded the local model%s (%s); local J-Prime parked until "
                       "memory is healthy", why, "s" if len(freed) != 1 else "", ", ".join(freed) or "none loaded")


def _unload_timeout_s() -> float:
    from backend.core.voice_brain_lane import setting_float

    return setting_float("JARVIS_LOCAL_MODEL_UNLOAD_TIMEOUT_S", 10.0, 0.1)


def on_thrash(state: str) -> None:
    """The memory detector's thrash callback."""
    try:
        if state in PRESSURE_STATES:
            first = not _STATE.pressure
            _STATE.pressure = True
            if _STATE.parked:
                _STATE.reason = f"memory {state}: the local model is parked"
            if first:
                _STATE.since = time.time()
                t = asyncio.get_running_loop().create_task(_unload_local(state))
                _STATE.tasks.add(t)
                t.add_done_callback(_STATE.tasks.discard)
        elif state == "healthy" and _STATE.pressure:
            if _STATE.parked:
                logger.info("[Residency] memory healthy: the local model may load again (on demand)")
            _STATE.pressure = False
            _STATE.parked, _STATE.reason, _STATE.since, _STATE.unloaded = False, "", 0.0, []
    except Exception:  # noqa: BLE001 -- never into the detector
        logger.debug("[Residency] thrash callback failed", exc_info=True)


def ensure_registered() -> bool:
    """Subscribe to the memory detector (once per detector instance). True
    when subscribed; False while no detector exists yet (call again later)."""
    try:
        from backend.core.memory_quantizer import get_memory_quantizer_instance

        q = get_memory_quantizer_instance()
        if q is None:
            return False
        if _STATE.registered_with != id(q):
            q.register_thrash_callback(on_thrash)
            _STATE.registered_with = id(q)
            if q.thrash_state in PRESSURE_STATES:
                on_thrash(q.thrash_state)
        return True
    except Exception:  # noqa: BLE001
        return False


def reset_for_tests() -> None:
    global _STATE
    _STATE = _State()


__all__ = ["LocalModelParked", "PRESSURE_STATES", "ensure_registered", "is_loopback", "on_thrash", "parked_reason",
           "reset_for_tests", "status"]
