"""
file_watch - be told when files change (kqueue, inotify), instead of looking at them on a timer.

A follower of a file another process appends to looked at it every second:
a worker-thread hop per look, each taking ``ThreadPoolExecutor``'s
process-global lock -- held by any pool starting a thread, so under load the
event loop waited on it (2026-11-25: 0.62 s, ``voiceprint_ledger._follow``).
The kernel says when a file changes; this asks it.

:class:`FileWatch` watches a set of FILE paths through one kernel notifier
(kqueue on macOS/BSD, inotify on Linux), whose descriptor becomes readable
when one of them may have changed -- an event loop waits on it
(``loop.add_reader``) and costs nothing in between:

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
reads the file. Where the system has neither, :func:`available` is False
and the caller keeps its timed look. Windows is such a system: its notifier
(``ReadDirectoryChangesW``) completes through overlapped I/O, which an event
loop cannot wait on as a readable descriptor.

Both notifiers watch what was OPENED, never a path looked up again later:
kqueue by the descriptor itself; inotify through that descriptor's
``/proc/self/fd`` link (opened ``O_PATH``), which names the opened inode --
so a file replaced between the open and the watch is seen as replaced on
either system.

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
call, and an inotify read takes at most one event a watch, so that bound is
what is watched, never a number chosen here.
"""
from __future__ import annotations

import logging
import os
import select
import stat
import struct
import sys
import threading
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: inotify's ABI (inotify(7)): event masks, flags, and an event's fixed header.
_IN_MODIFY, _IN_ATTRIB, _IN_MOVED_FROM, _IN_MOVED_TO = 0x2, 0x4, 0x40, 0x80
_IN_CREATE, _IN_DELETE, _IN_DELETE_SELF, _IN_MOVE_SELF = 0x100, 0x200, 0x400, 0x800
_IN_IGNORED, _IN_NONBLOCK, _IN_CLOEXEC = 0x8000, 0o4000, 0o2000000
_IN_HEADER = struct.Struct("iIII")                     # wd, mask, cookie, len
_NAME_MAX = 255
#: What a watched file and a watched directory each report: a directory
#: reports its entries (made, removed, renamed), never its files' contents.
_IN_FILE = _IN_MODIFY | _IN_ATTRIB | _IN_DELETE_SELF | _IN_MOVE_SELF
_IN_DIRECTORY = _IN_ATTRIB | _IN_CREATE | _IN_DELETE | _IN_MOVED_FROM | _IN_MOVED_TO | _IN_DELETE_SELF | _IN_MOVE_SELF

_libc: Dict[str, Any] = {}


def _inotify() -> Optional[Any]:
    """libc, where it offers inotify (Linux); else None."""
    if "lib" not in _libc:
        _libc["lib"] = None
        if sys.platform.startswith("linux"):
            import ctypes
            lib = ctypes.CDLL(None, use_errno=True)
            if hasattr(lib, "inotify_init1"):
                _libc["lib"] = lib
    return _libc["lib"]


def _kind() -> Optional[str]:
    if hasattr(select, "kqueue"):
        return "kqueue"
    return "inotify" if _inotify() is not None else None


def available() -> bool:
    """Does this system tell processes when files change (kqueue, inotify)?"""
    return _kind() is not None


def _open_for_events(path: Path) -> Optional[int]:
    """A descriptor to watch *path* by, or None when it is gone: O_EVTONLY
    where the system has it (a watch never keeps a volume from unmounting),
    else O_PATH (a reference to the inode, opened for nothing), else read."""
    flags = getattr(os, "O_EVTONLY", getattr(os, "O_PATH", os.O_RDONLY))
    try:
        return os.open(str(path), flags)
    except OSError:
        return None


def _nearest_existing(path: Path) -> Path:
    for candidate in (path, *path.parents):
        if candidate.exists():
            return candidate
    return Path(path.anchor or "/")


class _Kqueue:
    """kqueue: a watch IS its descriptor; closing the descriptor ends it."""

    def __init__(self) -> None:
        self._kq = select.kqueue()

    def fileno(self) -> int:
        return self._kq.fileno()

    def add(self, fd: int) -> Optional[int]:
        """Watch what *fd* names; its handle, or None (*fd* closed) when refused."""
        fflags = (select.KQ_NOTE_WRITE | select.KQ_NOTE_EXTEND | select.KQ_NOTE_ATTRIB
                  | select.KQ_NOTE_DELETE | select.KQ_NOTE_RENAME | select.KQ_NOTE_REVOKE)
        event = select.kevent(fd, filter=select.KQ_FILTER_VNODE, flags=select.KQ_EV_ADD | select.KQ_EV_CLEAR,
                              fflags=fflags)
        try:
            self._kq.control([event], 0, 0)
        except OSError as exc:
            os.close(fd)
            logger.debug("[FileWatch] fd %d cannot be watched: %s", fd, exc)
            return None
        return fd

    def remove(self, handle: int) -> None:
        try:
            os.close(handle)                                    # closing a descriptor ends its kevents
        except OSError:
            pass

    def take(self, watches: int) -> bool:
        """The pending events, without waiting: one call, at most one event a
        watch (a kqueue reports each watch at most once per call)."""
        return bool(self._kq.control(None, max(1, watches), 0))

    def close(self) -> None:
        self._kq.close()


class _Inotify:
    """inotify: a watch is a number (wd) on one descriptor. Two paths that
    are one inode share a wd, so a wd is let go when its last path is."""

    def __init__(self) -> None:
        self._lib = _inotify()
        fd = self._lib.inotify_init1(_IN_NONBLOCK | _IN_CLOEXEC)
        if fd < 0:
            import ctypes
            raise OSError(ctypes.get_errno(), "inotify_init1")
        self._fd = fd
        self._users: Dict[int, int] = {}                        # wd -> paths watched by it

    def fileno(self) -> int:
        return self._fd

    def add(self, fd: int) -> Optional[int]:
        """Watch the inode *fd* names (through its ``/proc/self/fd`` link,
        never its path again); *fd* is closed either way."""
        try:
            mask = _IN_DIRECTORY if stat.S_ISDIR(os.fstat(fd).st_mode) else _IN_FILE
            wd = self._lib.inotify_add_watch(self._fd, os.fsencode(f"/proc/self/fd/{fd}"), mask)
        finally:
            os.close(fd)
        if wd < 0:
            logger.debug("[FileWatch] inotify refused a watch (errno %d)", __import__("ctypes").get_errno())
            return None
        self._users[wd] = self._users.get(wd, 0) + 1
        return wd

    def remove(self, handle: int) -> None:
        left = self._users.get(handle, 0) - 1
        if left > 0:
            self._users[handle] = left
            return
        self._users.pop(handle, None)
        self._lib.inotify_rm_watch(self._fd, handle)            # gone already (deleted): harmless

    def take(self, watches: int) -> bool:
        """The pending events, without waiting: ONE read, of at most one
        event (header and longest name) a watch. A watch's own removal
        (IN_IGNORED) is not a change."""
        try:
            data = os.read(self._fd, max(1, watches) * (_IN_HEADER.size + _NAME_MAX + 1))
        except BlockingIOError:
            return False
        at, changed = 0, False
        while at + _IN_HEADER.size <= len(data):
            _wd, mask, _cookie, size = _IN_HEADER.unpack_from(data, at)
            changed = changed or not mask & _IN_IGNORED
            at += _IN_HEADER.size + size
        return changed

    def close(self) -> None:
        os.close(self._fd)


class FileWatch:
    """Watch *paths* (files) through one kernel notifier. Close it when done."""

    def __init__(self, paths: Iterable[Path]) -> None:
        kind = _kind()
        if kind is None:
            raise RuntimeError("this system has no kqueue or inotify: no file can be watched")
        self.paths: Tuple[Path, ...] = tuple(Path(p) for p in paths)
        self._notifier = _Kqueue() if kind == "kqueue" else _Inotify()
        self._watched: Dict[Path, Tuple[int, Tuple[int, int]]] = {}    # path -> (its watch, its identity)
        self._closed = False
        # drain, set_paths and close may run on different threads (each off
        # the loop): one at a time, so a descriptor is never re-armed while
        # it is being closed.
        self._lock = threading.Lock()
        self._arm()

    # -- the descriptor an event loop waits on --------------------------------------------

    def fileno(self) -> int:
        return self._notifier.fileno()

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
        for path, (_handle, identity) in list(self._watched.items()):
            if wanted.get(path) != identity:                    # gone, replaced, or no longer wanted
                self._unwatch(path)
        for path, identity in wanted.items():
            if path in self._watched or identity is None:
                continue
            fd = _open_for_events(path)
            handle = None if fd is None else self._notifier.add(fd)
            if handle is not None:
                self._watched[path] = (handle, identity)

    def _unwatch(self, path: Path) -> None:
        held = self._watched.pop(path, None)
        if held is not None:
            self._notifier.remove(held[0])

    def drain(self) -> bool:
        """Take the pending events (without waiting) and re-arm. True when
        any watched path may have changed. Filesystem work: call it off the
        event loop. Bounded: one ``kevent`` call for at most one event per
        watch (each watch reports at most once per call), however fast a
        watched file is being written."""
        with self._lock:
            if self._closed:
                return False
            changed = self._notifier.take(len(self._watched))
            if changed:
                self._arm()
            return changed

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
        return sorted(self._watched)

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for path in list(self._watched):
                self._unwatch(path)
            self._notifier.close()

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
    (no kqueue or inotify). The watch is opened, drained and closed off the loop."""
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
    exactly that). Where this system cannot say (no kqueue or inotify) it yields once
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
