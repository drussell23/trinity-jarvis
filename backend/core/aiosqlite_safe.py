"""
aiosqlite_safe - an aiosqlite connection that cannot outlive a failed or
cancelled open.

WHY
---
An ``aiosqlite.Connection`` runs on its own NON-daemon thread (by design: a
write is never cut), and that thread loops until the connection says it has
stopped. In aiosqlite 0.19 (``Connection._connect``) only ``Exception``
resets that state; a cancellation -- ``CancelledError``, a ``BaseException``
since Python 3.8 -- does not, so an open cancelled part-way leaves the thread
polling forever, with nothing holding the connection to close it
(omnilib/aiosqlite#259, open upstream). The interpreter then waits for that
thread at exit, indefinitely (2026-11-19: every run of
tests/voice/test_asr_context.py, through the learning database's start being
cancelled when its event loop ended). The same is true of a connection that
opened but whose set-up after the open failed or was cancelled.

WHAT
----
* :func:`connect` -- ``aiosqlite.connect``, awaited or with ``async with``,
  that keeps the connection object from before it is awaited: on any
  failure or cancellation of the open, or of the close at the end of an
  ``async with``, its thread is ended before the error goes on. Every
  aiosqlite connection in the codebase is opened through it.
* ``connect(..., ready=set_up)`` -- the set-up a connection needs before
  anyone may use it (its PRAGMAs, its row factory) is part of the open: the
  caller is handed the connection only once ``await set_up(conn)`` has
  finished, and a set-up that fails or is cancelled closes it. Kept by hand
  at each caller this was a ``try``/``except BaseException`` one caller had
  and another did not: the oracle's store opened a corrupt file (sqlite
  opens anything), failed on its first PRAGMA with the connection still in
  a local variable, and left the thread running -- every process that met a
  corrupt oracle database then hung at exit (found 2026-11-22: a test run
  that printed its results and never ended).
* :func:`end` -- end a connection's thread whatever state it is in, without
  an event loop: aiosqlite's own ``stop()`` where the installed version has
  one (0.22.1+), else the state its thread loop exits on.
* :func:`close_quietly` -- close a connection that opened (shielded, so a
  close during a cancellation still finishes), ending its thread if the close
  itself cannot. NEVER raises.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger("JARVIS.AiosqliteSafe")


def end(conn: Any) -> None:
    """Let *conn*'s thread finish: what is queued runs, then it exits. Needs
    no event loop; idempotent; NEVER raises."""
    try:
        stop = getattr(conn, "stop", None)
        if callable(stop):
            stop()
            return
        if hasattr(conn, "_running"):     # aiosqlite <= 0.21: the flag its run() loop exits on
            conn._running = False
    except Exception as exc:  # noqa: BLE001 -- ending is best effort; nothing better is reachable
        logger.debug("[AiosqliteSafe] could not end a connection's thread: %s", exc)


async def close_quietly(conn: Any) -> None:
    """Close *conn* if it opened, else end its thread. Shielded; NEVER raises."""
    if conn is None:
        return
    try:
        if getattr(conn, "_connection", None) is not None:
            await asyncio.shield(conn.close())
            return
    except BaseException as exc:  # noqa: BLE001
        logger.debug("[AiosqliteSafe] close failed, ending the thread: %s", exc)
    end(conn)


class _Opening:
    """What :func:`connect` returns: like ``aiosqlite.connect(...)``, both
    awaitable (the open connection) and an async context manager (open on
    entry, closed on exit) -- so a call site changes only its module.

    Both opens go through the same guard. On exit the close is shielded,
    and the thread ended when the close is itself cancelled or fails
    (aiosqlite's own ``__aexit__`` only awaits ``close()``, so a cancellation
    there was the same leak). ``aiosqlite.connect`` is looked up when called:
    a caller (or a harness) that patched it is honoured."""

    __slots__ = ("_database", "_args", "_kwargs", "_ready", "_conn")

    def __init__(self, database: Any, args: Any, kwargs: Any,
                 ready: Optional[Callable[[Any], Awaitable[Any]]] = None) -> None:
        self._database, self._args, self._kwargs, self._ready, self._conn = database, args, kwargs, ready, None

    async def _open(self) -> Any:
        import aiosqlite

        conn = aiosqlite.connect(self._database, *self._args, **self._kwargs)
        try:
            opened = await conn
            if self._ready is not None:
                await self._ready(opened)      # not the caller's until it is ready
            self._conn = opened
            return opened
        except BaseException:
            await close_quietly(conn)          # closed if it opened, else its thread ended
            raise

    def __await__(self):
        return self._open().__await__()

    async def __aenter__(self) -> Any:
        return await self._open()

    async def __aexit__(self, *_exc: Any) -> None:
        conn, self._conn = self._conn, None
        if conn is None:
            return
        try:
            await asyncio.shield(conn.close())
        except BaseException:
            end(conn)              # the close did not finish: its thread still must
            raise


def connect(database: Any, *args: Any, ready: Optional[Callable[[Any], Awaitable[Any]]] = None,
            **kwargs: Any) -> _Opening:
    """``aiosqlite.connect(database, *args, **kwargs)`` -- awaited or used with
    ``async with`` -- except that an open that fails or is cancelled, or a
    close that is, leaves no thread behind.

    *ready* is the connection's set-up (``async def set_up(conn)``), run as
    part of the open: the connection is handed over only once it has
    finished, and closed if it fails or is cancelled."""
    return _Opening(database, args, kwargs, ready)


__all__ = ["close_quietly", "connect", "end"]
