"""The serving end of a link, against the real client end (``daemon_link.DaemonLink``)."""
from __future__ import annotations

import asyncio
import os
import shutil
import tempfile
from pathlib import Path

import pytest

from backend.core import daemon_link, daemon_serving, socket_peer
from backend.core.daemon_link import WireError, encode, read_frame

pytestmark = pytest.mark.skipif(not hasattr(asyncio, "start_unix_server"), reason="no local sockets here")

PROTOCOL, KEY, LIMIT = "test-serving/1", bytes(range(32)), 1 << 16


class Limits:
    def reconnect_base_s(self): return 0.01
    def reconnect_cap_s(self): return 0.02
    def handshake_timeout_s(self): return 5.0
    def heartbeat_s(self): return 60.0
    def max_frame_bytes(self): return LIMIT


class Link(daemon_link.DaemonLink):
    protocol = PROTOCOL


@pytest.fixture
def folder():
    made = Path(tempfile.mkdtemp(prefix="ds", dir="/tmp"))       # a socket's path has room for 104 bytes on macOS
    (made / "channel.key").write_text(KEY.hex())
    yield made
    shutil.rmtree(made, ignore_errors=True)


async def _serving(folder, admitted, *, protocol=PROTOCOL, key=KEY, timeout_s=5.0):
    """A server whose every connection's outcome (a Controller or the error) is put in *admitted*."""
    async def client(reader, writer):
        try:
            found = await daemon_serving.admit(reader, writer, protocol=protocol, key=key, limit=LIMIT,
                                               timeout_s=timeout_s)
        except Exception as exc:  # noqa: BLE001 -- what the test looks at
            found = exc
            writer.close()
        await admitted.put(found)
    return await asyncio.start_unix_server(client, path=str(folder / "s.sock"), limit=LIMIT)


async def _outcome(folder, talk, **how):
    """What the server made of a client that does *talk*."""
    admitted = asyncio.Queue()
    server = await _serving(folder, admitted, **how)
    reader, writer = await asyncio.open_unix_connection(str(folder / "s.sock"))
    try:
        said = await talk(reader, writer)
        return await asyncio.wait_for(admitted.get(), 10), said
    finally:
        writer.close()
        server.close()


async def _say(writer, payload, *, seq=0, key=None):
    writer.write(encode(payload, seq=seq, key=key))
    await writer.drain()


def _hello(**changed):
    return {"type": "hello", "proto": PROTOCOL, "client_nonce": "ab" * 32, **changed}


def test_the_client_end_is_admitted_and_both_ways_carry_frames(folder):
    async def go():
        admitted, heard = asyncio.Queue(), asyncio.Queue()
        server = await _serving(folder, admitted)
        link = Link(Limits(), path=folder / "s.sock")
        link.on("answer", heard.put_nowait)
        await link.start()
        there = await asyncio.wait_for(admitted.get(), 10)
        assert await link.wait_connected(10)
        for n in range(3):
            assert await link.send({"type": "ask", "n": n}, b"\x01" * n)
            asked = await there.read()
            assert (asked.type, asked.payload["n"], asked.binary) == ("ask", n, b"\x01" * n)
            await there.send({"type": "answer", "n": n}, b"\x02" * n)
            answered = await asyncio.wait_for(heard.get(), 10)
            assert (answered.payload["n"], answered.binary) == (n, b"\x02" * n)
        await link.close()
        server.close()
    asyncio.run(go())


def test_answers_sent_at_the_same_time_keep_their_order_on_the_wire(folder):
    async def go():
        admitted, heard = asyncio.Queue(), asyncio.Queue()
        server = await _serving(folder, admitted)
        link = Link(Limits(), path=folder / "s.sock")
        link.on("answer", heard.put_nowait)
        await link.start()
        there = await asyncio.wait_for(admitted.get(), 10)
        await asyncio.gather(*(there.send({"type": "answer", "n": n}, bytes(3000)) for n in range(20)))
        got = [(await asyncio.wait_for(heard.get(), 10)).payload["n"] for _ in range(20)]
        assert got == list(range(20)) and link.stats.disconnects == 0
        await link.close()
        server.close()
    asyncio.run(go())


def test_another_protocol_is_refused_before_anything_is_proved(folder):
    async def talk(reader, writer):
        await _say(writer, _hello(proto="jarvis-audiod/1"))
        return await reader.read()
    outcome, said = asyncio.run(_outcome(folder, talk))
    assert isinstance(outcome, daemon_serving.Refused) and "jarvis-audiod/1" in str(outcome) and said == b""


@pytest.mark.parametrize("nonce", ["", "ab" * 31, "ab" * 33, "zz" * 32, None, 7])
def test_a_nonce_that_is_not_32_bytes_is_refused(folder, nonce):
    async def talk(reader, writer):
        await _say(writer, _hello(client_nonce=nonce))
        return await reader.read()
    outcome, said = asyncio.run(_outcome(folder, talk))
    assert isinstance(outcome, daemon_serving.Refused) and said == b""


@pytest.mark.parametrize("proof", ["00" * 32, "", "zz", None])
def test_who_cannot_prove_the_key_is_told_nothing_more(folder, proof):
    async def talk(reader, writer):
        await _say(writer, _hello())
        challenge = await read_frame(reader, key=None, expected_seq=0, limit=LIMIT)
        assert challenge.type == "challenge" and challenge.payload["proto"] == PROTOCOL
        await _say(writer, {"type": "auth", "proof": proof})
        return await reader.read()
    outcome, said = asyncio.run(_outcome(folder, talk))
    assert isinstance(outcome, daemon_serving.Refused) and said == b""


def test_an_earlier_proof_is_worth_nothing_on_a_new_connection(folder):
    """The server's nonce is its own and new each time."""
    async def talk(reader, writer):
        await _say(writer, _hello())
        return (await read_frame(reader, key=None, expected_seq=0, limit=LIMIT)).payload["server_nonce"]

    async def go():
        nonces = set()
        for _ in range(3):
            admitted = asyncio.Queue()
            server = await _serving(folder, admitted)
            reader, writer = await asyncio.open_unix_connection(str(folder / "s.sock"))
            nonces.add(await talk(reader, writer))
            writer.close()
            await admitted.get()
            server.close()
            await server.wait_closed()
            (folder / "s.sock").unlink(missing_ok=True)
        return nonces
    found = asyncio.run(go())
    assert len(found) == 3 and all(len(bytes.fromhex(n)) == 32 for n in found)


def test_something_else_than_a_hello_or_a_proof_is_refused(folder):
    async def first(reader, writer):
        await _say(writer, _hello(type="auth"))

    async def second(reader, writer):
        await _say(writer, _hello())
        await read_frame(reader, key=None, expected_seq=0, limit=LIMIT)
        await _say(writer, {"type": "hello", "proof": "00" * 32})
    for talk in (first, second):
        outcome, _ = asyncio.run(_outcome(folder, talk))
        assert isinstance(outcome, daemon_serving.Refused)
        (folder / "s.sock").unlink(missing_ok=True)


def test_who_says_nothing_is_not_waited_for_past_the_limit(folder):
    async def talk(reader, writer):
        return await reader.read()
    outcome, _ = asyncio.run(_outcome(folder, talk, timeout_s=0.05))
    assert isinstance(outcome, asyncio.TimeoutError)


def test_who_stops_after_the_challenge_is_not_waited_for_either(folder):
    async def talk(reader, writer):
        await _say(writer, _hello())
        return await reader.read()
    outcome, _ = asyncio.run(_outcome(folder, talk, timeout_s=0.05))
    assert isinstance(outcome, asyncio.TimeoutError)


def test_another_user_is_refused_before_a_word_is_read(folder, monkeypatch):
    monkeypatch.setattr(socket_peer.os, "getuid", lambda: os.geteuid() + 1)

    async def talk(reader, writer):
        return await reader.read()
    outcome, said = asyncio.run(_outcome(folder, talk))
    assert isinstance(outcome, socket_peer.PeerRefused) and said == b""


def test_a_frame_out_of_order_after_the_handshake_ends_it(folder):
    async def go():
        admitted = asyncio.Queue()
        server = await _serving(folder, admitted)
        link = Link(Limits(), path=folder / "s.sock")
        await link.start()
        there = await asyncio.wait_for(admitted.get(), 10)
        assert await link.wait_connected(10)
        link._send_seq = 5
        await link.send({"type": "ask"})
        with pytest.raises(WireError, match="sequence 5, expected 1"):
            await there.read()
        await link.close()
        server.close()
    asyncio.run(go())
