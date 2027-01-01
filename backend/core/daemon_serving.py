"""
daemon_serving - the serving end of a link, for a JARVIS process written in Python.

``daemon_link`` is the end that connects. The daemons it was written for are
Swift and bring their own serving end (``ControlServer.swift``); this is the
same handshake for a Python one, on the same framing:

1. the system says who is connected (``socket_peer``), before a word is read;
2. ``hello`` (protocol name, nonce) is answered with ``challenge`` (own nonce);
3. ``auth`` proves the channel key, and ``authenticated`` proves it back.

Whoever fails a step hears nothing more. What is said afterwards is the
service's own business.
"""
from __future__ import annotations

import asyncio
import hmac
import secrets
from typing import Any, Dict, Optional

from backend.core import socket_peer
from backend.core.daemon_link import Frame, SessionKeys, encode, read_frame, session_keys

_NONCE_BYTES = 32


class Refused(PermissionError):
    """The other end spoke another protocol, or could not prove the channel key."""


def _bytes_of(said: Any) -> bytes:
    """The bytes a hex word stands for; none when it is not one."""
    try:
        return bytes.fromhex(said) if isinstance(said, str) else b""
    except ValueError:
        return b""


class Controller:
    """One admitted connection. ``read`` is for one task; ``send`` for any on the loop."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, keys: SessionKeys,
                 limit: int) -> None:
        self._reader, self._writer, self._keys, self._limit = reader, writer, keys, limit
        self._heard, self._said = 0, 0

    async def read(self) -> Frame:
        """The next frame. WireError when it is not one, IncompleteReadError at the end."""
        self._heard += 1
        return await read_frame(self._reader, key=self._keys.c2s, expected_seq=self._heard, limit=self._limit)

    async def send(self, payload: Dict[str, Any], binary: bytes = b"") -> None:
        self._said += 1             # numbered and written without a pause between: senders cannot cross
        self._writer.write(encode(payload, seq=self._said, key=self._keys.s2c, binary=binary))
        await self._writer.drain()


async def _heard(reader: asyncio.StreamReader, kind: str, limit: int) -> Dict[str, Any]:
    frame = await read_frame(reader, key=None, expected_seq=0, limit=limit)
    if frame.type != kind:
        raise Refused(f"{frame.type or 'a frame without a type'} instead of {kind}")
    return frame.payload


async def _agreed(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, protocol: str, key: bytes,
                  limit: int) -> SessionKeys:
    hello = await _heard(reader, "hello", limit)
    if hello.get("proto") != protocol:
        raise Refused(f"it speaks {hello.get('proto')!r}, not {protocol!r}")
    theirs, mine = _bytes_of(hello.get("client_nonce")), secrets.token_bytes(_NONCE_BYTES)
    if len(theirs) != _NONCE_BYTES:
        raise Refused("its nonce is not one")
    writer.write(encode({"type": "challenge", "proto": protocol, "server_nonce": mine.hex()}, seq=0, key=None))
    await writer.drain()
    keys = session_keys(protocol, key, theirs, mine)
    if not hmac.compare_digest(_bytes_of((await _heard(reader, "auth", limit)).get("proof")), keys.client_proof):
        raise Refused("it could not prove the channel key")
    return keys


async def admit(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, protocol: str, key: bytes,
                limit: int, timeout_s: Optional[float]) -> Controller:
    """The connection's Controller once both ends have proved the key. Raises
    :class:`Refused`, ``PeerRefused``, ``WireError`` or ``TimeoutError``; the
    caller closes the connection."""
    socket_peer.require_same_user(writer.get_extra_info("socket"))
    keys = await asyncio.wait_for(_agreed(reader, writer, protocol, key, limit), timeout_s)
    there = Controller(reader, writer, keys, limit)
    await there.send({"type": "authenticated", "server_proof": keys.server_proof.hex()})
    return there


__all__ = ["Controller", "Refused", "admit"]
