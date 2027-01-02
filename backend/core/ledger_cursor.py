"""
ledger_cursor - read only what was appended to an append-only ledger since the last read.

A sense read its whole ledger again on every pass. North Star 5.1
(event-driven senses): "It reads only new bytes through a persisted
byte-offset and inode cursor, which survives log rotation."

:class:`Kept` is a reader's own memory of a ledger of JSON lines: one file,
or a ring of them (``turn_trace.append_ring``: the older file, then the live
one). For each file it holds how far it read (a byte offset: the end of the
last whole line) and the records of the lines before it, under the file's
IDENTITY (``st_dev`` and ``st_ino`` of the open file; on Windows the volume
and the file's index), never its name. So:

* **appended** -- only the bytes past the offset are read;
* **a last line without its newline** is left for the next read (its writer
  is not done with it);
* **rotated** -- the live file became the older one: the same identity under
  another name, read on from where it was left; the new live file is read
  whole;
* **truncated or replaced** -- shorter than the offset, another identity, or
  the last line read no longer ends where it ended (a file written again in
  place keeps its identity): read whole again;
* **gone** -- no records, and nothing is held for it.

What a read returns is what reading every file whole returns (the ring's own
reader, ``turn_trace.ring_records``), but for that unfinished last line.

IN MEMORY, NOT ON DISK. What is held is the records of the files as they are
now -- bounded by the ledger's own bound (a ring never holds more than twice
its ``most_bytes``) -- and it goes with the process: the first read after a
start reads whole. A sense that clusters over the whole kept history needs
every record on every pass, so an offset kept on disk without the records
would lose them.

Blocking (file reads): call it off the event loop. Standard library only.
Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO, Callable, Dict, List, Optional, Sequence, Tuple

#: A file, whatever its name: the volume it is on and its index there.
Identity = Tuple[int, int]

_NOTHING_READ = hashlib.sha256(b"").digest()


def json_object(line: bytes) -> Optional[Dict[str, Any]]:
    """The JSON object *line* holds; None for a line that is not one (it is
    skipped, as the ring's own reader skips it)."""
    try:
        found = json.loads(line.decode("utf-8"))
    except ValueError:
        return None
    return found if isinstance(found, dict) else None


@dataclass
class _Held:
    """One file as it was last read."""

    #: Bytes read: the end of the last whole line.
    offset: int = 0
    #: Where that line began, and its digest (the line itself is not held).
    last_at: int = 0
    last: bytes = _NOTHING_READ
    records: List[Any] = field(default_factory=list)

    def still(self, fh: BinaryIO, size: int) -> bool:
        """Is *fh*, *size* bytes long, the file this was read from: no
        shorter, and the last line read still ending where it ended?"""
        if size < self.offset:
            return False
        fh.seek(self.last_at)
        return hashlib.sha256(fh.read(self.offset - self.last_at)).digest() == self.last

    def take(self, fh: BinaryIO, shape: Callable[[Dict[str, Any]], Any]) -> int:
        """Read on from the offset and keep the record of each whole line
        appended; a last line without its newline is left. The bytes read.
        What *shape* raises is raised before anything held has changed."""
        fh.seek(self.offset)
        data = fh.read()
        whole = data[:data.rfind(b"\n") + 1]
        if whole:
            lines = whole.split(b"\n")[:-1]
            found = [shape(read) for read in map(json_object, lines) if read is not None]
            self.last_at = self.offset + len(whole) - len(lines[-1]) - 1
            self.last = hashlib.sha256(lines[-1] + b"\n").digest()
            self.offset += len(whole)
            self.records.extend(found)
        return len(data)


class Kept:
    """A reader's memory of a ledger's files (module docstring). *shape*: what
    is kept of each line's JSON object (all of it when none is given). One
    lock: a read BLOCKS."""

    def __init__(self, shape: Optional[Callable[[Dict[str, Any]], Any]] = None) -> None:
        self._shape: Callable[[Dict[str, Any]], Any] = shape if shape is not None else (lambda read: read)
        self._lock = threading.Lock()
        self._held: Dict[Identity, _Held] = {}
        #: Bytes the last read took from disk past the offsets (a file read whole: all of it).
        self.bytes_read = 0

    def records(self, parts: Sequence[Any]) -> List[Any]:
        """The records of *parts* (the ledger's files, oldest first), in
        order: the ones held, never copies -- a reader does not change them.
        A file that is not there has none. Raises only what *shape* raises."""
        with self._lock:
            now: Dict[Identity, _Held] = {}
            out: List[Any] = []
            self.bytes_read = 0
            for part in parts:
                found = self._read_on(Path(str(part)))
                if found is not None:
                    now[found[0]] = found[1]
                    out.extend(found[1].records)
            self._held = now                              # a file that is no part any more is forgotten
            return out

    def _read_on(self, path: Path) -> Optional[Tuple[Identity, _Held]]:
        """The file at *path*, read on from where it was left -- or whole,
        when it is new here or not the file that was read (module
        docstring). None when it cannot be opened."""
        try:
            with open(path, "rb") as fh:
                at = os.fstat(fh.fileno())
                identity = (at.st_dev, at.st_ino)
                held = self._held.get(identity)
                if held is None or not held.still(fh, at.st_size):
                    held = _Held()
                self.bytes_read += held.take(fh, self._shape)
        except OSError:
            return None
        return identity, held


__all__ = ["Identity", "Kept", "json_object"]
