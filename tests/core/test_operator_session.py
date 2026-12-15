"""Where the operator is: here, driving this desktop remotely, or looking at
another machine's desktop from here (the Mac's Windows App into the PC).

``sys.platform`` cannot tell these apart, and they change what this host's
microphone, speakers, screen and keystrokes mean.
"""
from __future__ import annotations

import ast
import asyncio
import os
import shutil
import stat
import sys
import textwrap
from pathlib import Path

import pytest

from backend.core import operator_session as o
from backend.core.host_topology import AudioEvidence, HostTopologyResolver, classify

REPO = Path(__file__).resolve().parents[2]


# -- what Windows says --------------------------------------------------------------

QWINSTA_EN = """\
 SESSIONNAME       USERNAME                 ID  STATE   TYPE        DEVICE
 services                                    0  Disc
 console                                     1  Conn
>rdp-tcp#2         The operator                     2  Active
 rdp-tcp                                 65536  Listen
"""
QWINSTA_DE_CONSOLE = """\
 SITZUNGSNAME      BENUTZERNAME             ID  STATUS  TYP         GERÄT
 services                                    0  Getr.
>console           The operator                     1  Aktiv
 rdp-tcp                                 65536  Abh.
"""


@pytest.mark.parametrize("text, name", [(QWINSTA_EN, "rdp-tcp#2"), (QWINSTA_DE_CONSOLE, "console"), ("", None),
                                        (" console  1 Conn\n", None)])
def test_the_current_session_is_the_marked_row_whatever_the_language(text, name):
    assert o.parse_qwinsta(text) == name


@pytest.mark.parametrize("name, remote, proto", [("Console", False, ""), ("console", False, ""),
                                                 ("RDP-Tcp#3", True, "rdp"), ("ICA-tcp#0", True, "ica"),
                                                 ("", None, "")])
def test_session_names(name, remote, proto):
    assert o.session_name_is_remote(name) is remote
    assert o.protocol_of_session_name(name) == proto


# -- what the connections say --------------------------------------------------------

LSOF = """\
p812
cWindows App
n192.168.2.138:53122->192.168.2.50:3389
n192.168.2.138:53130->20.42.65.92:443
p901
cSafari
n192.168.2.138:53201->17.253.144.10:443
"""


def test_an_outbound_remote_desktop_connection_is_a_client_session_named_by_its_app():
    s = o.classify_connections(o.parse_lsof_established(LSOF))
    assert (s.kind, s.protocol, s.peer, s.client_app) == (o.REMOTE_CLIENT, "rdp", "192.168.2.50:3389", "Windows App")
    assert s.remote and "Windows App is showing 192.168.2.50:3389 over RDP" == s.describe()


def test_a_client_app_holding_only_service_connections_is_not_a_session():
    only_service = "p812\ncWindows App\nn192.168.2.138:53130->20.42.65.92:443\n"
    assert o.classify_connections(o.parse_lsof_established(only_service)).kind == o.LOCAL


def test_an_inbound_connection_is_this_desktop_being_driven_and_outranks_a_client_one():
    text = LSOF + "p77\ncscreensharingd\nn192.168.2.138:5900->192.168.2.7:61001\n"
    s = o.classify_connections(o.parse_lsof_established(text))
    assert (s.kind, s.protocol, s.peer) == (o.REMOTE_HOST, "vnc", "192.168.2.7")


def test_ipv6_addresses_parse():
    text = "p1\ncWindows App\nn[fe80::1]:50000->[fe80::2]:3389\n"
    assert o.parse_lsof_established(text) == [("fe80::1", 50000, "fe80::2", 3389, "Windows App")]


def test_ports_are_data_with_a_safe_override(monkeypatch):
    monkeypatch.setenv("JARVIS_REMOTE_DESKTOP_PORTS", "rdp=3389,13389;vnc=5900")
    assert o.protocol_ports() == {"rdp": (3389, 13389), "vnc": (5900,)}
    s = o.classify_connections([("a", 1, "b", 13389, "Windows App")])
    assert s.kind == o.REMOTE_CLIENT and s.peer == "b:13389"
    for bad in ("rdp=", "rdp=99999", "garbage", "=3389"):
        monkeypatch.setenv("JARVIS_REMOTE_DESKTOP_PORTS", bad)
        assert o.protocol_ports() == {"rdp": (3389,), "vnc": (5900,)}


# -- the probes, through real subprocesses ------------------------------------------------

def _exe(dirpath: Path, name: str, body: str) -> None:
    p = dirpath / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IEXEC)


@pytest.fixture
def fake_path(tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}/usr/bin{os.pathsep}/bin")
    return tmp_path


async def test_a_wsl_guest_asks_windows_live(fake_path):
    _exe(fake_path, "qwinsta.exe", f"cat <<'EOF'\n{QWINSTA_EN}EOF\n")
    s = await o.probe_wsl_guest()
    assert (s.kind, s.protocol, s.stale_possible) == (o.REMOTE_HOST, "rdp", False)


async def test_without_qwinsta_the_inherited_label_is_used_and_said_to_be_possibly_stale(fake_path):
    _exe(fake_path, "cmd.exe", "echo 'RDP-Tcp#5|DEREKS-MAC'\n")
    s = await o.probe_wsl_guest()
    assert (s.kind, s.peer, s.stale_possible) == (o.REMOTE_HOST, "DEREKS-MAC", True)
    _exe(fake_path, "cmd.exe", "echo '%SESSIONNAME%|%CLIENTNAME%'\n")       # unset on the Windows side
    assert (await o.probe_wsl_guest()).kind == o.UNKNOWN


async def test_no_interop_is_unknown_never_local(fake_path):
    s = await o.probe_wsl_guest()
    assert s.kind == o.UNKNOWN and "interop" in s.detail


async def test_a_probe_that_hangs_is_bounded(fake_path, monkeypatch):
    monkeypatch.setenv("JARVIS_OPERATOR_SESSION_PROBE_TIMEOUT_S", "0.3")
    _exe(fake_path, "lsof", "sleep 30\n")
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    s = await o.probe_connections()
    assert s.kind == o.UNKNOWN and loop.time() - t0 < 3


async def test_a_mac_probe_reads_lsof(fake_path):
    _exe(fake_path, "lsof", f"cat <<'EOF'\n{LSOF}EOF\n")
    s = await o.probe(platform="darwin", wsl_kernel=False)
    assert s.kind == o.REMOTE_CLIENT and s.client_app == "Windows App"


@pytest.mark.skipif(not shutil.which("lsof") or sys.platform == "win32", reason="needs lsof")
async def test_real_lsof_output_parses(monkeypatch):
    srv = await asyncio.start_server(lambda r, w: None, "127.0.0.1", 0)
    port = srv.sockets[0].getsockname()[1]
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    try:
        monkeypatch.setenv("JARVIS_REMOTE_DESKTOP_PORTS", f"rdp={port}")
        s = await o.probe_connections()
        # both ends are this process: the inbound end is seen and wins
        assert (s.kind, s.protocol, s.peer) == (o.REMOTE_HOST, "rdp", "127.0.0.1")
    finally:
        writer.close()
        srv.close()


def test_native_windows_probe_is_not_attempted_elsewhere():
    if sys.platform != "win32":
        assert o.probe_windows_native().kind == o.UNKNOWN


# -- one reading for the host -----------------------------------------------------------

def test_the_topology_carries_the_operator_and_says_the_os():
    client = o.OperatorSession(o.REMOTE_CLIENT, "rdp", "192.168.2.50:3389", client_app="Windows App")
    r = classify(platform="darwin", wsl_kernel=False, audio=AudioEvidence(probed=False), links=[],
                 jprime=("down", ""), operator=client)
    assert r.operator is client and r.os_name == "macOS"
    assert r.describe() == "macOS, mac_standalone; Windows App is showing 192.168.2.50:3389 over RDP"
    assert r.to_dict()["operator"]["remote"] is True
    wsl = classify(platform="linux", wsl_kernel=True, audio=AudioEvidence(probed=False), links=[],
                   jprime=("down", ""))
    assert wsl.os_name == "Linux (WSL2 on Windows)" and wsl.operator.kind == o.UNKNOWN


async def test_a_session_that_connects_later_moves_the_reading_and_is_announced():
    state = {"s": o.OperatorSession(o.LOCAL)}
    seen = []

    async def audio():
        return AudioEvidence(probed=False)

    async def jprime():
        return ("down", "")

    async def operator(**kw):
        seen.append(kw)
        return state["s"]

    res = HostTopologyResolver(audio=audio, jprime=jprime, links=lambda: [], link_signature=lambda: "",
                               operator=operator, platform="linux", wsl=lambda: True)
    changes = []
    res.subscribe(lambda new, old: changes.append((old and old.operator.kind, new.operator.kind)))
    await res.resolve()
    state["s"] = o.OperatorSession(o.REMOTE_HOST, "rdp", "DEREKS-MAC")
    await res.resolve(force=True)
    assert changes == [(None, o.LOCAL), (o.LOCAL, o.REMOTE_HOST)]
    assert seen[0] == {"platform": "linux", "wsl_kernel": True}


def test_remote_session_reads_the_one_authority(monkeypatch):
    from backend.core import host_platform, host_topology

    if sys.platform == "win32":
        pytest.skip("asks Windows directly there")
    resolver = host_topology.HostTopologyResolver()
    monkeypatch.setattr(host_topology, "_RESOLVER", resolver)
    assert host_platform.remote_session() is False                     # nothing resolved yet
    resolver._reading = classify(platform="linux", wsl_kernel=True, audio=AudioEvidence(probed=False), links=[],
                                 jprime=("down", ""), operator=o.OperatorSession(o.REMOTE_HOST, "rdp"))
    assert host_platform.remote_session() is True


def test_the_kernel_resolves_and_watches_the_host_and_reports_it():
    tree = ast.parse((REPO / "unified_supervisor.py").read_text())
    kernel = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == "JarvisSystemKernel")
    methods = {m.name: ast.unparse(m) for m in kernel.body if isinstance(m, (ast.FunctionDef, ast.AsyncFunctionDef))}
    assert "resolver.watch(" in methods["_watch_host"] and "describe()" in methods["_watch_host"]
    assert "status['host']" in methods["_ipc_status"]
    src = (REPO / "unified_supervisor.py").read_text()
    assert 'create_safe_task(self._watch_host(), name="host-topology-watch")' in src
