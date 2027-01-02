"""Asking the code map: what is defined where, who calls it, what a change reaches.

Every question is always answered. By the map's own program when it is there, else by
a plain search of the files (``plain``), and :attr:`Found.by` says which. No part of
the map is kept here. Nothing here raises for want of the map.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from backend.core.code_map import plain
from backend.core.code_map.policy import Policy, current
from backend.core.helper_link import Helper, Pace, Place, Unavailable

logger = logging.getLogger("JARVIS.CodeMap")
MAP, TEXT = "map", "text"


@dataclass(frozen=True)
class Found:
    rows: List[Dict[str, Any]]
    cut: bool                   # there is more than this
    by: str                     # MAP, or TEXT: a search of words, which knows less
    behind: bool = False        # files changed and are still being read


def place(root: Path) -> Place:
    """Where the program for the repository at *root* lives, and the command that starts it."""
    from backend.core import state_dirs

    name, dirs = hashlib.sha256(str(root).encode("utf-8", "surrogatepass")).hexdigest()[:12], state_dirs.get()
    folder, db = dirs.runtime_dir / "code_map" / name, dirs.ensure("cache", "code_map", name) / "code_map.db"
    return folder, [sys.executable, "-m", "backend.core.code_map.service", "--dir", str(folder), "--db", str(db),
                    "--root", str(root)]


class CodeMap:
    """One process's way to the map of one repository."""

    def __init__(self, root: Path, policy: Optional[Policy], helper: Optional[Helper] = None) -> None:
        self._root, self._policy = root, policy
        if helper is None and policy is not None:
            helper = Helper(Pace(policy.link, policy.restart, policy.numbers["start_timeout_s"], policy.terms),
                            where=lambda: place(root))
        self._helper = helper

    async def find_symbols(self, names: Sequence[str], limit: Optional[int] = None) -> Found:
        """Definitions with one of *names* as their full name or its last part."""
        return await self._asked("find_symbols", {"names": list(names)}, limit)

    async def callers_of(self, name: str, limit: Optional[int] = None) -> Found:
        return await self._asked("callers_of", {"name": name}, limit)

    async def callees_of(self, name: str, limit: Optional[int] = None) -> Found:
        return await self._asked("callees_of", {"name": name}, limit)

    async def search(self, words: str, limit: Optional[int] = None) -> Found:
        """Definitions whose name or first doc line has every one of *words*."""
        return await self._asked("search", {"words": words}, limit)

    async def impact_radius(self, paths: Sequence[str], max_hops: int, limit: Optional[int] = None) -> Found:
        """The files a change to *paths* reaches, nearest first."""
        return await self._asked("impact_radius", {"paths": list(paths), "max_hops": max_hops}, limit)

    async def changed(self) -> None:
        """Files were changed: have them read again. Lost when the program is not there: it reads at each start."""
        await self._from_map({"question": "refresh"})

    def prewarm(self) -> None:
        if self._helper is not None:
            self._helper.prewarm()

    def close(self) -> None:
        if self._helper is not None:
            self._helper.close()

    async def _asked(self, question: str, asked: Dict[str, Any], limit: Optional[int]) -> Found:
        if not all(asked.values()):
            return Found([], False, MAP)        # nothing was asked
        answer = await self._from_map({"question": question, **asked, "limit": limit})
        if answer is not None:
            return Found(answer["rows"], answer["cut"], MAP, answer["behind"])
        most = self._policy.counts["max_nodes_per_query"] if self._policy is not None else plain.MOST
        found = await asyncio.to_thread(getattr(plain, question), self._root, *asked.values(), min(limit or most, most))
        return Found(found.rows, found.cut, TEXT)

    async def _from_map(self, wanted: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        if self._helper is None:
            return None
        assert self._policy is not None             # a helper is only made from one
        try:
            return await self._helper.ask_async(wanted, self._policy.numbers["query_timeout_ms"] / 1000)
        except Unavailable as exc:
            logger.info("[CodeMap] the files are searched instead: %s", exc)
            return None


_guard = threading.Lock()
_maps: Dict[Path, CodeMap] = {}


def code_map(root: Path) -> CodeMap:
    """This process's map of the repository at *root*. Cheap: nothing is started until it is asked."""
    top = Path(root).resolve()
    with _guard:
        if top not in _maps:
            _maps[top] = CodeMap(top, current())
        return _maps[top]


__all__ = ["CodeMap", "Found", "MAP", "TEXT", "code_map"]
