"""One room, one ear and one mouth.

2026-11-11, 12:49, on the Mac JARVIS runs on with its web page open: "hello
jarvis" was heard by the Mac audio daemon's voice loop AND by the page's
recogniser. Each answered ("Hello! How can I help you today?" through the
daemon, "Good afternoon. How can I help?" through the page). The page, which
filters only the echo of lines IT spoke, heard the daemon's reply and sent it
as the next command -- "Hello how can I help you today hello how can I help
you today" -- and JARVIS answered itself.

``backend.core.voice_surface`` decides who owns a room; these tests drive it
through the code that asks: the daemon registering its loop, the WebSocket
manager choosing a sink, telling a client and refusing a second ear, the REST
entry, and the loop publishing the turns a display shows.
"""
from __future__ import annotations

import asyncio
import ipaddress
from typing import Any, Dict, List, Tuple

import pytest

from backend.core import command_identity as ci
from backend.core import voice_surface as vs

LAN = "192.168.1.20"            # this machine's address on its network
ELSEWHERE = "192.168.1.77"      # another device
_REAL_HOST_ADDRESSES = vs.host_addresses


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    vs.reset()
    monkeypatch.delenv(vs.COLOCATION_ENV, raising=False)
    monkeypatch.setattr(vs, "host_addresses", lambda: frozenset({ipaddress.ip_address(LAN)}))
    yield
    vs.reset()


class Daemon:
    """Stands in for the Mac audio daemon's voice loop as a host surface."""

    def __init__(self) -> None:
        self.up = True
        self.said: List[Tuple[str, str, str]] = []

    def surface(self) -> vs.HostSurface:
        return vs.HostSurface(name="jarvis-audiod", live=lambda: self.up, sink_for=self.sink_for)

    def sink_for(self, command_id: str):
        async def sink(text: str, source: str = "") -> bool:
            self.said.append((command_id, text, source))
            return True
        return sink


@pytest.fixture
def daemon():
    d = Daemon()
    vs.register_host_surface(d.surface())
    return d


# -- who is in the host's room -------------------------------------------------------

@pytest.mark.parametrize("address", ["127.0.0.1", "::1", "::ffff:127.0.0.1", "localhost", "127.0.0.9",
                                     LAN, f"::ffff:{LAN}", "[::1]", "fe80::1%lo0"])
def test_a_client_on_this_machine_shares_the_room(monkeypatch, address):
    monkeypatch.setattr(vs, "host_addresses", lambda: frozenset(
        {ipaddress.ip_address(LAN), ipaddress.ip_address("fe80::1")}))
    assert vs.colocated(address) is True


@pytest.mark.parametrize("address", [ELSEWHERE, "10.0.0.5", "2001:db8::7", "", None, "not-an-address", "example.com"])
def test_a_client_elsewhere_or_of_unknown_origin_is_its_own_room(address):
    assert vs.colocated(address) is False


def test_the_operator_can_declare_where_clients_are(monkeypatch, caplog):
    monkeypatch.setenv(vs.COLOCATION_ENV, "none")            # reached through a tunnel
    assert vs.colocated("127.0.0.1") is False
    monkeypatch.setenv(vs.COLOCATION_ENV, " ALL ")           # a proxy hides the browser's address
    assert vs.colocated(ELSEWHERE) is True
    monkeypatch.setenv(vs.COLOCATION_ENV, "sometimes")
    with caplog.at_level("WARNING"):
        assert vs.colocated("127.0.0.1") is True and vs.colocated(ELSEWHERE) is False
    assert vs.COLOCATION_ENV in caplog.text


def test_addresses_are_read_when_asked(monkeypatch):
    """An interface that comes up later (Wi-Fi, a VPN) is this machine too."""
    assert vs.colocated("10.8.0.2") is False
    monkeypatch.setattr(vs, "host_addresses", lambda: frozenset({ipaddress.ip_address("10.8.0.2")}))
    assert vs.colocated("10.8.0.2") is True


def test_the_real_interface_read_never_raises_and_knows_this_machine(monkeypatch):
    monkeypatch.setattr(vs, "host_addresses", _REAL_HOST_ADDRESSES)
    found = vs.host_addresses()
    assert all(hasattr(ip, "is_loopback") for ip in found)
    assert vs.colocated("127.0.0.1") is True
    for ip in found:                                          # every address it answers on is this machine
        assert vs.colocated(str(ip)) is True


# -- who owns the room ----------------------------------------------------------------

def test_with_no_host_surface_every_client_keeps_its_ear_and_mouth():
    assert vs.host_surface() is None
    assert vs.owner_for("127.0.0.1") == vs.CLIENT
    said = vs.statement("127.0.0.1")
    assert said["type"] == vs.MESSAGE_TYPE and said["owner"] == vs.CLIENT and said["surface"] is None
    assert "no voice surface" in said["reason"]


def test_the_host_surface_owns_its_own_room_and_no_other(daemon):
    assert vs.owner_for("127.0.0.1") == vs.HOST and vs.owner_for(LAN) == vs.HOST
    assert vs.owner_for(ELSEWHERE) == vs.CLIENT
    here, away = vs.statement("::1"), vs.statement(ELSEWHERE)
    assert here == {"type": "voice_surface", "owner": "host", "surface": "jarvis-audiod", "colocated": True,
                    "reason": "jarvis-audiod is listening and speaking on this machine"}
    assert away["owner"] == vs.CLIENT and away["colocated"] is False and "another device" in away["reason"]


def test_a_surface_that_died_owns_nothing_until_it_is_back(daemon):
    daemon.up = False
    assert vs.host_surface() is None and vs.owner_for("127.0.0.1") == vs.CLIENT
    daemon.up = True
    assert vs.owner_for("127.0.0.1") == vs.HOST


def test_a_surface_that_cannot_say_it_is_live_is_not_relied_on():
    def live() -> bool:
        raise RuntimeError("link gone")
    vs.register_host_surface(vs.HostSurface(name="broken", live=live, sink_for=lambda _id: None))
    assert vs.owner_for("127.0.0.1") == vs.CLIENT
    vs.register_host_surface(None)
    assert vs.host_surface() is None


# -- the mouth -------------------------------------------------------------------------

def test_lines_for_a_command_from_the_hosts_room_are_said_by_the_host_surface(daemon):
    async def page(_text: str, _source: str) -> bool:
        raise AssertionError("the page must not play it: the daemon would hear it as someone speaking")

    async def run() -> bool:
        return await vs.sink_for("127.0.0.1", "cmd_7", page)("Done.", "command_reply")

    assert asyncio.run(run()) is True
    assert daemon.said == [("cmd_7", "Done.", "command_reply")]


def test_a_client_elsewhere_keeps_the_sink_its_transport_chose(daemon):
    async def page(_text: str, _source: str) -> bool:
        return True

    assert vs.sink_for(ELSEWHERE, "cmd_8", page) is page
    assert vs.sink_for(ELSEWHERE, "cmd_8", None) is None          # the host's speakers, as before
    daemon.up = False
    assert vs.sink_for("127.0.0.1", "cmd_8", page) is page


def test_a_surface_that_gives_no_sink_falls_back_to_the_clients():
    def no_sink(_command_id: str):
        raise RuntimeError("daemon restarting")
    vs.register_host_surface(vs.HostSurface(name="jarvis-audiod", live=lambda: True, sink_for=no_sink))

    async def page(_text: str, _source: str) -> bool:
        return True

    assert vs.sink_for("127.0.0.1", "cmd_9", page) is page


# -- the second ear -------------------------------------------------------------------------

def test_a_spoken_command_from_the_hosts_room_is_the_same_words_twice(daemon):
    refused = vs.refusal(True, "127.0.0.1")
    assert refused["owner"] == vs.HOST and refused["refused"] == "spoken_command"
    assert refused["type"] == vs.MESSAGE_TYPE              # the client learns who owns the room from it
    assert vs.refusal(False, "127.0.0.1") is None           # typed: it stands
    assert vs.refusal(True, ELSEWHERE) is None              # its own room: it stands
    daemon.up = False
    assert vs.refusal(True, "127.0.0.1") is None            # nobody else heard it


# -- the turns a display shows -------------------------------------------------------------

def test_turns_reach_listeners_and_a_failing_display_never_reaches_the_loop():
    seen: List[Dict[str, Any]] = []

    def broken(_turn: Dict[str, Any]) -> None:
        raise RuntimeError("socket closed")

    vs.subscribe_turns(broken)
    undo = vs.subscribe_turns(seen.append)
    vs.publish_turn(vs.USER, "what time is it", command_id="audiod-1", surface="jarvis-audiod")
    vs.publish_turn(vs.ASSISTANT, "   ")                     # nothing said: nothing shown
    vs.publish_turn(vs.ASSISTANT, "Nine o'clock.", command_id="audiod-1", surface="jarvis-audiod", outcome="answered")
    undo()
    undo()                                                   # twice is harmless
    vs.publish_turn(vs.USER, "thanks")
    assert seen == [
        {"type": "voice_turn", "role": "user", "text": "what time is it", "command_id": "audiod-1",
         "surface": "jarvis-audiod", "outcome": ""},
        {"type": "voice_turn", "role": "assistant", "text": "Nine o'clock.", "command_id": "audiod-1",
         "surface": "jarvis-audiod", "outcome": "answered"},
    ]


# -- the Mac audio daemon registers its loop -------------------------------------------------

def test_the_daemons_loop_is_the_host_surface_while_it_owns_the_microphone_and_its_link_is_up():
    from backend.audio import mac_audio_daemon as mad
    from backend.audio import mac_voice_loop as mvl

    class Link:
        connected = True

    class Sup:
        owns_microphone = True
        link = Link()

    spoken: List[Tuple[str, str]] = []

    async def speak(key: str, text: str) -> bool:
        spoken.append((key, text))
        return True

    loop = mvl.VoiceLoop(speak=speak, processor=object())
    sup = Sup()
    mad._register_host_surface(sup, loop)
    assert vs.host_surface().name == mvl.CLIENT and vs.owner_for("127.0.0.1") == vs.HOST

    asyncio.run(vs.sink_for("127.0.0.1", "cmd_typed", None)("On it.", "command_reply"))
    assert spoken == [("cmd_typed#1", "On it.")]            # the daemon's voice, keyed to the command

    sup.link.connected = False                               # the daemon died
    assert vs.owner_for("127.0.0.1") == vs.CLIENT
    sup.link.connected, sup.owns_microphone = True, False    # the daemon is off by decision
    assert vs.owner_for("127.0.0.1") == vs.CLIENT
    sup.owns_microphone = True
    mad._withdraw_host_surface()
    assert vs.host_surface() is None


def test_the_loop_publishes_what_it_heard_and_what_it_answered(monkeypatch):
    from backend.audio import mac_voice_loop as mvl
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")

    class Proc:
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            return {"response": "Hello! How can I help you today?"}

    seen: List[Dict[str, Any]] = []
    vs.subscribe_turns(seen.append)

    async def speak(_key: str, _text: str) -> bool:
        return True

    async def go() -> None:
        loop = mvl.VoiceLoop(speak=speak, processor=Proc())
        await loop.handle("turn_end", {"utterance_id": "u1", "text": "hello jarvis"})
        for _ in range(20):
            await asyncio.sleep(0.01)

    asyncio.run(go())
    assert [(t["role"], t["text"], t["surface"]) for t in seen] == [
        ("user", "hello jarvis", "jarvis-audiod"),
        ("assistant", "Hello! How can I help you today?", "jarvis-audiod"),
    ]
    assert seen[0]["command_id"] == seen[1]["command_id"] and seen[0]["command_id"].startswith("audiod-")
    assert seen[1]["outcome"] == "answered"


# -- the WebSocket manager asks ----------------------------------------------------------------

def _manager(monkeypatch, clients: Dict[str, str]):
    """A manager with *clients* (id -> address) connected, its sends recorded."""
    from backend.api import unified_websocket as uw
    manager = uw.UnifiedWebSocketManager.__new__(uw.UnifiedWebSocketManager)
    manager.connections = {cid: object() for cid in clients}
    manager._host_turn_tasks = set()
    sent: List[Tuple[str, Dict[str, Any]]] = []

    async def send(client_id, message, mark_failed_on_error=True):
        sent.append((client_id, message))
        return True

    manager._safe_send_json = send
    for cid, address in clients.items():
        monkeypatch.setitem(uw.connection_capabilities, cid, {ci.VOICE_PLAYBACK_CAPABILITY})
        monkeypatch.setitem(uw.connection_surface, cid, {"address": address, "told": None})
    return manager, sent


def test_the_page_on_this_mac_is_spoken_for_by_the_daemon_and_a_remote_page_plays_its_own(monkeypatch, daemon):
    manager, sent = _manager(monkeypatch, {"here": "127.0.0.1", "away": ELSEWHERE})

    async def run() -> None:
        with ci.command_scope("cmd_1"):
            await manager.voice_sink("here")("Done.", "command_reply")
            await manager.voice_sink("away")("Done.", "command_reply")

    asyncio.run(run())
    assert daemon.said == [("cmd_1", "Done.", "command_reply")]
    assert sent == [("away", {"type": "voice_line", "text": "Done.", "source": "command_reply",
                              "requestId": "cmd_1"})]


def test_a_command_without_an_id_still_has_one_on_the_host_surface(monkeypatch, daemon):
    manager, _ = _manager(monkeypatch, {"here": "127.0.0.1"})
    asyncio.run(manager.voice_sink("here")("Done.", "command_reply"))
    [(command_id, text, _)] = daemon.said
    assert command_id.startswith("ws-here-") and text == "Done."


def test_a_client_is_told_who_owns_its_room_once_and_again_when_that_changes(monkeypatch, daemon):
    manager, sent = _manager(monkeypatch, {"here": "127.0.0.1", "away": ELSEWHERE})

    async def tell() -> None:
        await manager.tell_voice_surface("here")
        await manager.tell_voice_surface("away")
        await manager.tell_voice_surface("gone")             # not connected: nothing

    asyncio.run(tell())
    asyncio.run(tell())                                      # nothing changed: nothing sent
    assert [(cid, m["owner"]) for cid, m in sent] == [("here", "host"), ("away", "client")]
    daemon.up = False                                        # the daemon died under the page
    asyncio.run(tell())
    assert [(cid, m["owner"]) for cid, m in sent[2:]] == [("here", "client")]
    assert "no voice surface" in sent[-1][1]["reason"]


def test_a_statement_that_did_not_reach_the_client_is_sent_again(monkeypatch, daemon):
    manager, sent = _manager(monkeypatch, {"here": "127.0.0.1"})
    reached = {"ok": False}

    async def send(client_id, message, mark_failed_on_error=True):
        sent.append((client_id, message))
        return reached["ok"]

    manager._safe_send_json = send
    asyncio.run(manager.tell_voice_surface("here"))
    reached["ok"] = True
    asyncio.run(manager.tell_voice_surface("here"))
    asyncio.run(manager.tell_voice_surface("here"))
    assert len(sent) == 2


def test_host_turns_are_shown_by_the_clients_in_the_room_only(monkeypatch, daemon):
    manager, sent = _manager(monkeypatch, {"here": "127.0.0.1", "away": ELSEWHERE})

    async def go() -> None:
        undo = vs.subscribe_turns(manager._on_host_turn)
        vs.publish_turn(vs.USER, "hello jarvis", command_id="audiod-1", surface="jarvis-audiod")
        await asyncio.gather(*list(manager._host_turn_tasks))
        undo()

    asyncio.run(go())
    assert [(cid, m["type"], m["text"]) for cid, m in sent] == [("here", "voice_turn", "hello jarvis")]
    assert manager._host_turn_tasks == set()

    manager._on_host_turn({"type": "voice_turn", "role": "user", "text": "x"})    # no loop running: no fault


def test_the_manager_subscribes_to_host_turns_when_it_is_built():
    import inspect
    from backend.api import unified_websocket as uw
    init = inspect.getsource(uw.UnifiedWebSocketManager.__init__)
    assert "voice_surface.subscribe_turns(self._on_host_turn)" in init


# -- both transports refuse the second ear, and tell before anything else ----------------------

def test_the_socket_refuses_before_it_runs_and_tells_on_every_message():
    """The endpoint's loop is one long coroutine around a live socket; what
    it must do is pinned in its source, in order."""
    import inspect
    from backend.api import unified_websocket as uw
    source = inspect.getsource(uw)
    tell = source.index("await manager.tell_voice_surface(client_id)")
    ping = source.index('if data.get("type") == "ping":', tell)
    refuse = source.index("voice_surface.refusal(utterance.spoken, manager.client_address(client_id))")
    run = source.index("response = await manager.handle_message(client_id, data)")
    assert tell < ping < refuse < run                        # told on a keep-alive too; refused before it runs


def test_a_spoken_command_resent_over_rest_is_refused_too():
    from pathlib import Path
    source = (Path(__file__).resolve().parents[2] / "backend" / "main.py").read_text()
    spoken = source.index('_utterance = utterance_of("rest", request)')
    refuse = source.index("voice_surface.refusal(True, http_request.client.host if http_request.client else \"\")")
    stands = source.index("command_utterance.set(_utterance)", spoken)
    assert spoken < refuse < stands
