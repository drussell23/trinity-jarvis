"""processes -- which running processes are JARVIS's, kept up to date cheaply.

A process is described once (parent, start time, arguments) when first seen;
each refresh after that only lists ids and describes the new ones (another
user's process, which cannot be described, is not asked about again). A tracked
id is checked against its start time every refresh, so a reused id is never
mistaken for the process that had it.

A process is JARVIS's when a ``roles`` pattern matches its command line, or
when it descends from one that does (named ``<role>/<what it runs>``). The
parent is kept as it was when the process was first seen: a child whose
parent died keeps its role, which is what the post-mortem tail needs.
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, Iterable, List, Mapping, NamedTuple, Optional, Set, Tuple

SAMPLER = "sampler"


class Proc(NamedTuple):
    pid: int
    ppid: int
    started_us: int
    name: str
    command: str


def child_name(args: List[str], comm: str) -> str:
    """What a process runs, without its arguments' contents: a Python
    process by its module or script, anything else by its executable."""
    if not args:
        return comm or "?"
    name = os.path.basename(args[0]) or comm or "?"
    if name.lower().startswith("python"):
        for at, arg in enumerate(args[1:], start=1):
            if arg == "-m" and at + 1 < len(args):
                return args[at + 1]
            if arg.endswith(".py"):
                return os.path.basename(arg)
    return name


class Table:
    """The processes looked at, described once each (module docstring).

    ``scan`` lists every process. ``tree`` asks only for the children of
    *root* (the kernel), of the JARVIS processes already known, and of their
    children: no other process is ever named, described or read."""

    def __init__(self, backend: Any, discovery: str = "scan", root: Optional[int] = None) -> None:
        self._backend, self._discovery, self._root = backend, discovery, root
        self.known: Dict[int, Proc] = {}
        self.added: List[int] = []
        self.unreadable: Set[int] = set()

    def _describe(self, pid: int) -> Optional[Proc]:
        found = self._backend.info(pid)
        if found is None:
            return None
        args = self._backend.argv(pid) or []
        return Proc(pid, found.ppid, found.started_us, child_name(args, found.comm),
                    " ".join(args) or found.comm)

    def refresh(self, tracked: Iterable[int] = ()) -> Dict[int, Proc]:
        """Bring the table up to date; :attr:`added` names the processes new to it."""
        tracked = list(tracked)
        live = self._tree(tracked) if self._discovery == "tree" else set(self._backend.all_pids())
        for pid in [pid for pid in self.known if pid not in live]:
            del self.known[pid]
        self.unreadable.intersection_update(live)
        for pid in tracked:
            self._recheck(pid)
        self.added = []
        for pid in live.difference(self.known, self.unreadable):
            proc = self._describe(pid)
            if proc is None:
                self.unreadable.add(pid)        # another user's: not asked again while it runs
                continue
            self.known[pid] = proc
            self.added.append(pid)
        return self.known

    def _tree(self, tracked: List[int]) -> Set[int]:
        """The root, the tracked processes, and every descendant of them."""
        found: Set[int] = set()
        todo = [pid for pid in [self._root, *tracked] if pid is not None]
        while todo:
            pid = todo.pop()
            if pid not in found:
                found.add(pid)
                todo.extend(self._backend.child_pids(pid))
        return found

    def _recheck(self, pid: int) -> None:
        """Forget *pid* when the process now holding it is not the one described."""
        kept = self.known.get(pid)
        if kept is None:
            return
        now = self._backend.info(pid)
        if now is None or now.started_us != kept.started_us:
            del self.known[pid]


class Roles:
    """Which processes are JARVIS's (module docstring). Each process is
    judged once, when first seen, and remembered by (pid, start time)."""

    def __init__(self, patterns: Mapping[str, str]) -> None:
        self._patterns = [(name, re.compile(text)) for name, text in patterns.items()]
        self._judged: Dict[Tuple[int, int], str] = {}
        self._members: Dict[int, str] = {}

    def root(self, command: str) -> str:
        for name, pattern in self._patterns:
            if pattern.search(command):
                return name
        return ""

    def assign(self, table: Mapping[int, Proc], added: Iterable[int], me: int) -> Dict[int, str]:
        """pid -> role for every JARVIS process in *table*, judging only the
        processes *added* to it (*me* is the sampler). A reused id is among
        them: the table forgot the process that held it (``tracked``)."""
        if len(self._judged) > len(table) - len(list(added)):        # some are gone
            self._judged = {key: role for key, role in self._judged.items()
                            if key[0] in table and table[key[0]].started_us == key[1]}
        for pid in added:
            self._judge(pid, table, self._judged)
        self._members = {pid: role for pid, role in self._members.items() if pid in table}
        self._members.update({pid: role for pid in added if (role := self._judged.get((pid, table[pid].started_us)))})
        return {**self._members, me: SAMPLER}

    def _judge(self, pid: int, table: Mapping[int, Proc], judged: Dict[Tuple[int, int], str]) -> str:
        proc = table[pid]
        key = (pid, proc.started_us)
        if key in judged:
            return judged[key]
        role = self.root(proc.command)
        parent = table.get(proc.ppid)
        if not role and parent is not None and proc.ppid != pid and parent.started_us <= proc.started_us:
            owner = self._judge(proc.ppid, table, judged)
            role = f"{owner.split('/')[0]}/{proc.name}" if owner else ""
        judged[key] = role
        return role


def _rate(now: Optional[float], before: Optional[float], span: float) -> Optional[float]:
    if now is None or before is None:
        return None
    return round(max(0.0, now - before) / span, 3)


class Rates:
    """Cumulative counters turned into per-second rates, per key. A counter
    the OS does not keep is None, and so is its rate: never a zero that
    would read as "nothing happened"."""

    def __init__(self) -> None:
        self._last: Dict[Any, Tuple[float, Mapping[str, float]]] = {}

    def of(self, key: Any, now: float, current: Mapping[str, float]) -> Dict[str, Optional[float]]:
        before = self._last.get(key)
        self._last[key] = (now, current)
        if before is None or now <= before[0]:
            return {f"{name}_per_s": None for name in current}
        span = now - before[0]
        return {f"{name}_per_s": _rate(current[name], before[1].get(name), span) for name in current}

    def keep(self, alive: Iterable[Any]) -> None:
        """Forget keys that are gone, so this never grows past what runs."""
        live = set(alive)
        for key in [key for key in self._last if key not in live]:
            del self._last[key]
