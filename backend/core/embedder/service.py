"""The embedder's own process: one model, served to this user's JARVIS processes.

``python -m backend.core.embedder.service --dir D --model M [--ready-fd N]``

It holds ``D/embedder.lock`` for as long as it lives, so there is never a second
one for the same folder: that one leaves with :data:`TAKEN` before it loads
anything. It ends when nothing was asked for ``idle_unload_s``, when memory
reaches the policy's tier, when its declared owner ends
(``brainstem.parent_watch``), or when it is told to; what waits then is refused
and what runs is finished.

After the handshake (``daemon_serving``) it says which space its vectors are in.
A request is ``embed`` (id, space, lane, texts), answered by ``vectors`` with the
table in the frame's binary part, or ``refused`` with why. ``forget`` (id) takes
one back. No text is logged or kept.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import secrets
import signal
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np

from backend.core import daemon_serving
from backend.core.daemon_link import Frame, WireError
from backend.core.embedder import vectors
from backend.core.embedder.lanes import Lanes, Limits
from backend.core.embedder.policy import Policy, current
from backend.core.embedder.space import VectorSpace

logger = logging.getLogger("JARVIS.Embedder")

PROTOCOL = "jarvis-embedder/1"
SOCKET, KEY, LOCK = "embedder.sock", "channel.key", "embedder.lock"
#: Its exit codes, beside 0: another one serves this folder; the policy has no embedder.
TAKEN, SWITCHED_OFF = 75, 78
#: What a reply holds besides its numbers, at the most (header, type, id).
_REPLY_ROOM = 1024


class Unfit(ValueError):
    """A request that cannot be answered as it was made."""


def most_texts(policy: Policy) -> int:
    """How many texts one request may hold: their vectors must fit in one frame."""
    return max(1, (policy.max_frame_bytes - _REPLY_ROOM) // (int(policy.how["dim"]) * 4))


class Service:
    """Answers every connection from one set of lanes. Everything runs on one loop."""

    def __init__(self, lanes: Lanes, space: VectorSpace, policy: Policy, key: bytes) -> None:
        self._lanes, self._space, self._policy, self._key = lanes, space, policy, key
        self._busy = 0
        self._timer: Optional[asyncio.TimerHandle] = None
        self._answering: Set["asyncio.Task[None]"] = set()
        self._over: "asyncio.Future[str]" = asyncio.get_running_loop().create_future()
        self._rest()

    # -- how long it stays --------------------------------------------------

    def end(self, why: str) -> None:
        """Let :meth:`over` return *why* (the first reason stands)."""
        if not self._over.done():
            self._over.set_result(why)

    async def over(self) -> str:
        return await asyncio.shield(self._over)

    def _rest(self) -> None:
        self._timer = asyncio.get_running_loop().call_later(self._policy.idle_unload_s, self.end, "idle")

    def _begin(self) -> None:
        self._busy += 1
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def _done(self, task: "asyncio.Task[None]") -> None:
        self._answering.discard(task)
        self._busy -= 1
        if not self._busy:
            self._rest()

    async def close(self) -> None:
        """Finish what runs, refuse the rest, and say so to whoever still listens."""
        await self._lanes.close(finish=True)
        if self._answering:
            await asyncio.wait(self._answering, timeout=self._policy.handshake_timeout_s)
        if self._timer is not None:
            self._timer.cancel()

    # -- one connection -----------------------------------------------------

    async def client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        asked: Dict[Any, "asyncio.Task[None]"] = {}
        try:
            there = await daemon_serving.admit(
                reader, writer, protocol=PROTOCOL, key=self._key, limit=self._policy.max_frame_bytes,
                timeout_s=self._policy.handshake_timeout_s)
            await there.send({"type": "space", "space": asdict(self._space)})
            while True:
                self._take(there, await there.read(), asked)
        except (asyncio.IncompleteReadError, OSError, WireError, asyncio.TimeoutError) as exc:
            logger.debug("[Embedder] a connection ended: %s", exc)
        finally:
            for task in list(asked.values()):
                task.cancel()
            writer.close()

    def _take(self, there: daemon_serving.Controller, said: Frame, asked: Dict[Any, "asyncio.Task[None]"]) -> None:
        name = said.payload.get("id")
        if said.type == "forget" and name in asked:
            asked[name].cancel()
        elif said.type == "embed":
            if not isinstance(name, int) or name in asked:
                raise WireError("an embed request needs a number of its own")
            self._begin()
            task = asked[name] = asyncio.get_running_loop().create_task(self._answer(there, name, said.payload))
            self._answering.add(task)
            task.add_done_callback(self._done)
            task.add_done_callback(lambda _: asked.pop(name, None))

    async def _answer(self, there: daemon_serving.Controller, name: int, wanted: Dict[str, Any]) -> None:
        try:
            texts, lane = self._checked(wanted)
            rows = await asyncio.gather(*(self._lanes.submit(t, lane) for t in texts))
            reply: Tuple[Dict[str, Any], bytes] = (
                {"type": "vectors", "id": name}, vectors.pack(np.stack(rows), self._space.digest))
        except Unfit as exc:
            reply = {"type": "refused", "id": name, "why": str(exc)}, b""
        except Exception as exc:  # noqa: BLE001 -- told by its kind: its words may quote the text
            reply = {"type": "refused", "id": name, "why": type(exc).__name__}, b""
        try:
            await there.send(*reply)
        except OSError:
            logger.debug("[Embedder] an answer found nobody")

    def _checked(self, wanted: Dict[str, Any]) -> Tuple[List[str], str]:
        texts, lane = wanted.get("texts"), wanted.get("lane")
        if wanted.get("space") != self._space.digest:
            raise Unfit("vectors of another space were asked for")
        if not isinstance(lane, str) or lane not in self._policy.timeout_ms:
            raise Unfit("no such lane")
        if not isinstance(texts, list) or not texts or not all(isinstance(t, str) for t in texts):
            raise Unfit("texts must be a list of texts")
        if len(texts) > most_texts(self._policy):
            raise Unfit(f"{len(texts)} texts in one request, at most {most_texts(self._policy)}")
        return texts, lane


# ---------------------------------------------------------------------------
# The process
# ---------------------------------------------------------------------------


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
    fd = os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key.hex())
    os.replace(beside, folder / KEY)
    return key


async def follow_memory(shed: Callable[[str], None]) -> None:
    """Call *shed* once the one memory verdict reaches the policy's tier. A
    verdict that is missing or stale sheds nothing."""
    from backend.core import sovereign_state as st

    s = st.settings()
    at = st.act_at(s, "embedder", "shed_at_tier")
    async for reading in st.watch(st.path(s), boot=st.boot_session(), s=s):
        if reading.state is not None and st.rung(s, reading.state.pressure_tier) >= at:
            shed(f"memory is {reading.state.pressure_tier}")
            return


def _unwatched(task: "asyncio.Task[None]") -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.warning("[Embedder] memory is not watched (%r): only idleness ends it", task.exception())


def _announce(fd: Optional[int]) -> None:
    from backend.core.owned_process import READY_WORD

    if fd is not None:
        try:
            os.write(fd, READY_WORD)
        except OSError:
            logger.debug("[Embedder] who started it no longer listens")
        os.close(fd)


async def serve(folder: Path, engine: Any, policy: Policy, ready_fd: Optional[int] = None) -> str:
    """Serve *engine* in *folder* until it is over; why it was."""
    lanes = Lanes(engine, Limits(**{n: getattr(policy, n) for n in Limits.__dataclass_fields__}))
    service = Service(lanes, engine.space, policy, new_key(folder))
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, service.end, "told to")
    server = await asyncio.start_unix_server(service.client, str(folder / SOCKET), limit=policy.max_frame_bytes)
    memory = loop.create_task(follow_memory(service.end))
    memory.add_done_callback(_unwatched)
    _announce(ready_fd)
    try:
        return await service.over()
    finally:
        server.close()
        (folder / SOCKET).unlink(missing_ok=True)
        memory.cancel()
        await service.close()


def _asked(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="embedder")
    parser.add_argument("--dir", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--ready-fd", type=int)
    return parser.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    asked, policy = _asked(argv), current()
    if policy is None:
        return SWITCHED_OFF
    if hold(asked.dir) is None:
        return TAKEN
    from brainstem import parent_watch

    parent_watch.install()
    from backend.core.embedder.onnx_engine import OnnxEngine

    engine = OnnxEngine(asked.model, policy.how)
    logger.info("[Embedder] serving (pid %s)", os.getpid())
    logger.info("[Embedder] over: %s", asyncio.run(serve(asked.dir, engine, policy, asked.ready_fd)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
