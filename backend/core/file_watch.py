"""
file_watch - be told when files change (kqueue), instead of looking at them on a timer.

A follower of a file another process appends to looked at it every second:
a worker-thread hop per look, each taking ``ThreadPoolExecutor``'s
process-global lock -- held by any pool starting a thread, so under load the
event loop waited on it (2026-11-25: 0.62 s, ``voiceprint_ledger._follow``).
The kernel says when a file changes; this asks it.

:class:`FileWatch` watches a set of FILE paths through one kqueue, whose
descriptor becomes readable when one of them may have changed -- an event
loop waits on it (``loop.add_reader``) and costs nothing in between:

* each file that exists is watched itself (written, extended, attributes,
  deleted, renamed, revoked);
* each file's directory -- or, while that is missing, its nearest existing
  ancestor -- is watched too, so a file that does not exist yet, or is
  replaced (written elsewhere and renamed over it), is seen when it appears;
* :meth:`FileWatch.drain` takes the pending events and re-arms: a deleted or
  replaced file is watched again by its new identity, a directory that
  appeared is watched in place of its ancestor.
* what to watch is looked at again after the watches are placed, until a look
  finds nothing new: a file or directory that appears, or is replaced, between
  the look and the watch is not left unwatched.

A change is a PROMPT to look, never evidence of what changed: the caller
reads the file. Where the system has no kqueue, :func:`available` is False
and the caller keeps its timed look.

NOTHING HERE RUNS ON THE EVENT LOOP BUT A WAKE-UP (2026-12-02). The loop
froze 12.16 s at 19:08:17 with its thread inside :func:`changed` / :func:`follow`'s
reader callback, in :meth:`FileWatch.drain`: the callback took the events AND
re-armed on the loop, and re-arming is filesystem work -- ``exists``, ``stat``
and ``open`` of every watched file and of each one's directory or ancestors --
done while the Mac paged at ~950 pages/s, where any of them can block. And
taking the events looped until the queue was empty, which a file written
faster than it is drained never is. Now the reader callback only resolves a
future; :meth:`FileWatch.drain` runs off the loop (``async_offload``, as
``code_drift`` already drove it) and takes the pending events in ONE call
bounded by what is watched: a kqueue reports each watch at most once per
call, so that bound is exact, never a number chosen here.
"""
from __future__ import annotations

import logging
import os
import select
import threading
from pathlib import Path
from typing import AsyncIterator, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)


def available() -> bool:
    """Does this system tell processes when files change (kqueue)?"""
    return hasattr(select, "kqueue")


def _open_for_events(path: Path) -> Optional[int]:
    """A descriptor to watch *path* by (O_EVTONLY where the system has it: a
    watch never keeps a volume from unmounting), or None when it is gone."""
    flags = getattr(os, "O_EVTONLY", os.O_RDONLY)
    try:
        return os.open(str(path), flags)
    except OSError:
        return None


def _nearest_existing(path: Path) -> Path:
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return Path(path.anchor or "/")


class FileWatch:
    """Watch *paths* (files) through one kqueue. Close it when done."""

    def __init__(self, paths: Iterable[Path]) -> None:
        if not available():
            raise RuntimeError("this system has no kqueue: no file can be watched")
        self.paths: Tuple[Path, ...] = tuple(Path(p) for p in paths)
        self._kq = select.kqueue()
        self._watched: Dict[int, Tuple[Path, Tuple[int, int]]] = {}    # fd -> (path, its identity)
        self._closed = False
        # drain, set_paths and close may run on different threads (each off
        # the loop): one at a time, so a descriptor is never re-armed while
        # it is being closed.
        self._lock = threading.Lock()
        self._arm()

    # -- the descriptor an event loop waits on --------------------------------------------

    def fileno(self) -> int:
        return self._kq.fileno()

    # -- watching --------------------------------------------------------------------------

    def _wanted(self) -> List[Path]:
        """Every path to watch now: each file that exists, and each file's
        directory or its nearest existing ancestor."""
        wanted: List[Path] = []
        for path in self.paths:
            if path.exists():
                wanted.append(path)
            wanted.append(_nearest_existing(path.parent))
        return list(dict.fromkeys(wanted))

    @staticmethod
    def _identity(path: Path) -> Optional[Tuple[int, int]]:
        try:
            st = path.stat()
        except OSError:
            return None
        return st.st_dev, st.st_ino

    def _wanted_now(self) -> Dict[Path, Optional[Tuple[int, int]]]:
        return {p: self._identity(p) for p in self._wanted()}

    def _arm(self) -> None:
        """Watch what is wanted now, by its current identity; let go of the
        rest. What is wanted is looked at AGAIN once the watches are placed,
        and they are placed again until a look finds nothing new. Between a
        look and its watch nothing tells of a change (2026-12-12: a directory
        made 110 us before its ancestor's watch was placed left that watch
        on the ancestor for good, where nothing written inside the directory
        shows; a file that appears or is replaced in that gap is missed the
        same way). It ends at the first look the filesystem held still for."""
        wanted = self._wanted_now()
        while True:
            self._place(wanted)
            seen = self._wanted_now()
            if seen == wanted:
                return
            wanted = seen

    def _place(self, wanted: Dict[Path, Optional[Tuple[int, int]]]) -> None:
        """Hold a watch on each of *wanted* by the identity it was seen with; let go of the rest."""
        for fd, (path, identity) in list(self._watched.items()):
            if wanted.get(path) != identity:                    # gone, replaced, or no longer wanted
                self._unwatch(fd)
        held = {path for path, _identity in self._watched.values()}
        for path, identity in wanted.items():
            if path in held or identity is None:
                continue
            fd = _open_for_events(path)
            if fd is None:
                continue
            fflags = (select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND | select.KQ_NOTE_ATTRIB
                      | select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME | select.KQ_NOTE_REVOKE)
            event = select.kevent(fd, filter=select.KQ_FILTER_VNODE,
                                  flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR, fflags=fflags)
            try:
                self._kq.control([event], 0, 0)
            except OSError as exc:
                os.close(fd)
                logger.debug("[FileWatch] %s cannot be watched: %s", path, exc)
                continue
            self._watched[fd] = (path, identity)

    def _unwatch(self, fd: int) -> None:
        self._watched.pop(fd, None)
        try:
            os.close(fd)                                        # closing a descriptor ends its kevents
        except OSError:
            pass

    def drain(self) -> bool:
        """Take the pending events (without waiting) and re-arm. True when
        any watched path may have changed. Filesystem work: call it off the
        event loop. Bounded: one ``kevent`` call for at most one event per
        watch (each watch reports at most once per call), however fast a
        watched file is being written."""
        with self._lock:
            if self._closed:
                return False
            events = self._kq.control(None, max(1, len(self._watched)), 0)
            if events:
                self._arm()
            return bool(events)

    def set_paths(self, paths: Iterable[Path]) -> None:
        """Watch these paths from now on (re-armed at once): for a follower
        whose set of files changes -- an inbox's batches still awaited."""
        with self._lock:
            if self._closed:
                return
            self.paths = tuple(Path(p) for p in paths)
            self._arm()

    def watched(self) -> List[Path]:
        """What is watched now (for diagnostics and tests)."""
        return sorted({path for path, _identity in self._watched.values()})

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for fd in list(self._watched):
                self._unwatch(fd)
            self._kq.close()

    def __enter__(self) -> "FileWatch":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


__all__ = ["FileWatch", "available", "changed", "close_off_loop", "follow", "wait_readable"]


async def _readable(watch: FileWatch) -> None:
    """Until *watch*'s descriptor is readable. The loop runs nothing of the
    watch's but this wake-up: the reader is removed as soon as it fires (a
    readable kqueue would otherwise call back on every pass of the loop until
    its events are taken off the loop)."""
    import asyncio
    loop = asyncio.get_running_loop()
    woken: "asyncio.Future[None]" = loop.create_future()

    def wake() -> None:
        if not woken.done():
            woken.set_result(None)
    loop.add_reader(watch.fileno(), wake)
    try:
        await woken
    finally:
        loop.remove_reader(watch.fileno())


async def _close(watch: FileWatch) -> None:
    """Close *watch* off the loop (it waits for a drain in progress), and
    finish closing it even if the caller is cancelled meanwhile."""
    import asyncio
    from backend.core.async_offload import call_off_loop
    await asyncio.shield(call_off_loop(watch.close))


#: For a caller that keeps ONE watch while what it watches changes
#: (:meth:`FileWatch.set_paths` keeps every unchanged watch and its queued
#: events): wait for it to be readable, and close it, as ``follow`` does.
wait_readable = _readable
close_off_loop = _close


async def changed(paths: Iterable[Path]) -> bool:
    """Wait until one of *paths* may have changed (a prompt to look, never
    evidence of what changed). False at once when this system cannot say
    (no kqueue). The watch is opened, drained and closed off the loop."""
    from backend.core.async_offload import call_off_loop
    if not available():
        return False
    watch = await call_off_loop(FileWatch, list(paths))
    try:
        while True:
            await _readable(watch)
            if await call_off_loop(watch.drain):
                return True
    finally:
        await _close(watch)


async def follow(paths: Iterable[Path]) -> "AsyncIterator[bool]":
    """Yield once at once, then once after each change of *paths* -- for a
    caller that LOOKS at each yield. The watch is armed BEFORE the first
    yield and stays armed between yields (its events queue in the kernel
    while the caller looks), so a change made while the caller looks wakes
    the next wait at once: nothing between a look and the next wait is ever
    missed (opening a fresh watch per wait, as :func:`changed` does, misses
    exactly that). Where this system cannot say (no kqueue) it yields once
    and ends: the caller then knows it is not watched. The watch is opened,
    drained and closed off the loop; closed when the caller stops."""
    from backend.core.async_offload import call_off_loop
    if not available():
        yield True
        return
    watch = await call_off_loop(FileWatch, list(paths))
    try:
        yield True
        while True:
            await _readable(watch)
            if await call_off_loop(watch.drain):
                yield True
    finally:
        await _close(watch)
