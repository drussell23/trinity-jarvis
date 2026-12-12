"""
host_topology - which machine am I, and what is behind me?

JARVIS runs in two shapes, and the voice path is different in each:

* **a Mac alone** -- the Mac hears, thinks (DoubleWord) and speaks;
* **a Mac Body with the Windows/WSL2 Engine** (the RTX 5090) -- the Mac still
  hears and speaks (Daniel is Mac-only by licence and the microphone is
  there), while the Engine adds local brains (J-Prime) that exist only when it
  answers.

This module resolves ONE answer from evidence -- never from a flag:

    platform            sys.platform, plus the kernel's own WSL marker
                        (``compute_topology.wsl_kernel_marker``) -- an inherited
                        ``WSL_DISTRO_NAME`` alone does not make a Mac a WSL guest
    audio hardware      ``jarvis-audiod devices --json`` (CoreAudio, read-only:
                        enumerating devices opens no stream)
    the operator        whether the person at the controls is here, driving
                        this desktop remotely (RDP into the PC from the Mac's
                        Windows App, VNC), or looking at ANOTHER machine's
                        desktop from here (``operator_session``)
    the Engine          a CONNECTED Body/Engine link published by a live link
                        process (``link_presence``), or a J-Prime that answers
                        its readiness probe (``trinity_siblings``) at an address
                        that is not this host (``compute_topology`` aliases)

and re-evaluates when the link's published state changes, so "the link came
up" and "the link dropped" move the answer without a restart.

Consequences, read by the callers:

* :attr:`TopologyReading.may_run_audio_daemon` -- macOS with an input AND an
  output device. In WSL2 / on the Engine it is always False: no microphone, no
  speaker, and Daniel may not run there.
* :attr:`TopologyReading.speech_destination` -- ``local_daemon`` on a Mac;
  ``remote_body`` on the Engine with a connected Body (the reply goes back as
  TEXT over the link to the Body's daemon); ``none`` when nobody can speak it
  (an Engine whose Body is asleep): the turn is answered in text, never queued
  to be spoken later.
* :attr:`TopologyReading.lanes` -- DoubleWord is host-independent; the J-Prime
  lane is available only when J-Prime itself answers (an Engine reachable with
  J-Prime down offers only DoubleWord). Step 3's lane selection reads this
  through ``provider_topology`` / ``cognition_lanes`` (wired in Phase B).

NEVER raises: an unresolvable host is ``UNKNOWN`` and claims nothing.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import enum
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

from backend.core.operator_session import OperatorSession
from backend.core.operator_session import probe as probe_operator_session

logger = logging.getLogger("JARVIS.HostTopology")

TOPOLOGY_SCHEMA = "host_topology.1"


class HostRole(str, enum.Enum):
    MAC_STANDALONE = "mac_standalone"
    MAC_BODY_WITH_REMOTE_ENGINE = "mac_body_with_remote_engine"
    WSL_ENGINE = "wsl_engine"
    LINUX_HOST = "linux_host"          # Linux that is not a WSL guest (VM, container)
    WINDOWS_HOST = "windows_host"      # native Windows CPython
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class AudioEvidence:
    probed: bool
    inputs: int = 0
    outputs: int = 0
    default_input: str = ""
    default_output: str = ""
    source: str = ""
    error: str = ""


@dataclass(frozen=True)
class EngineEvidence:
    reachable: bool
    via: str = ""                      # "link" | "jprime" | ""
    link_state: str = ""
    link_peers: Tuple[str, ...] = ()
    stale_links: int = 0
    jprime_state: str = ""             # serving | lent | down | unknown
    jprime_url: str = ""
    jprime_remote: bool = False


@dataclass(frozen=True)
class TopologyReading:
    role: HostRole
    platform: str
    wsl_kernel: bool
    audio: AudioEvidence
    engine: EngineEvidence
    #: Bodies connected to this Engine (WSL_ENGINE only), by node id.
    bodies: Tuple[str, ...] = ()
    evidence: Tuple[str, ...] = ()
    measured_at: float = field(default_factory=time.time)
    #: Where the operator is (here, driving this desktop remotely, or
    #: looking at another machine's desktop from here).
    operator: OperatorSession = field(default_factory=OperatorSession)

    @property
    def os_name(self) -> str:
        """The host OS as a person names it; a WSL guest says so."""
        from backend.core.host_platform import os_display_name

        return "Linux (WSL2 on Windows)" if self.wsl_kernel else os_display_name(self.platform)

    def describe(self) -> str:
        """One line: the OS, the role, and where the operator is."""
        return f"{self.os_name}, {self.role.value}; {self.operator.describe()}"

    @property
    def is_mac(self) -> bool:
        return self.role in (HostRole.MAC_STANDALONE, HostRole.MAC_BODY_WITH_REMOTE_ENGINE)

    @property
    def may_run_audio_daemon(self) -> bool:
        return self.is_mac and self.audio.probed and self.audio.inputs > 0 and self.audio.outputs > 0

    @property
    def speech_destination(self) -> str:
        if self.is_mac:
            return "local_daemon" if self.may_run_audio_daemon else "none"
        if self.role is HostRole.WSL_ENGINE and self.bodies:
            return "remote_body"
        return "none"

    @property
    def lanes(self) -> Dict[str, bool]:
        return {"doubleword": True, "jprime": self.engine.jprime_state == "serving"}

    def to_dict(self) -> Dict[str, Any]:
        return {"schema": TOPOLOGY_SCHEMA, "role": self.role.value, "platform": self.platform,
                "wsl_kernel": self.wsl_kernel, "audio": self.audio.__dict__, "engine": {
                    **self.engine.__dict__, "link_peers": list(self.engine.link_peers)},
                "bodies": list(self.bodies), "may_run_audio_daemon": self.may_run_audio_daemon,
                "speech_destination": self.speech_destination, "lanes": self.lanes,
                "operator": self.operator.to_dict(), "os": self.os_name, "describe": self.describe(),
                "evidence": list(self.evidence), "measured_at": self.measured_at}


# ---------------------------------------------------------------------------
# Probes (each injectable; each NEVER raises)
# ---------------------------------------------------------------------------


def probe_wsl_kernel() -> bool:
    try:
        from backend.core.ouroboros.governance.compute_topology import wsl_kernel_marker
        return wsl_kernel_marker()
    except Exception:  # noqa: BLE001
        return False


def audio_probe_timeout_s() -> float:
    try:
        return max(0.5, float(os.environ.get("JARVIS_HOST_TOPOLOGY_AUDIO_TIMEOUT_S", "") or 5.0))
    except ValueError:
        return 5.0


async def probe_audio() -> AudioEvidence:
    """CoreAudio devices through the daemon binary (macOS only)."""
    if not sys.platform.startswith("darwin"):
        return AudioEvidence(probed=True, source="not_macos")
    try:
        from backend.audio.mac_audio_daemon import daemon_binary
        binary = daemon_binary()
    except Exception as exc:  # noqa: BLE001
        return AudioEvidence(probed=False, error=f"binary lookup: {exc}")
    if binary is None:
        return AudioEvidence(probed=False, error="jarvis-audiod is not built")
    # Spawned on a worker thread (``bounded_subprocess.run_bounded_async``):
    # ``asyncio.create_subprocess_exec`` forks on the loop thread, and forking
    # this kernel held the loop 0.89 s at boot (stall dump 2026-11-18 11:16).
    try:
        from backend.core.bounded_subprocess import run_bounded_async
        done = await run_bounded_async([str(binary), "devices", "--json"], timeout=audio_probe_timeout_s(),
                                       key="jarvis-audiod devices")
        if done is None:
            return AudioEvidence(probed=False, error="device probe gave no answer (timed out, or could not start)")
        if done.returncode != 0:
            return AudioEvidence(probed=False, error=f"device probe exited {done.returncode}")
        doc = json.loads((done.stdout or b"").decode("utf-8") or "{}")
        return AudioEvidence(probed=True, inputs=len(doc.get("inputs") or []), outputs=len(doc.get("outputs") or []),
                             default_input=str(doc.get("default_input") or ""),
                             default_output=str(doc.get("default_output") or ""), source="jarvis-audiod devices")
    except Exception as exc:  # noqa: BLE001
        return AudioEvidence(probed=False, error=f"{type(exc).__name__}: {exc}")


def probe_links() -> List[Any]:
    try:
        from backend.core.ouroboros.governance.link_presence import read_presences
        return read_presences()
    except Exception:  # noqa: BLE001
        return []


def _host_is_local(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or "").lower()
        if not host:
            return True
        from backend.core.ouroboros.governance.compute_topology import _local_host_aliases
        return host in _local_host_aliases()
    except Exception:  # noqa: BLE001
        return True                     # unproven remoteness is not a remote Engine


async def probe_jprime() -> Tuple[str, str]:
    """(state, url) of J-Prime by its declared readiness probe, off the loop."""
    try:
        from backend.core.ouroboros.governance import trinity_siblings as ts
        url = ts._jprime_url()
        state = await asyncio.get_running_loop().run_in_executor(None, ts.sibling_runtime_state, "jprime")
        return str(state), str(url)
    except Exception as exc:  # noqa: BLE001
        logger.debug("[HostTopology] J-Prime probe unavailable: %s", exc)
        return "unknown", ""


# ---------------------------------------------------------------------------
# Resolution (pure, given the evidence)
# ---------------------------------------------------------------------------


def classify(*, platform: str, wsl_kernel: bool, audio: AudioEvidence, links: List[Any],
             jprime: Tuple[str, str], jprime_remote: Optional[bool] = None,
             operator: Optional[OperatorSession] = None) -> TopologyReading:
    """The topology from evidence. Pure; the tests drive it directly."""
    import dataclasses

    reading = _classify(platform=platform, wsl_kernel=wsl_kernel, audio=audio, links=links, jprime=jprime,
                        jprime_remote=jprime_remote)
    operator = operator or OperatorSession()
    return dataclasses.replace(reading, operator=operator,
                               evidence=reading.evidence + (f"operator={operator.kind}"
                                                            f"{' via ' + operator.via if operator.via else ''}",))


def _classify(*, platform: str, wsl_kernel: bool, audio: AudioEvidence, links: List[Any],
              jprime: Tuple[str, str], jprime_remote: Optional[bool] = None) -> TopologyReading:
    evidence: List[str] = [f"platform={platform}", f"wsl_kernel={wsl_kernel}"]
    connected = [p for p in links if getattr(p, "connected", False)]
    stale = [p for p in links if getattr(p, "stale", False)]
    if stale:
        evidence.append(f"stale_link_records={len(stale)}")
    jstate, jurl = jprime
    remote = (not _host_is_local(jurl)) if jprime_remote is None else jprime_remote
    if platform.startswith("darwin"):
        client_links = [p for p in connected if p.side == "client"]
        via = "link" if client_links else ("jprime" if jstate == "serving" and remote else "")
        engine = EngineEvidence(
            reachable=bool(via), via=via, link_state=client_links[0].state if client_links else "",
            link_peers=tuple(sorted({p.peer_node or p.peer_host for p in client_links})),
            stale_links=len(stale), jprime_state=jstate, jprime_url=jurl, jprime_remote=remote)
        role = HostRole.MAC_BODY_WITH_REMOTE_ENGINE if engine.reachable else HostRole.MAC_STANDALONE
        evidence.append(f"audio inputs={audio.inputs} outputs={audio.outputs} ({audio.source or audio.error})")
        evidence.append(f"engine via={via or 'none'} jprime={jstate}{' remote' if remote else ''}")
        return TopologyReading(role, platform, wsl_kernel, audio, engine, (), tuple(evidence))
    if platform.startswith("linux"):
        server_links = [p for p in connected if p.side == "server"]
        bodies = tuple(sorted({p.peer_node or f"pid{p.pid}" for p in server_links}))
        engine = EngineEvidence(reachable=True, via="self", link_state=server_links[0].state if server_links else "",
                                link_peers=bodies, stale_links=len(stale), jprime_state=jstate, jprime_url=jurl,
                                jprime_remote=remote)
        evidence.append(f"bodies={len(bodies)}")
        role = HostRole.WSL_ENGINE if wsl_kernel else HostRole.LINUX_HOST
        return TopologyReading(role, platform, wsl_kernel, audio, engine, bodies, tuple(evidence))
    if platform.startswith("win"):
        return TopologyReading(HostRole.WINDOWS_HOST, platform, False, audio,
                               EngineEvidence(reachable=False, jprime_state=jstate, jprime_url=jurl), (), tuple(evidence))
    return TopologyReading(HostRole.UNKNOWN, platform, wsl_kernel, audio,
                           EngineEvidence(reachable=False), (), tuple(evidence))


def choose_body(bodies: Tuple[str, ...], *, origin: str = "", recent: Tuple[str, ...] = ()) -> Optional[str]:
    """Which Body speaks a reply when several are connected (two Macs on one
    Engine): the one whose user asked; else the most recently active one still
    connected; else none (more than one and no evidence -- speaking on the
    wrong Mac is worse than answering in text)."""
    if origin and origin in bodies:
        return origin
    for b in recent:
        if b in bodies:
            return b
    return bodies[0] if len(bodies) == 1 else None


# ---------------------------------------------------------------------------
# Resolver (cached, re-evaluated on link changes)
# ---------------------------------------------------------------------------


def refresh_s() -> float:
    try:
        return max(1.0, float(os.environ.get("JARVIS_HOST_TOPOLOGY_REFRESH_S", "") or 30.0))
    except ValueError:
        return 30.0


class HostTopologyResolver:
    def __init__(self, *, audio: Optional[Callable[[], Awaitable[AudioEvidence]]] = None,
                 links: Optional[Callable[[], List[Any]]] = None,
                 jprime: Optional[Callable[[], Awaitable[Tuple[str, str]]]] = None,
                 wsl: Optional[Callable[[], bool]] = None, platform: Optional[str] = None,
                 link_signature: Optional[Callable[[], str]] = None,
                 operator: Optional[Callable[..., Awaitable[OperatorSession]]] = None) -> None:
        self._audio = audio or probe_audio
        self._links = links or probe_links
        self._jprime = jprime or probe_jprime
        self._wsl = wsl or probe_wsl_kernel
        self._operator = operator or probe_operator_session
        self._platform = platform or sys.platform
        self._signature = link_signature or self._default_signature
        self._reading: Optional[TopologyReading] = None
        self._sig = ""
        self._at = 0.0
        # Created on first use, inside the loop that uses it (Python 3.9 binds
        # an asyncio.Lock to the loop current at construction).
        self._lock: Optional[asyncio.Lock] = None
        self._subs: List[Callable[[TopologyReading, Optional[TopologyReading]], Any]] = []

    @staticmethod
    def _default_signature() -> str:
        try:
            from backend.core.ouroboros.governance.link_presence import signature
            return signature()
        except Exception:  # noqa: BLE001
            return ""

    @property
    def cached(self) -> Optional[TopologyReading]:
        """The last resolved reading, without probing (None before the first)."""
        return self._reading

    def subscribe(self, fn: Callable[[TopologyReading, Optional[TopologyReading]], Any]) -> None:
        """Called with (new, old) whenever the role, lanes or speech destination change."""
        self._subs.append(fn)

    async def resolve(self, *, force: bool = False) -> TopologyReading:
        if self._lock is None:
            self._lock = asyncio.Lock()
        async with self._lock:
            sig = self._signature()
            fresh = self._reading is not None and sig == self._sig and time.monotonic() - self._at < refresh_s()
            if fresh and not force:
                return self._reading  # type: ignore[return-value]
            try:
                wsl_kernel = self._wsl()
                audio, jprime, operator = await asyncio.gather(
                    self._audio(), self._jprime(), self._operator(platform=self._platform, wsl_kernel=wsl_kernel))
                reading = classify(platform=self._platform, wsl_kernel=wsl_kernel, audio=audio,
                                   links=self._links(), jprime=jprime, operator=operator)
            except Exception as exc:  # noqa: BLE001
                reading = TopologyReading(HostRole.UNKNOWN, self._platform, False,
                                          AudioEvidence(probed=False, error=str(exc)), EngineEvidence(False),
                                          (), (f"resolution failed: {exc}",))
            old, self._reading, self._sig, self._at = self._reading, reading, sig, time.monotonic()
        if old is None or _material(old) != _material(reading):
            logger.info("[HostTopology] %s (%s)", reading.describe(), "; ".join(reading.evidence))
            for fn in list(self._subs):
                try:
                    r = fn(reading, old)
                    if asyncio.iscoroutine(r):
                        await r
                except Exception:  # noqa: BLE001
                    logger.debug("[HostTopology] subscriber failed", exc_info=True)
        return reading

    async def watch(self, stop: asyncio.Event, *, poll_s: float = 1.0) -> None:
        """Re-resolve when the link's published state changes, and on the
        refresh period otherwise. Returns when *stop* is set."""
        while not stop.is_set():
            await self.resolve()
            try:
                await asyncio.wait_for(stop.wait(), timeout=poll_s)
            except asyncio.TimeoutError:
                pass


def _material(r: TopologyReading) -> Tuple[Any, ...]:
    return (r.role, r.may_run_audio_daemon, r.speech_destination, tuple(sorted(r.lanes.items())), r.bodies,
            r.operator.kind, r.operator.protocol, r.operator.peer)


_RESOLVER: Optional[HostTopologyResolver] = None


def get_host_topology() -> HostTopologyResolver:
    global _RESOLVER
    if _RESOLVER is None:
        _RESOLVER = HostTopologyResolver()
    return _RESOLVER


def reset_host_topology() -> None:
    """Testing seam."""
    global _RESOLVER
    _RESOLVER = None


__all__ = ["AudioEvidence", "EngineEvidence", "HostRole", "HostTopologyResolver", "TopologyReading",
           "choose_body", "classify", "get_host_topology", "reset_host_topology"]
