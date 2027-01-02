"""pauses -- what stopped JARVIS's programs, read from the files they write themselves.

No second meter: the freezes of an event loop (``core.stall_lengths``) and the long garbage collections
(``core.gc_timing``) are measured where they happen. The recorder follows both files and sets what is new beside the
memory of the same moment.
"""
from __future__ import annotations

import json
import math
import os
from typing import Any, Dict, List, Mapping, Optional, Tuple

#: What a pause is called here -> the ``kind`` of its rows in the file of that name.
KINDS = {"stall": "stall", "collection": "pause"}


class Tail:
    """The rows added to *path* since the last look (the first: since this was made), also across the moment its
    writer moves it aside (``<path>.1``) and begins a new one. The file is never held open."""

    def __init__(self, path: str) -> None:
        self._path = path
        self._file, self._at = self._now(path)

    @staticmethod
    def _now(path: str) -> Tuple[Optional[int], int]:
        try:
            found = os.stat(path)
        except OSError:
            return None, 0
        return found.st_ino, found.st_size

    def read(self) -> List[Dict[str, Any]]:
        file, size = self._now(self._path)
        rows: List[Dict[str, Any]] = []
        if file != self._file:
            if self._file is not None and self._now(self._path + ".1")[0] == self._file:
                rows = self._from(self._path + ".1")
            self._file, self._at = file, 0
        elif size < self._at:
            self._at = 0                                   # cut short: what is there is new
        return rows + (self._from(self._path) if size > self._at else [])

    def _from(self, path: str) -> List[Dict[str, Any]]:
        with open(path, "rb") as source:
            source.seek(self._at)
            data = source.read()
        whole = data[:data.rfind(b"\n") + 1]               # a line still being written waits for the next look
        self._at += len(whole)
        return [row for row in map(_row, whole.splitlines()) if row]


def _row(text: bytes) -> Dict[str, Any]:
    try:
        found = json.loads(text)
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def _number(value: Any) -> bool:
    return not isinstance(value, bool) and isinstance(value, (int, float)) and 0 <= value < math.inf


class Pauses:
    def __init__(self, files: Mapping[str, str]) -> None:
        self._tails = {what: Tail(files[what]) for what in KINDS if what in files}

    def read(self, roles: Mapping[int, str]) -> List[Dict[str, Any]]:
        """What is new of the processes in *roles* (pid -> role), no other's."""
        if set(self._tails) != set(KINDS):
            raise LookupError("the recorder was not told where freezes and collections are written")
        return [{"pid": row["pid"], "role": roles[row["pid"]], "what": what, "t": row["t"], "ms": row["ms"]}
                for what, tail in self._tails.items() for row in tail.read()
                if row.get("kind") == KINDS[what] and row.get("pid") in roles
                and _number(row.get("t")) and _number(row.get("ms"))]
