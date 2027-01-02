"""Asking the shared embedder for vectors, from any thread or event loop.

A vector that was given before comes from this process's own cache. Otherwise
the embedder is asked, and started when it is not there. Nobody waits longer than
their lane's timeout: :class:`Unavailable` means "search by words", and a start
goes on for the next one who asks. One start serves everyone who waits, and
the process itself lets only one live per folder (``service.hold``).

It lives and dies with its *owner*: the kernel when there is one, whoever
starts it, else the process that starts it (``shared.where``). Started for another process, it is
started through a helper that leaves at once: ``core.ov_stop`` ends everything
O+V started, and the kernel's embedder is not O+V's to take along.

The link has its own thread, so that a held event loop holds nobody else.
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import itertools
import logging
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any, Awaitable, Callable, Coroutine, Dict, List, Optional, Sequence, Tuple, TypeVar

import numpy as np

from backend.core import owned_process
from backend.core.daemon_link import DaemonLink, Frame
from backend.core.embedder import policy as ep, service, vectors
from backend.core.embedder.cache import VectorCache
from backend.core.embedder.lanes import BACKGROUND, INTERACTIVE  # noqa: F401 -- the lanes, for callers
from backend.core.embedder.space import SpaceMismatch, SpaceUnavailable, VectorSpace

try:
    from backend.core.state_dirs import StateDirError, private_dir
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import StateDirError, private_dir  # type: ignore[no-redef]

logger = logging.getLogger("JARVIS.Embedder")

ROOT = Path(__file__).resolve().parents[3]
#: Starts what it is given, in a session of its own, and leaves.
_HELPER = "import subprocess, sys; subprocess.Popen(sys.argv[1:], close_fds=False, start_new_session=True)"

Admit = Callable[[], Awaitable[Tuple[bool, str]]]
_T = TypeVar("_T")
#: Vectors, one row a text, and the space they were made in (None when no text was given).
Named = Tuple[np.ndarray, Optional[VectorSpace]]


class Unavailable(RuntimeError):
    """No vectors now (said why). Callers search by words."""


class _Gone(Exception):
    """The embedder left while it was asked."""


class _Link(DaemonLink):
    protocol = service.PROTOCOL
    title = "Embedder"


def _turn(loop: asyncio.AbstractEventLoop) -> None:
    loop.run_forever()
    loop.close()


def _someone_serves(path: Path) -> bool:
    """Does anyone take connections there? A crash leaves its socket's file, and nobody behind it."""
    with socket.socket(socket.AF_UNIX) as asking:
        asking.settimeout(1)
        try:
            asking.connect(str(path))
        except OSError:
            return False
    return True


class _Pace:
    """What a link asks of its limits (``daemon_link.LinkLimits``), from the policy."""

    def __init__(self, policy: ep.Policy) -> None:
        self._policy = policy

    def reconnect_base_s(self) -> float: return self._policy.link["reconnect_base_s"]
    def reconnect_cap_s(self) -> float: return self._policy.link["reconnect_cap_s"]
    def heartbeat_s(self) -> float: return self._policy.link["heartbeat_s"]
    def handshake_timeout_s(self) -> float: return self._policy.handshake_timeout_s
    def max_frame_bytes(self) -> int: return self._policy.max_frame_bytes


async def room_for_it() -> Tuple[bool, str]:
    """Would the embedder leave again at once? Not started from the tier on at which it is shed."""
    def asked() -> Tuple[bool, str]:
        from backend.core import sovereign_state as st
        tier, why = st.fresh_tier()
        if tier is None:
            return True, why
        return st.rung(st.settings(), tier) < st.act_at(st.settings(), "embedder", "shed_at_tier"), why
    return await asyncio.to_thread(asked)


class Client:
    """One process's way to the embedder. At each start, on a thread of its own, *where* says the folder
    it serves and whom it belongs to, and *model* the folder of its files."""

    def __init__(self, policy: ep.Policy, *, where: Callable[[], Tuple[Path, int]], model: Callable[[], Path],
                 admit: Admit = room_for_it) -> None:
        self._policy, self._where, self._model, self._admit = policy, where, model, admit
        self._cache = VectorCache(policy.cache_bytes)
        self._space: Optional[VectorSpace] = None
        self._link: Optional[_Link] = None
        self._proc: Any = None
        self._starting: Optional["asyncio.Task[_Link]"] = None
        self._asked: Dict[int, "asyncio.Future[bytes]"] = {}
        self._numbers = itertools.count(1)
        self._guard = threading.Lock()
        self._closing = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._restarts = owned_process.RestartGovernor(
            *(lambda n=n: policy.restart[n] for n in ("base_s", "cap_s", "limit", "window_s")))  # type: ignore[misc]

    # -- for the callers ----------------------------------------------------

    def embed(self, texts: Sequence[str], lane: str) -> np.ndarray:
        """The vectors of *texts*, one row each, waited for. Never on an event loop."""
        return self.embed_named(texts, lane)[0]

    async def embed_async(self, texts: Sequence[str], lane: str) -> np.ndarray:
        return (await self.embed_named_async(texts, lane))[0]

    def embed_named(self, texts: Sequence[str], lane: str) -> Named:
        """:meth:`embed`, with the space to keep beside vectors that are saved. Asked for
        afterwards it could be the next embedder's, and the label would be wrong for good."""
        return self._put(self._within(list(texts), lane)).result()

    async def embed_named_async(self, texts: Sequence[str], lane: str) -> Named:
        return await asyncio.wrap_future(self._put(self._within(list(texts), lane)))

    def prewarm(self) -> None:
        """Have it up soon. Returns at once; a start that fails is the next caller's to hear."""
        self._put(self._warm())

    def close(self) -> None:
        """Let go of the embedder; one this process owns is ended. Who still waits hears Unavailable."""
        with self._guard:
            loop, self._loop = self._loop, None
            if loop is not None:
                asyncio.run_coroutine_threadsafe(self._down(), loop).result()
                loop.call_soon_threadsafe(loop.stop)

    def _put(self, work: Coroutine[Any, Any, Any]) -> "concurrent.futures.Future[Any]":
        with self._guard:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                threading.Thread(target=_turn, args=(self._loop,), name="embedder-link", daemon=True).start()
            return asyncio.run_coroutine_threadsafe(work, self._loop)

    # -- one request (everything below runs on the link's thread) -------------

    async def _within(self, texts: List[str], lane: str) -> Named:
        limit = self._policy.timeout_ms[lane]
        try:
            return await asyncio.wait_for(self._vectors(texts, lane), limit / 1000)
        except asyncio.TimeoutError:
            raise Unavailable(f"the embedder did not answer within {limit:g} ms") from None
        except asyncio.CancelledError:
            if self._closing:
                raise Unavailable("the embedder was let go of") from None
            raise

    async def _vectors(self, texts: List[str], lane: str) -> Named:
        if not texts:
            return np.empty((0, int(self._policy.how["dim"])), np.float32), None
        for last in (False, True):
            try:
                return await self._gathered(texts, lane)
            except _Gone:           # it may have left, idle, as it was asked: a new one is asked once
                if last:
                    raise Unavailable("the embedder left while it was asked") from None
        raise AssertionError("unreachable")

    async def _gathered(self, texts: List[str], lane: str) -> Named:
        if self._space is None:
            await self._up()
        space = self._space
        assert space is not None
        found = {t: self._cache.get(space.key(t)) for t in texts}
        missing = [t for t, vector in found.items() if vector is None]
        most = service.most_texts(self._policy)
        for start in range(0, len(missing), most):
            some = missing[start:start + most]
            for text, row in zip(some, await self._ask(some, lane, space)):
                self._cache.put(space.key(text), row)
                found[text] = row
        return np.stack([found[t] for t in texts]), space  # type: ignore[arg-type]

    async def _ask(self, texts: List[str], lane: str, space: VectorSpace) -> np.ndarray:
        link = await self._up()
        name = next(self._numbers)
        answer = self._asked[name] = asyncio.get_running_loop().create_future()
        try:
            if not await self._told(link, {"type": "embed", "id": name, "space": space.digest, "lane": lane,
                                           "texts": texts}):
                raise _Gone()
            return vectors.unpack(await answer, digest=space.digest, dim=space.dim)
        except asyncio.CancelledError:
            await self._told(link, {"type": "forget", "id": name})
            raise
        except (vectors.VectorsMalformed, SpaceMismatch) as exc:
            raise Unavailable(f"an answer that cannot be used: {exc}") from exc
        finally:
            self._asked.pop(name, None)

    @staticmethod
    async def _told(link: _Link, payload: Dict[str, Any]) -> bool:
        try:
            return await link.send(payload)
        except OSError:
            return False

    def _heard(self, frame: Frame) -> None:
        if frame.type == "space":
            self._space = VectorSpace(**frame.payload["space"])
            return
        waiting = self._asked.get(frame.payload.get("id"))  # type: ignore[arg-type]
        if waiting is None or waiting.done():
            return
        if frame.type == "vectors":
            waiting.set_result(frame.binary)
        elif frame.payload.get("why") == "Closed":
            waiting.set_exception(_Gone())
        else:
            waiting.set_exception(Unavailable(f"refused: {frame.payload.get('why')}"))

    # -- up and down ----------------------------------------------------------

    async def _warm(self) -> None:
        try:
            await self._up()
        except Unavailable as exc:
            logger.info("[Embedder] not up: %s", exc)

    async def _up(self) -> _Link:
        """The link, serving. One start for everyone; it outlives a caller who stops waiting."""
        if self._link is not None and self._link.connected and self._space is not None:
            return self._link
        if self._starting is None or self._starting.done():
            self._starting = asyncio.get_running_loop().create_task(self._start())
            self._starting.add_done_callback(lambda t: t.cancelled() or t.exception())   # heard, whoever still waits
        return await asyncio.shield(self._starting)

    async def _start(self) -> _Link:
        await self._leave()
        if not hasattr(socket, "AF_UNIX") or sys.platform == "win32":
            raise Unavailable("no embedder on this system yet")
        folder, owner = await self._found(self._where)
        if await asyncio.to_thread(_someone_serves, folder / service.SOCKET):
            link = await self._joined(folder, self._policy.handshake_timeout_s)
            if link is not None:
                return link
        model = await self._found(self._model)
        allowed, why = await self._admit()
        looping = self._restarts.crash_looping()
        if not allowed or looping:
            raise Unavailable(f"not started: {looping or why}")
        await asyncio.sleep(self._restarts.delay_s(first=not self._restarts.starts))
        self._restarts.started()
        await self._launched(folder, model, owner)
        link = await self._joined(folder, self._policy.start_timeout_s)
        if link is None:
            raise Unavailable(f"it was started and does not answer (see {folder / 'embedder.log'})")
        self._restarts.came_up()
        return link

    @staticmethod
    async def _found(look: Callable[[], _T]) -> _T:
        try:
            return await asyncio.to_thread(look)
        except (OSError, SpaceUnavailable, StateDirError) as exc:
            raise Unavailable(f"not started: {exc}") from exc

    async def _joined(self, folder: Path, limit_s: float) -> Optional[_Link]:
        """A link to whoever serves the folder, once it has named its space; None when nobody does in time."""
        link = _Link(_Pace(self._policy), path=folder / service.SOCKET, key_file=folder / service.KEY)
        named: "asyncio.Future[None]" = asyncio.get_running_loop().create_future()
        link.on("*", self._heard)
        link.on("space", lambda _f: None if named.done() else named.set_result(None))
        await link.start()
        try:
            await asyncio.wait_for(named, limit_s)
        except asyncio.TimeoutError:
            logger.info("[Embedder] nobody answers in %s (%s)", folder, link.stats.last_error or "no socket")
            await link.close()
            return None
        link.on("link_down", lambda _f: self._lost(link))
        self._link = link
        return link

    def _lost(self, link: _Link) -> None:
        """It is gone: whoever waits is told, and nobody calls after it until someone asks again."""
        if link is self._link:
            self._link = None
            for waiting in self._asked.values():
                if not waiting.done():
                    waiting.set_exception(_Gone())
        asyncio.get_running_loop().create_task(link.close())

    async def _leave(self) -> None:
        link, self._link = self._link, None
        if link is not None:
            await link.close()

    async def _down(self) -> None:
        self._closing = True
        others = asyncio.all_tasks() - {asyncio.current_task()}
        for task in others:
            task.cancel()
        await asyncio.gather(*others, return_exceptions=True)
        await self._leave()
        await owned_process.stop_process(self._proc, grace_s=self._policy.stop_grace_s)
        self._starting, self._closing = None, False

    # -- the process ------------------------------------------------------------

    async def _launched(self, folder: Path, model: Path, owner: int) -> None:
        """Start one, and wait for its word that it serves. One that finds
        another serving leaves without a word; the link then finds that other."""
        read, write = owned_process.readiness_pipe()
        try:
            self._proc = await asyncio.to_thread(self._spawn, folder, model, owner, write)
        except (OSError, StateDirError) as exc:
            os.close(read)
            raise Unavailable(f"it could not be started: {exc}") from exc
        finally:
            os.close(write)
        await owned_process.announced(read, self._policy.start_timeout_s)

    @staticmethod
    def _program() -> List[str]:
        return [sys.executable, "-m", "backend.core.embedder.service"]

    def _spawn(self, folder: Path, model: Path, owner: int, ready_fd: int) -> Any:
        private_dir(folder)
        argv = [*self._program(), "--dir", str(folder), "--model", str(model),
                "--ready-fd", str(ready_fd)]
        if owner != os.getpid():
            argv = [sys.executable, "-c", _HELPER, *argv]
        with open(folder / "embedder.log", "ab") as log:
            return subprocess.Popen(argv, cwd=ROOT, env=owned_process.bound_to(parent=owner),
                                    pass_fds=(ready_fd,), stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT, start_new_session=True)


__all__ = ["BACKGROUND", "Client", "INTERACTIVE", "Unavailable", "room_for_it"]
