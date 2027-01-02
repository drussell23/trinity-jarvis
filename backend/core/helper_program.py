"""The serving side of a small JARVIS helper program: one per folder, gone when nobody needs it.

A helper holds ``folder/helper.lock`` for as long as it lives, so there is never a
second one for the same folder: that one leaves with :data:`TAKEN`. It ends when
nothing was asked for ``idle_unload_s``, when memory reaches the tier its judge
names, when its declared owner ends (``brainstem.parent_watch``), or when it is told
to. What runs is finished within ``stop_grace_s``, then refused.

After the handshake (``daemon_serving``) it sends its :attr:`Service.hello`. Each
request has a number of its own (``id``) and gets one answer with that number, or
``refused`` with why. ``forget`` (id) takes one back. ``helper_link`` is the other end.
"""
from __future__ import annotations

import asyncio
import logging
import os
import secrets
import signal
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Optional, Protocol, Set

from backend.core import daemon_serving
from backend.core.daemon_link import Frame, WireError

logger = logging.getLogger("JARVIS.Helper")

SOCKET, KEY, LOCK = "helper.sock", "channel.key", "helper.lock"
#: Exit codes, beside 0: another one serves this folder; the policy has switched it off.
TAKEN, SWITCHED_OFF = 75, 78


class Unfit(ValueError):
    """A request that cannot be answered as it was made. Its words are told to who asked."""


@dataclass(frozen=True)
class Terms:
    """What both ends of one kind of helper agree on."""
    protocol: str
    judge: str                  # memory_sovereign.judges.<judge>.shed_at_tier
    idle_unload_s: float
    handshake_timeout_s: float
    stop_grace_s: float
    max_frame_bytes: int


class Service(Protocol):
    hello: Dict[str, Any]
    async def answer(self, wanted: Dict[str, Any]) -> Dict[str, Any]: ...
    async def close(self) -> None: ...


class Stay:
    """How long it stays: until :meth:`end`, or until nothing was in hand for *idle_s*."""

    def __init__(self, idle_s: float) -> None:
        self._idle_s, self._busy = idle_s, 0
        self._timer: Optional[asyncio.TimerHandle] = None
        self._over: "asyncio.Future[str]" = asyncio.get_running_loop().create_future()
        self._rest()

    def end(self, why: str) -> None:
        """Let :meth:`over` return *why* (the first reason stands)."""
        if not self._over.done():
            self._over.set_result(why)

    async def over(self) -> str:
        return await asyncio.shield(self._over)

    def begin(self) -> None:
        self._busy += 1
        self._quiet()

    def done(self) -> None:
        self._busy -= 1
        if not self._busy and not self._over.done():
            self._rest()

    def _rest(self) -> None:
        self._timer = asyncio.get_running_loop().call_later(self._idle_s, self.end, "idle")

    def _quiet(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None


class Desk:
    """Takes connections for one service. Everything here runs on one loop."""

    def __init__(self, service: Service, stay: Stay, terms: Terms, key: bytes) -> None:
        self._service, self._stay, self._terms, self._key = service, stay, terms, key
        self._answering: Set["asyncio.Task[None]"] = set()

    async def client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        asked: Dict[int, "asyncio.Task[None]"] = {}
        try:
            there = await daemon_serving.admit(
                reader, writer, protocol=self._terms.protocol, key=self._key, limit=self._terms.max_frame_bytes,
                timeout_s=self._terms.handshake_timeout_s)
            await there.send({"type": "hello", **self._service.hello})
            while True:
                self._take(there, await there.read(), asked)
        except (asyncio.IncompleteReadError, OSError, WireError, asyncio.TimeoutError) as exc:
            logger.debug("[Helper] a connection ended: %s", exc)
        finally:
            for task in list(asked.values()):
                task.cancel()
            writer.close()

    def _take(self, there: daemon_serving.Controller, said: Frame, asked: Dict[int, "asyncio.Task[None]"]) -> None:
        name = said.payload.get("id")
        if said.type == "forget" and name in asked:
            asked[name].cancel()
        elif said.type == "ask":
            if not isinstance(name, int) or name in asked:
                raise WireError("a request needs a number of its own")
            self._stay.begin()
            task = asked[name] = asyncio.get_running_loop().create_task(self._answer(there, name, said.payload))
            self._answering.add(task)
            task.add_done_callback(self._answering.discard)
            task.add_done_callback(lambda _: asked.pop(name, None))
            task.add_done_callback(lambda _: self._stay.done())

    async def _answer(self, there: daemon_serving.Controller, name: int, wanted: Dict[str, Any]) -> None:
        try:
            reply = {**await self._service.answer(wanted), "type": "answer", "id": name}
        except Unfit as exc:
            reply = {"type": "refused", "id": name, "why": str(exc)}
        except Exception as exc:  # noqa: BLE001 -- told by its kind: its words may quote what was asked
            logger.warning("[Helper] a request failed: %r", exc)
            reply = {"type": "refused", "id": name, "why": type(exc).__name__}
        try:
            await there.send(reply)
        except OSError:
            logger.debug("[Helper] an answer found nobody")

    async def close(self) -> None:
        """What is in hand is finished, for as long as the grace lasts."""
        if self._answering:
            await asyncio.wait(self._answering, timeout=self._terms.stop_grace_s)


def hold(folder: Path) -> Optional[int]:
    """The folder's lock, held until this process ends; None when another holds it."""
    import fcntl

    fd = os.open(folder / LOCK, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def new_key(folder: Path) -> bytes:
    """A channel key for this process's life, for this user's eyes only. Never half written."""
    key, beside = secrets.token_bytes(32), folder / (KEY + ".new")
    beside.unlink(missing_ok=True)
    with os.fdopen(os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        file.write(key.hex())
    os.replace(beside, folder / KEY)
    return key


async def follow_memory(judge: str, shed: Callable[[str], None]) -> None:
    """Call *shed* once the one memory verdict reaches *judge*'s tier. A verdict
    that is missing or stale sheds nothing."""
    from backend.core import sovereign_state as st

    s = st.settings()
    at = st.act_at(s, judge, "shed_at_tier")
    async for reading in st.watch(st.path(s), boot=st.boot_session(), s=s):
        if reading.state is not None and st.rung(s, reading.state.pressure_tier) >= at:
            shed(f"memory is {reading.state.pressure_tier}")
            return


def _unwatched(task: "asyncio.Task[None]") -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.warning("[Helper] memory is not watched (%r): only idleness ends it", task.exception())


def _announce(fd: Optional[int]) -> None:
    from backend.core.owned_process import READY_WORD

    if fd is not None:
        try:
            os.write(fd, READY_WORD)
        except OSError:
            logger.debug("[Helper] who started it no longer listens")
        os.close(fd)


async def serve(folder: Path, terms: Terms, make: Callable[[Stay], Service], ready_fd: Optional[int] = None) -> str:
    """Serve what *make* makes in *folder* until it is over; why it was."""
    loop, stay = asyncio.get_running_loop(), Stay(terms.idle_unload_s)
    service = make(stay)
    desk = Desk(service, stay, terms, new_key(folder))
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stay.end, "told to")
    # A crash's leftover socket is replaced: the lock says nobody is behind it.
    server = await asyncio.start_unix_server(desk.client, str(folder / SOCKET), limit=terms.max_frame_bytes)
    memory = loop.create_task(follow_memory(terms.judge, stay.end))
    memory.add_done_callback(_unwatched)
    _announce(ready_fd)
    try:
        return await stay.over()
    finally:
        server.close()
        (folder / SOCKET).unlink(missing_ok=True)
        memory.cancel()
        await desk.close()
        await service.close()


__all__ = ["KEY", "LOCK", "SOCKET", "SWITCHED_OFF", "Service", "Stay", "TAKEN", "Terms", "Unfit", "follow_memory",
           "hold", "new_key", "serve"]
