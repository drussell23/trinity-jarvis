"""
voice_surface - who is the ear and the mouth of the room a client is in.

A voice surface is a microphone and a speaker used together: it hears the
user and it says JARVIS's lines. Two existed on one Mac with no owner
(2026-11-11, 12:49):

* the Mac audio daemon's voice loop (``backend.audio.mac_voice_loop``)
  heard "hello jarvis" and answered through the daemon's voice;
* the web page, open on the same Mac, heard the same words through the
  browser's recogniser, sent them over the WebSocket, and played a second
  answer through its own audio.

Each surface filters the echo of the lines IT spoke. The page knew nothing of
what the daemon said, so the daemon's reply came back as the user's next
command ("Hello how can I help you today hello how can I help you today")
and was answered. The daemon's echo canceller, in turn, has no reference for
audio a page plays.

One room, one surface. The host's surface -- the one that measures its own
echo against a reference and checks who is speaking -- owns the room it is
in. A client in that room (the same machine) is its display: it shows the
turns, sends typed commands, and neither listens nor speaks. A client
elsewhere (another device) is its own room and keeps its own ear and mouth.

This module is the one place that question is answered. It knows no audio
and no transport: the host's surface registers itself here
(:func:`register_host_surface`), a transport asks (:func:`owner_for`,
:func:`statement`, :func:`sink_for`, :func:`refusal`), and the turns a host
surface takes are published (:func:`publish_turn`) for whichever transport
shows them.

Python 3.9+. NEVER raises.
"""
from __future__ import annotations

import ipaddress
import logging
import os
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, FrozenSet, List, Optional

from backend.core.command_identity import VoiceSink
from backend.core.module_identity import unify as _unify_module_identity

_unify_module_identity(__name__)

logger = logging.getLogger(__name__)

#: The two answers to "whose ear and mouth?".
HOST = "host"
CLIENT = "client"

#: What a transport sends a client to tell it the answer, and a host turn.
MESSAGE_TYPE = "voice_surface"
TURN_MESSAGE_TYPE = "voice_turn"

#: Which clients share the host's room: ``auto`` (the default) -- a client
#: whose address is this machine's; ``none`` -- no client does (the operator
#: reaches this host through a tunnel, so a loopback address is a browser
#: somewhere else); ``all`` -- every client does (a reverse proxy in front
#: of a browser on this machine hides its address).
COLOCATION_ENV = "JARVIS_VOICE_COLOCATED_CLIENTS"
_COLOCATION_MODES = ("auto", "all", "none")

USER = "user"
ASSISTANT = "assistant"


@dataclass(frozen=True)
class HostSurface:
    """The host's own ear and mouth, as the code that runs it describes it.

    ``live`` is asked every time: a surface whose daemon has died owns
    nothing, and a client in the room takes its own ear back."""

    name: str
    live: Callable[[], bool]
    #: ``command_id`` -> the sink that says a command's lines on this surface.
    sink_for: Callable[[str], VoiceSink]
    #: ``command_id`` -> how its lines ended on the voice, once every line
    #: handed over for it HAS ended: one of ``SAID_*``. None: a surface that
    #: cannot tell (nobody waits on it). Whoever asked a question aloud
    #: learns from this when it was heard to its end -- or never played.
    said: Optional[Callable[[str], Awaitable[str]]] = None


#: How the lines handed to the voice for one command ended (``HostSurface.said``):
#: every one said to its end; one stopped because someone talked over it; one
#: the voice never played (no audio device, a stale line, the backend
#: detached); the voice itself went away with a line still to end.
SAID_WHOLE = "whole"
SAID_CUT = "cut"
SAID_DROPPED = "dropped"
SAID_LOST = "lost"

_REGISTERED: Optional[HostSurface] = None
_TURN_LISTENERS: List[Callable[[Dict[str, Any]], None]] = []


def register_host_surface(surface: Optional[HostSurface]) -> None:
    """The host's surface (None: it has none any more). The last one wins:
    a host has one microphone to give."""
    global _REGISTERED
    _REGISTERED = surface
    logger.info("[VoiceSurface] host surface: %s", surface.name if surface is not None else "none")


def host_surface() -> Optional[HostSurface]:
    """The host's surface if it is hearing right now, else None."""
    surface = _REGISTERED
    if surface is None:
        return None
    try:
        return surface if surface.live() else None
    except Exception:  # noqa: BLE001 -- a surface that cannot say it is live is not relied on
        logger.debug("[VoiceSurface] %s could not report liveness", surface.name, exc_info=True)
        return None


# -- which clients are in the host's room ----------------------------------

def colocation_mode() -> str:
    raw = (os.environ.get(COLOCATION_ENV) or "").strip().lower()
    if not raw:
        return "auto"
    if raw in _COLOCATION_MODES:
        return raw
    logger.warning("[VoiceSurface] invalid %s=%r; using 'auto' (one of %s)",
                   COLOCATION_ENV, raw, ", ".join(_COLOCATION_MODES))
    return "auto"


def _ip(address: str) -> Optional[Any]:
    """*address* as an IP (an IPv4-mapped IPv6 address as its IPv4 one, an
    interface zone dropped), or None when it is not one."""
    text = (address or "").strip().split("%", 1)[0].strip("[]")
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        return None
    mapped = getattr(ip, "ipv4_mapped", None)
    return mapped if mapped is not None else ip


def host_addresses() -> FrozenSet[Any]:
    """The addresses this machine answers on, read now: interfaces come and
    go (Wi-Fi, a VPN), and a browser on this machine may have dialled any."""
    found = set()
    try:
        import psutil
        for addrs in psutil.net_if_addrs().values():
            for addr in addrs:
                ip = _ip(str(getattr(addr, "address", "") or ""))
                if ip is not None:
                    found.add(ip)
    except Exception:  # noqa: BLE001 -- loopback is still recognised below
        logger.debug("[VoiceSurface] interface addresses unavailable", exc_info=True)
    return frozenset(found)


def colocated(address: Optional[str]) -> bool:
    """Is a client at *address* in the same room as this host's surface --
    that is, on this machine?"""
    mode = colocation_mode()
    if mode != "auto":
        return mode == "all"
    text = (address or "").strip().lower()
    if text == "localhost":
        return True
    ip = _ip(text)
    if ip is None:
        return False          # unknown origin: its own room, it keeps its ear
    return bool(ip.is_loopback) or ip in host_addresses()


# -- the answer ---------------------------------------------------------------

def owner_for(address: Optional[str]) -> str:
    """:data:`HOST` when the host's surface is live and the client at
    *address* is in its room; else :data:`CLIENT`."""
    return HOST if host_surface() is not None and colocated(address) else CLIENT


def statement(address: Optional[str]) -> Dict[str, Any]:
    """What a client is told: who owns the ear and mouth of its room, and why."""
    surface = host_surface()
    here = colocated(address)
    if surface is not None and here:
        owner, reason = HOST, f"{surface.name} is listening and speaking on this machine"
    elif surface is None:
        owner, reason = CLIENT, "this host has no voice surface of its own running"
    else:
        owner, reason = CLIENT, "this client is on another device"
    return {"type": MESSAGE_TYPE, "owner": owner, "surface": surface.name if surface is not None else None,
            "colocated": here, "reason": reason}


def sink_for(address: Optional[str], command_id: str, client_sink: Optional[VoiceSink]) -> Optional[VoiceSink]:
    """Where the lines of a command from the client at *address* are said:
    on the host's surface when it owns the room (so its echo canceller hears
    them as its own), else wherever the client's transport says
    (*client_sink*; None is the host's speakers, as before)."""
    if owner_for(address) != HOST:
        return client_sink
    surface = host_surface()
    if surface is None:        # went away between the two questions
        return client_sink
    try:
        return surface.sink_for(command_id)
    except Exception:  # noqa: BLE001
        logger.warning("[VoiceSurface] %s gave no sink; the client's is used", surface.name, exc_info=True)
        return client_sink


def refusal(spoken: bool, address: Optional[str]) -> Optional[Dict[str, Any]]:
    """A SPOKEN command from a client whose room the host owns is the same
    words a second time: the host's surface heard them too. The statement
    refusing it, or None when the command stands (typed, or the client's own
    room). The refusal does not depend on the client having obeyed
    :func:`statement`: a page that never read it cannot answer twice."""
    if not spoken or owner_for(address) != HOST:
        return None
    return {**statement(address), "refused": "spoken_command",
            "detail": "heard by the host's own surface; not run a second time"}


# -- the turns a host surface takes ----------------------------------------------

def subscribe_turns(listener: Callable[[Dict[str, Any]], None]) -> Callable[[], None]:
    """Call *listener* with each turn a host surface takes; returns the undo."""
    _TURN_LISTENERS.append(listener)

    def undo() -> None:
        try:
            _TURN_LISTENERS.remove(listener)
        except ValueError:
            pass
    return undo


def publish_turn(role: str, text: str, *, command_id: str = "", surface: str = "", outcome: str = "") -> None:
    """A turn taken on a host surface: what the user was heard to say
    (:data:`USER`) or what JARVIS answered (:data:`ASSISTANT`). A display in
    the room shows it; with no listener it goes nowhere."""
    if not str(text or "").strip():
        return
    turn = {"type": TURN_MESSAGE_TYPE, "role": role, "text": str(text), "command_id": command_id,
            "surface": surface, "outcome": outcome}
    for listener in list(_TURN_LISTENERS):
        try:
            listener(dict(turn))
        except Exception:  # noqa: BLE001 -- a display's fault never reaches the voice loop
            logger.debug("[VoiceSurface] turn listener failed", exc_info=True)


def reset() -> None:
    """Testing seam."""
    global _REGISTERED
    _REGISTERED = None
    del _TURN_LISTENERS[:]


__all__ = ["ASSISTANT", "CLIENT", "COLOCATION_ENV", "HOST", "HostSurface", "MESSAGE_TYPE", "TURN_MESSAGE_TYPE",
           "USER", "colocated", "colocation_mode", "host_addresses", "host_surface", "owner_for",
           "publish_turn", "refusal", "register_host_surface", "reset", "sink_for", "statement",
           "subscribe_turns"]
