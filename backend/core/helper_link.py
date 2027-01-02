"""Asking a small helper program (``helper_program``), from any thread or event loop.

The helper is started when it is asked and not there. Nobody waits longer than the
limit they gave: :class:`Unavailable` says why there is no answer, and a start goes
on for the next one who asks. One start serves everyone who waits, and the program
itself lets only one live per folder. It belongs to the process that started it and
ends with it; another process that used it starts one of its own.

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
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Coroutine, Dict, List, Optional, Tuple

from backend.core import helper_program as hp, owned_process
from backend.core.daemon_link import DaemonLink, Frame
from backend.core.state_dirs import StateDirError, private_dir

logger = logging.getLogger("JARVIS.Helper")
ROOT = Path(__file__).resolve().parents[2]
Admit = Callable[[], Awaitable[Tuple[bool, str]]]
#: The folder it serves, and the command that starts it there (without ``--ready-fd``).
Place = Tuple[Path, List[str]]


class Unavailable(RuntimeError):
    """No answer now (said why)."""


class _Gone(Exception):
    """The helper left while it was asked."""


@dataclass(frozen=True)
class Pace:
    """How a link connects and a helper is started (``daemon_link.LinkLimits``)."""
    link: Dict[str, float]          # reconnect_base_s, reconnect_cap_s, heartbeat_s
    restart: Dict[str, float]       # base_s, cap_s, limit, window_s
    start_timeout_s: float
    terms: hp.Terms

    def reconnect_base_s(self) -> float: return self.link["reconnect_base_s"]
    def reconnect_cap_s(self) -> float: return self.link["reconnect_cap_s"]
    def heartbeat_s(self) -> float: return self.link["heartbeat_s"]
    def handshake_timeout_s(self) -> float: return self.terms.handshake_timeout_s
    def max_frame_bytes(self) -> int: return self.terms.max_frame_bytes


class _Link(DaemonLink):
    title = "Helper"

    def __init__(self, pace: Pace, folder: Path) -> None:
        self.protocol = pace.terms.protocol
        super().__init__(pace, path=folder / hp.SOCKET, key_file=folder / hp.KEY)


def _someone_serves(path: Path) -> bool:
    """Does anyone take connections there? A crash leaves its socket's file, and nobody behind it."""
    with socket.socket(socket.AF_UNIX) as asking:
        asking.settimeout(1)
        try:
            asking.connect(str(path))
        except OSError:
            return False
    return True


def _turn(loop: asyncio.AbstractEventLoop) -> None:
    loop.run_forever()
    loop.close()


async def room_for(judge: str) -> Tuple[bool, str]:
    """Would it leave again at once? Not started from the tier on at which it is shed."""
    def asked() -> Tuple[bool, str]:
        from backend.core import sovereign_state as st
        tier, why = st.fresh_tier()
        if tier is None:
            return True, why
        return st.rung(st.settings(), tier) < st.act_at(st.settings(), judge, "shed_at_tier"), why
    return await asyncio.to_thread(asked)


class Helper:
    """One process's way to one helper. *where* is asked at each start, off the callers' threads."""

    def __init__(self, pace: Pace, *, where: Callable[[], Place], admit: Optional[Admit] = None) -> None:
        self._pace, self._where = pace, where
        self._admit: Admit = admit or (lambda: room_for(pace.terms.judge))
        self._link: Optional[_Link] = None
        self._proc: Any = None
        self._starting: Optional["asyncio.Task[_Link]"] = None
        self._asked: Dict[int, "asyncio.Future[Dict[str, Any]]"] = {}
        self._numbers = itertools.count(1)
        self._guard = threading.Lock()
        self._closing = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._restarts = owned_process.RestartGovernor(
            *(lambda n=n: pace.restart[n] for n in ("base_s", "cap_s", "limit", "window_s")))  # type: ignore[misc]

    # -- for the callers ----------------------------------------------------

    def ask(self, wanted: Dict[str, Any], limit_s: float) -> Dict[str, Any]:
        """The answer, waited for. Never on an event loop: :meth:`ask_async` is for one."""
        return self._put(self._within(wanted, limit_s)).result()

    async def ask_async(self, wanted: Dict[str, Any], limit_s: float) -> Dict[str, Any]:
        return await asyncio.wrap_future(self._put(self._within(wanted, limit_s)))

    def prewarm(self) -> None:
        """Have it up soon. Returns at once; a start that fails is the next caller's to hear."""
        self._put(self._warm())

    def close(self) -> None:
        """Let go of it; one this process started is ended. Who still waits hears Unavailable."""
        with self._guard:
            loop, self._loop = self._loop, None
            if loop is not None:
                asyncio.run_coroutine_threadsafe(self._down(), loop).result()
                loop.call_soon_threadsafe(loop.stop)

    def _put(self, work: Coroutine[Any, Any, Any]) -> "concurrent.futures.Future[Any]":
        with self._guard:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                threading.Thread(target=_turn, args=(self._loop,), name="helper-link", daemon=True).start()
            return asyncio.run_coroutine_threadsafe(work, self._loop)

    # -- one request (everything below runs on the link's thread) -------------

    async def _within(self, wanted: Dict[str, Any], limit_s: float) -> Dict[str, Any]:
        try:
            return await asyncio.wait_for(self._answer(wanted), limit_s)
        except asyncio.TimeoutError:
            raise Unavailable(f"no answer within {limit_s * 1000:g} ms") from None
        except asyncio.CancelledError:
            if self._closing:
                raise Unavailable("it was let go of") from None
            raise

    async def _answer(self, wanted: Dict[str, Any]) -> Dict[str, Any]:
        for last in (False, True):
            try:
                return await self._sent(wanted)
            except _Gone:           # it may have left, idle, as it was asked: a new one is asked once
                if last:
                    raise Unavailable("it left while it was asked") from None
        raise AssertionError("unreachable")

    async def _sent(self, wanted: Dict[str, Any]) -> Dict[str, Any]:
        link = await self._up()
        name = next(self._numbers)
        answer = self._asked[name] = asyncio.get_running_loop().create_future()
        try:
            if not await self._told(link, {**wanted, "type": "ask", "id": name}):
                raise _Gone()
            return await answer
        except asyncio.CancelledError:
            await self._told(link, {"type": "forget", "id": name})
            raise
        finally:
            self._asked.pop(name, None)

    @staticmethod
    async def _told(link: _Link, payload: Dict[str, Any]) -> bool:
        try:
            return await link.send(payload)
        except OSError:
            return False

    def _heard(self, frame: Frame) -> None:
        waiting = self._asked.get(frame.payload.get("id"))  # type: ignore[arg-type]
        if waiting is None or waiting.done():
            return
        if frame.type == "answer":
            waiting.set_result(frame.payload)
        else:
            waiting.set_exception(Unavailable(f"refused: {frame.payload.get('why')}"))

    # -- up and down ----------------------------------------------------------

    async def _warm(self) -> None:
        try:
            await self._up()
        except Unavailable as exc:
            logger.info("[Helper] not up: %s", exc)

    async def _up(self) -> _Link:
        """The link, serving. One start for everyone; it outlives a caller who stops waiting."""
        if self._link is not None and self._link.connected:
            return self._link
        if self._starting is None or self._starting.done():
            self._starting = asyncio.get_running_loop().create_task(self._start())
            self._starting.add_done_callback(lambda t: t.cancelled() or t.exception())   # heard, whoever still waits
        return await asyncio.shield(self._starting)

    async def _start(self) -> _Link:
        await self._leave()
        if not hasattr(socket, "AF_UNIX") or sys.platform == "win32":
            raise Unavailable("no helper programs on this system yet")
        try:
            folder, command = await asyncio.to_thread(self._where)
        except (OSError, StateDirError) as exc:
            raise Unavailable(f"not started: {exc}") from exc
        if await asyncio.to_thread(_someone_serves, folder / hp.SOCKET):
            link = await self._joined(folder, self._pace.terms.handshake_timeout_s)
            if link is not None:
                return link
        await self._may_start()
        await self._launched(folder, command)
        link = await self._joined(folder, self._pace.start_timeout_s)
        if link is None:
            raise Unavailable(f"it was started and does not answer (see {folder / 'helper.log'})")
        self._restarts.came_up()
        return link

    async def _may_start(self) -> None:
        allowed, why = await self._admit()
        looping = self._restarts.crash_looping()
        if not allowed or looping:
            raise Unavailable(f"not started: {looping or why}")
        await asyncio.sleep(self._restarts.delay_s(first=not self._restarts.starts))
        self._restarts.started()

    async def _joined(self, folder: Path, limit_s: float) -> Optional[_Link]:
        """A link to whoever serves the folder, once it has said hello; None when nobody does in time."""
        link = _Link(self._pace, folder)
        greeted: "asyncio.Future[None]" = asyncio.get_running_loop().create_future()
        link.on("*", self._heard)
        link.on("hello", lambda _f: None if greeted.done() else greeted.set_result(None))
        await link.start()
        try:
            await asyncio.wait_for(greeted, limit_s)
        except asyncio.TimeoutError:
            logger.info("[Helper] nobody answers in %s (%s)", folder, link.stats.last_error or "no socket")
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
        await owned_process.stop_process(self._proc, grace_s=2 * self._pace.terms.stop_grace_s)
        self._starting, self._closing = None, False

    # -- the process ------------------------------------------------------------

    async def _launched(self, folder: Path, command: List[str]) -> None:
        """Start one, and wait for its word that it serves. One that finds another serving leaves
        without a word, and the link then finds that other; any other end is said at once."""
        read, write = owned_process.readiness_pipe()
        try:
            self._proc = await asyncio.to_thread(self._spawn, folder, command, write)
        except (OSError, StateDirError) as exc:
            os.close(read)
            raise Unavailable(f"it could not be started: {exc}") from exc
        finally:
            os.close(write)
        if await owned_process.announced(read, self._pace.start_timeout_s):
            return
        await owned_process.exited(self._proc, self._pace.terms.stop_grace_s)
        code = owned_process.exit_code(self._proc)
        if code not in (None, hp.TAKEN):
            raise Unavailable(f"it ended as it started (exit {code}, see {folder / 'helper.log'})")

    @staticmethod
    def _spawn(folder: Path, command: List[str], ready_fd: int) -> Any:
        private_dir(folder)
        with open(folder / "helper.log", "wb") as log:
            return subprocess.Popen([*command, "--ready-fd", str(ready_fd)], cwd=ROOT, env=owned_process.bound_to(),
                                    pass_fds=(ready_fd,), stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.STDOUT, start_new_session=True)


__all__ = ["Helper", "Pace", "Unavailable", "room_for"]
