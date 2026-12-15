"""Host topology: one measured answer, from evidence, re-evaluated as the link moves."""
from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any, List, Tuple

import pytest

from backend.core import host_topology as ht
from backend.core.host_topology import AudioEvidence, HostRole, choose_body, classify
from backend.core.ouroboros.governance.link_presence import Presence

MIC = AudioEvidence(True, 1, 2, "MacBook Pro Microphone", "MacBook Pro Speakers", "test")
NONE = AudioEvidence(True, 0, 0, source="test")


def link(side: str, state: str = "active", alive: bool = True, peer: str = "engine-5090", pid: int = 4242) -> Presence:
    return Presence(pid=pid, node_id="me", session_id="ov-link", side=side, peer_host="5090.tailnet",
                    peer_node=peer, state=state, reason="", since=0.0, process_start=None,
                    path=f"/x/{pid}.json", alive=alive)


def mac(links: List[Presence] = (), jprime: Tuple[str, str] = ("down", "http://127.0.0.1:11434"),
        audio: AudioEvidence = MIC, remote: Any = None) -> ht.TopologyReading:
    return classify(platform="darwin", wsl_kernel=False, audio=audio, links=list(links), jprime=jprime,
                    jprime_remote=remote)


def test_a_mac_alone() -> None:
    r = mac()
    assert r.role is HostRole.MAC_STANDALONE
    assert r.may_run_audio_daemon and r.speech_destination == "local_daemon"
    assert r.lanes == {"doubleword": True, "jprime": False}


def test_a_mac_body_with_a_live_link() -> None:
    r = mac([link("client")])
    assert r.role is HostRole.MAC_BODY_WITH_REMOTE_ENGINE and r.engine.via == "link"
    assert r.may_run_audio_daemon                               # Daniel stays on the Mac


def test_engine_reachable_but_jprime_down_offers_only_doubleword() -> None:
    r = mac([link("client")], jprime=("down", "http://100.64.0.7:8000"), remote=True)
    assert r.role is HostRole.MAC_BODY_WITH_REMOTE_ENGINE
    assert r.lanes == {"doubleword": True, "jprime": False}


def test_a_remote_jprime_that_answers_is_an_engine_even_without_a_link() -> None:
    r = mac(jprime=("serving", "http://100.64.0.7:8000"), remote=True)
    assert r.role is HostRole.MAC_BODY_WITH_REMOTE_ENGINE and r.engine.via == "jprime"
    assert r.lanes["jprime"]


def test_a_local_jprime_is_not_a_remote_engine() -> None:
    r = mac(jprime=("serving", "http://127.0.0.1:11434"))
    assert r.role is HostRole.MAC_STANDALONE and r.lanes["jprime"]


def test_a_stale_link_session_is_no_engine() -> None:
    r = mac([link("client", alive=False)])                      # its process died (SIGKILL)
    assert r.role is HostRole.MAC_STANDALONE and r.engine.stale_links == 1
    parked = mac([link("client", state="parked")])              # the link itself dropped
    assert parked.role is HostRole.MAC_STANDALONE


def test_a_mac_with_no_audio_device_may_not_run_the_daemon() -> None:
    r = mac(audio=NONE)
    assert r.is_mac and not r.may_run_audio_daemon and r.speech_destination == "none"
    unprobed = mac(audio=AudioEvidence(False, error="jarvis-audiod is not built"))
    assert not unprobed.may_run_audio_daemon


def test_wsl_engine_never_runs_the_daemon_and_speaks_through_its_body() -> None:
    r = classify(platform="linux", wsl_kernel=True, audio=AudioEvidence(True, source="not_macos"),
                 links=[link("server", state="resuming", peer="sample-device-03")], jprime=("serving", "http://127.0.0.1:8000"))
    assert r.role is HostRole.WSL_ENGINE and not r.may_run_audio_daemon
    assert r.bodies == ("sample-device-03",) and r.speech_destination == "remote_body"
    assert r.lanes["jprime"]


def test_mac_asleep_while_the_engine_runs_means_answer_in_text() -> None:
    r = classify(platform="linux", wsl_kernel=True, audio=AudioEvidence(True, source="not_macos"),
                 links=[link("server", state="parked", peer="sample-device-03")], jprime=("serving", ""))
    assert r.role is HostRole.WSL_ENGINE and r.bodies == () and r.speech_destination == "none"


def test_two_bodies_speak_where_the_user_spoke() -> None:
    links = [link("server", peer="mbp", pid=1), link("server", peer="studio", pid=2)]
    r = classify(platform="linux", wsl_kernel=True, audio=AudioEvidence(True), links=links, jprime=("down", ""))
    assert r.bodies == ("mbp", "studio")
    assert choose_body(r.bodies, origin="studio") == "studio"
    assert choose_body(r.bodies, recent=("gone", "mbp")) == "mbp"
    assert choose_body(r.bodies) is None                        # ambiguous: never guess a room
    assert choose_body(("only",)) == "only"


def test_an_inherited_wsl_env_var_does_not_make_a_mac_wsl(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    from backend.core.ouroboros.governance import compute_topology as ct
    if not Path("/proc/sys/kernel/osrelease").exists():
        assert ct.wsl_kernel_marker() is False                  # the kernel is the evidence…
        assert ct._is_wsl() is True                             # …the legacy attribution still honours env
    r = mac()
    assert r.role is HostRole.MAC_STANDALONE


def test_linux_that_is_not_wsl_is_a_plain_linux_host() -> None:
    r = classify(platform="linux", wsl_kernel=False, audio=AudioEvidence(True), links=[], jprime=("down", ""))
    assert r.role is HostRole.LINUX_HOST


def test_resolver_re_evaluates_when_the_link_moves() -> None:
    state = {"links": [], "sig": "a"}

    async def audio() -> AudioEvidence:
        return MIC

    async def jprime() -> Tuple[str, str]:
        return "down", ""

    seen: List[Tuple[str, str]] = []
    r = ht.HostTopologyResolver(audio=audio, links=lambda: state["links"], jprime=jprime, wsl=lambda: False,
                                platform="darwin", link_signature=lambda: state["sig"])
    r.subscribe(lambda new, old: seen.append((old.role.value if old else "-", new.role.value)))

    async def go() -> None:
        assert (await r.resolve()).role is HostRole.MAC_STANDALONE
        state["links"], state["sig"] = [link("client")], "b"    # link came up
        assert (await r.resolve()).role is HostRole.MAC_BODY_WITH_REMOTE_ENGINE
        state["links"], state["sig"] = [link("client", state="parked")], "c"   # dropped mid-turn
        assert (await r.resolve()).role is HostRole.MAC_STANDALONE
        assert (await r.resolve()).role is HostRole.MAC_STANDALONE           # cached: no change, no event
    asyncio.run(go())
    assert seen == [("-", "mac_standalone"), ("mac_standalone", "mac_body_with_remote_engine"),
                    ("mac_body_with_remote_engine", "mac_standalone")]


def test_a_failing_probe_is_unknown_never_a_claim() -> None:
    async def audio() -> AudioEvidence:
        raise RuntimeError("boom")

    async def jprime() -> Tuple[str, str]:
        return "down", ""

    r = ht.HostTopologyResolver(audio=audio, links=list, jprime=jprime, wsl=lambda: False, platform="darwin",
                                link_signature=lambda: "")
    reading = asyncio.run(r.resolve())
    assert reading.role is HostRole.UNKNOWN and not reading.may_run_audio_daemon
