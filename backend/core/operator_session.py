"""
operator_session - is the person at the controls HERE, or somewhere else?

The host's OS says what JARVIS can call; it does not say where the operator
is. Three shapes look identical to ``sys.platform`` and are not:

* **a local desktop** -- this machine's microphone, speakers, screen and
  keyboard are the operator's;
* **this desktop driven remotely** (``remote_host``) -- the Windows PC
  reached from the Mac through Windows App (RDP), or a Mac/Linux desktop
  under VNC: the devices JARVIS sees here are whatever the CLIENT redirects
  (no microphone means the client's redirection is off, not that none
  exists), and the operator is looking at a picture of this screen on
  another one;
* **this machine showing a remote desktop** (``remote_client``) -- the Mac
  running Windows App connected to the PC: the window in front of the
  operator is ANOTHER computer's screen, and keystrokes typed into it land
  on that computer.

Evidence, never a flag, and every probe answers ``unknown`` rather than
guessing:

    native Windows   GetSystemMetrics(SM_REMOTESESSION), or the console
                     session (registry ``GlassSessionId``) differing from this
                     process's session -- the check Microsoft documents, which
                     SM_REMOTESESSION alone misses for some RDP sessions. Both
                     LIVE: ``%SESSIONNAME%`` is only a label (inherited, so it
                     goes stale when a console session is reconnected over RDP).
    WSL2 guest       Linux cannot see the Windows session; Windows is asked
                     through interop: ``qwinsta`` marks the current session
                     with ``>`` (live, and its session names are not
                     localised). Without it, the inherited ``%SESSIONNAME%``
                     via ``cmd.exe`` -- said to be possibly stale.
    macOS / Linux    established TCP connections (``lsof``): an outbound one
                     to a remote-desktop port is a client session (the app is
                     named from the socket's owner); an inbound one to a
                     screen-sharing port is this desktop being driven. A
                     client app merely RUNNING is not evidence -- Windows App
                     keeps service connections open with no session.

Ports per protocol are data (``JARVIS_REMOTE_DESKTOP_PORTS``); every probe is
bounded (``JARVIS_OPERATOR_SESSION_PROBE_TIMEOUT_S``). Read by
``host_topology`` (one reading for the whole host) and by
``host_platform.remote_session``.

Python 3.9+. NEVER raises.
"""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

LOCAL = "local"
REMOTE_HOST = "remote_host"
REMOTE_CLIENT = "remote_client"
UNKNOWN = "unknown"

#: Remote-desktop protocols and the ports they serve on. DATA: another
#: protocol (or a non-standard port) is an entry, or the env override.
_DEFAULT_PORTS: Dict[str, Tuple[int, ...]] = {"rdp": (3389,), "vnc": (5900,)}


def protocol_ports() -> Dict[str, Tuple[int, ...]]:
    """``{protocol: ports}``. ``JARVIS_REMOTE_DESKTOP_PORTS`` replaces it
    (``rdp=3389,13389;vnc=5900``); an unparsable value keeps the default."""
    raw = (os.environ.get("JARVIS_REMOTE_DESKTOP_PORTS") or "").strip()
    if not raw:
        return dict(_DEFAULT_PORTS)
    out: Dict[str, Tuple[int, ...]] = {}
    try:
        for part in raw.split(";"):
            if not part.strip():
                continue
            name, _, ports = part.partition("=")
            values = tuple(int(p) for p in ports.split(",") if p.strip())
            if not name.strip() or not values or any(not 0 < p < 65536 for p in values):
                raise ValueError(part)
            out[name.strip().lower()] = values
    except ValueError:
        return dict(_DEFAULT_PORTS)
    return out or dict(_DEFAULT_PORTS)


def probe_timeout_s() -> float:
    raw = (os.environ.get("JARVIS_OPERATOR_SESSION_PROBE_TIMEOUT_S") or "").strip()
    try:
        value = float(raw) if raw else 3.0
    except ValueError:
        return 3.0
    return value if value > 0 else 3.0


@dataclass(frozen=True)
class OperatorSession:
    """Where the operator is, with what showed it."""

    kind: str = UNKNOWN                 # local | remote_host | remote_client | unknown
    protocol: str = ""                  # rdp | vnc | ...
    peer: str = ""                      # the other end: host[:port], or the RDP client's name
    client_app: str = ""                # remote_client: the app showing the remote desktop
    via: str = ""                       # which probe answered
    stale_possible: bool = False        # the answer came from an inherited label
    detail: str = ""
    peers: Tuple[str, ...] = field(default_factory=tuple)

    @property
    def remote(self) -> bool:
        return self.kind in (REMOTE_HOST, REMOTE_CLIENT)

    def describe(self) -> str:
        if self.kind == REMOTE_HOST:
            who = f" from {self.peer}" if self.peer else ""
            return f"this desktop is being driven over {self.protocol.upper() or 'a remote session'}{who}"
        if self.kind == REMOTE_CLIENT:
            app = self.client_app or "a remote-desktop client"
            return f"{app} is showing {self.peer or 'a remote desktop'} over {self.protocol.upper()}"
        if self.kind == LOCAL:
            return "the operator is at this machine"
        return f"operator session unknown ({self.detail or 'not probed'})"

    def to_dict(self) -> Dict[str, object]:
        return {"kind": self.kind, "remote": self.remote, "protocol": self.protocol, "peer": self.peer,
                "peers": list(self.peers), "client_app": self.client_app, "via": self.via,
                "stale_possible": self.stale_possible, "detail": self.detail, "describe": self.describe()}


# -- pure parsers (the tests drive these directly) ---------------------------------

def session_name_is_remote(name: str) -> Optional[bool]:
    """A Windows session name: ``Console`` is the local console; any other
    name (``RDP-Tcp#3``, ``ICA-tcp#0``, ...) is a remote session; empty is
    unknown."""
    name = (name or "").strip()
    if not name:
        return None
    return name.lower() != "console"


def protocol_of_session_name(name: str) -> str:
    lowered = (name or "").lower()
    if lowered.startswith("rdp-"):
        return "rdp"
    if lowered.startswith("ica-"):
        return "ica"
    return "remote" if session_name_is_remote(name) else ""


def parse_qwinsta(text: str) -> Optional[str]:
    """The CURRENT session's name from ``qwinsta`` output (the row marked
    ``>``), or None. Column headers are localised; the marker and the
    session names are not."""
    for line in (text or "").splitlines():
        stripped = line.strip()
        if stripped.startswith(">"):
            fields_ = stripped[1:].split()
            return fields_[0] if fields_ else None
    return None


_LSOF_ADDR = re.compile(r"^(?P<local>.+):(?P<lport>\d+)->(?P<remote>.+):(?P<rport>\d+)$")


def parse_lsof_established(text: str) -> List[Tuple[str, int, str, int, str]]:
    """``lsof -F cn`` output -> ``[(local, lport, remote, rport, command)]``."""
    out: List[Tuple[str, int, str, int, str]] = []
    command = ""
    for line in (text or "").splitlines():
        if not line:
            continue
        tag, value = line[0], line[1:]
        if tag == "p":
            command = ""
        elif tag == "c":
            command = value
        elif tag == "n":
            m = _LSOF_ADDR.match(value)
            if m:
                out.append((m["local"].strip("[]"), int(m["lport"]), m["remote"].strip("[]"), int(m["rport"]),
                            command))
    return out


def classify_connections(conns: Sequence[Tuple[str, int, str, int, str]],
                         ports: Optional[Dict[str, Tuple[int, ...]]] = None) -> OperatorSession:
    """Established connections -> the operator session. An inbound
    connection to a remote-desktop port is this desktop being driven; an
    outbound one is this machine showing a remote desktop. Inbound wins: a
    machine being driven is the more consequential fact."""
    ports = ports or protocol_ports()
    by_port = {p: proto for proto, values in ports.items() for p in values}
    inbound: List[Tuple[str, str]] = []
    outbound: List[Tuple[str, str, str]] = []
    for local, lport, remote, rport, command in conns:
        if lport in by_port:
            inbound.append((by_port[lport], remote))
        elif rport in by_port:
            outbound.append((by_port[rport], f"{remote}:{rport}", command))
    if inbound:
        proto = inbound[0][0]
        peers = tuple(sorted({r for p, r in inbound if p == proto}))
        return OperatorSession(REMOTE_HOST, proto, peers[0], via="established inbound connection",
                               peers=peers)
    if outbound:
        proto, peer, app = outbound[0]
        peers = tuple(sorted({p for pr, p, _ in outbound if pr == proto}))
        return OperatorSession(REMOTE_CLIENT, proto, peer, client_app=app, via="established outbound connection",
                               peers=peers)
    return OperatorSession(LOCAL, via="no remote-desktop connection established")


# -- probes (bounded; NEVER raise) -------------------------------------------------

_TOOLS: Dict[Tuple[str, str], Optional[str]] = {}


async def _tool(name: str) -> Optional[str]:
    """Where *name* is on PATH, found OFF the loop and once per process:
    ``shutil.which`` asks the disk once per PATH folder -- 3.87 s on the
    loop when the disk was busy (live 2026-11-30 19:14:19). Kept per PATH
    (a changed PATH is asked again); a tool not found is asked for again
    next time (it may be installed meanwhile)."""
    key = (name, os.environ.get("PATH", ""))
    if _TOOLS.get(key):
        return _TOOLS[key]
    found = await asyncio.to_thread(shutil.which, name)
    _TOOLS[key] = found
    return found


async def _run(argv: Sequence[str]) -> Tuple[int, str]:
    """Run one probe command through the ONE bounded runner
    (``bounded_subprocess.run_bounded``: own process group, whole group
    killed on timeout, bounded reap, a circuit breaker per binary), off the
    event loop. Raises ``asyncio.TimeoutError`` when it gives no answer."""
    from backend.core.bounded_subprocess import run_bounded

    done = await asyncio.to_thread(run_bounded, list(argv), timeout=probe_timeout_s())
    if done is None:
        raise asyncio.TimeoutError(f"{argv[0]} gave no answer within {probe_timeout_s():.1f}s")
    out = done.stdout or b""
    return done.returncode or 0, out.decode("utf-8", errors="replace")


def probe_windows_native() -> OperatorSession:
    """This process's Windows session, from Windows itself (sync, cheap)."""
    if sys.platform != "win32":
        return OperatorSession(UNKNOWN, detail="not Windows")
    try:
        import ctypes
        import winreg
        from ctypes import wintypes

        name = os.environ.get("SESSIONNAME", "")
        client = os.environ.get("CLIENTNAME", "")
        if ctypes.windll.user32.GetSystemMetrics(0x1000):          # SM_REMOTESESSION
            return OperatorSession(REMOTE_HOST, protocol_of_session_name(name) or "rdp", client,
                                   via="GetSystemMetrics(SM_REMOTESESSION)")
        own = wintypes.DWORD(0)
        if ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(own)):
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                    r"SYSTEM\CurrentControlSet\Control\Terminal Server") as key:
                    glass, _ = winreg.QueryValueEx(key, "GlassSessionId")
                if int(glass) != int(own.value):
                    return OperatorSession(REMOTE_HOST, protocol_of_session_name(name) or "rdp", client,
                                           via="console session differs from this session")
            except OSError:
                pass                                                # no Terminal Server key: no RDP host
        return OperatorSession(LOCAL, via="SM_REMOTESESSION=0, this is the console session")
    except Exception as exc:  # noqa: BLE001
        return OperatorSession(UNKNOWN, detail=f"windows probe failed: {type(exc).__name__}")


async def probe_wsl_guest() -> OperatorSession:
    """The Windows session this WSL guest runs in, asked of Windows."""
    qwinsta = shutil.which("qwinsta.exe")
    if qwinsta:
        try:
            rc, out = await _run([qwinsta])
            name = parse_qwinsta(out)
            remote = session_name_is_remote(name or "")
            if remote is not None:
                return OperatorSession(REMOTE_HOST if remote else LOCAL,
                                       protocol_of_session_name(name or "") if remote else "",
                                       via=f"qwinsta (session {name})")
        except (OSError, asyncio.TimeoutError):
            pass
    cmd = shutil.which("cmd.exe")
    if cmd:
        try:
            rc, out = await _run([cmd, "/d", "/c", "echo %SESSIONNAME%^|%CLIENTNAME%"])
            name, _, client = out.strip().partition("|")
            name = "" if name.startswith("%") else name.strip()
            client = "" if client.startswith("%") else client.strip()
            remote = session_name_is_remote(name)
            if remote is not None:
                return OperatorSession(REMOTE_HOST if remote else LOCAL,
                                       protocol_of_session_name(name) if remote else "", client if remote else "",
                                       via="%SESSIONNAME% through interop", stale_possible=True,
                                       detail="inherited when WSL started; a reconnect since is not seen")
        except (OSError, asyncio.TimeoutError):
            pass
    return OperatorSession(UNKNOWN, detail="Windows interop unavailable (no qwinsta.exe / cmd.exe on PATH)")


async def probe_connections() -> OperatorSession:
    """macOS / Linux: established remote-desktop connections, either way."""
    lsof = await _tool("lsof")
    if not lsof:
        return OperatorSession(UNKNOWN, detail="lsof unavailable")
    try:
        _, out = await _run([lsof, "-nP", "-iTCP", "-sTCP:ESTABLISHED", "-F", "cn"])
    except asyncio.TimeoutError:
        return OperatorSession(UNKNOWN, detail=f"lsof did not answer in {probe_timeout_s():.0f}s")
    except OSError as exc:
        return OperatorSession(UNKNOWN, detail=f"lsof failed: {exc}")
    return classify_connections(parse_lsof_established(out))


async def probe(*, platform: Optional[str] = None, wsl_kernel: Optional[bool] = None) -> OperatorSession:
    """The operator session on this host. NEVER raises."""
    platform = platform or sys.platform
    try:
        if platform.startswith("win"):
            return await asyncio.get_running_loop().run_in_executor(None, probe_windows_native)
        if wsl_kernel is None:
            from backend.core.ouroboros.governance.compute_topology import wsl_kernel_marker

            wsl_kernel = await asyncio.to_thread(wsl_kernel_marker)       # reads /proc: off the loop
        if wsl_kernel:
            guest = await probe_wsl_guest()
            if guest.kind != UNKNOWN:
                return guest
        return await probe_connections()
    except Exception as exc:  # noqa: BLE001
        return OperatorSession(UNKNOWN, detail=f"probe failed: {type(exc).__name__}: {exc}")


__all__ = ["LOCAL", "OperatorSession", "REMOTE_CLIENT", "REMOTE_HOST", "UNKNOWN", "classify_connections",
           "parse_lsof_established", "parse_qwinsta", "probe", "probe_connections", "probe_windows_native",
           "probe_wsl_guest", "protocol_of_session_name", "protocol_ports", "session_name_is_remote"]
