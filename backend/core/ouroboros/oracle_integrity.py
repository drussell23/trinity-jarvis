"""Is the store an index of these repositories -- and what may an index read.

2026-12-06 (session ``bt-2026-12-07-030940``): the code graph's store held
ONE node, a test's sentinel written three days earlier. It was loaded as "the
cached graph", so nothing was known, so the change scan re-indexed the whole
tree (3,760 files) with none of the cold index's allowances, kept nothing as
it went, and was killed after seven minutes. Every session repeated it.

THE RECORD. An index that completed says so in the store's metadata
(:data:`RECORD_KEY`): the version of this record, the real path of each
repository it indexed, the commit each was at, how many nodes it holds.

THE VERDICT (:func:`verdict`), asked before a store is loaded. A store is an
index of these repositories only when
  * its schema is the one this code writes, and its record is one this code
    reads (:data:`VERSION`);
  * each repository is where the record says it was (real paths: a store
    built at another checkout describes other files);
  * the record names the commit of each git repository it indexed (the
    change scan asks git what changed SINCE that commit:
    ``oracle_git_delta``);
  * it holds at least ``oracle_cache.min_valid_nodes`` nodes.
A store from before there was a record is judged on its size alone, and gets
its record when its next scan completes. A store that fails is emptied and
the index is built from nothing, under the index's own allowance
(``oracle_index_budget``): never loaded and "refreshed".

WHAT AN INDEX MAY READ (:func:`kind`). The files of the repository, by their
real location. A directory that is a link is never entered: its target is
either inside the repository (and is read where it really is) or outside it
(and is not this repository). A file that is a link is read only when its
target is inside the root.

Pure but for the file system and the policy read. NEVER raises.
"""
from __future__ import annotations

import json
import logging
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional

logger = logging.getLogger(__name__)

VERSION = 1
#: Where the record is kept in the store's metadata.
RECORD_KEY = "index_record"
#: Memory pressure, least to most (``memory_pressure_gate.PressureLevel``).
PRESSURE = ("ok", "warn", "high", "critical")


@dataclass(frozen=True)
class Settings:
    """``oracle_cache``: what a store must hold, and what an index may use."""
    min_valid_nodes: int
    cpu_share_idle: float
    cpu_share_busy: float
    slice_s: float
    max_files_per_pass: int
    pause_at_pressure: str


def _share(value: Any) -> float:
    share = float(value)
    if isinstance(value, bool) or not 0 < share <= 1:
        raise ValueError("a cpu share is above 0 and at most 1")
    return share


def _whole(value: Any, least: int) -> int:
    if isinstance(value, bool) or int(value) != value or value < least:
        raise ValueError(f"a whole number of at least {least} is needed, not {value!r}")
    return int(value)


def parse(section: Any) -> Settings:
    """*section* (``oracle_cache``) as :class:`Settings`; raises on anything that does not hold."""
    index = section["index"]
    slice_s = float(index["slice_s"])
    if isinstance(index["slice_s"], bool) or not 0 < slice_s < math.inf:
        raise ValueError("slice_s is above zero")
    if index["pause_at_pressure"] not in PRESSURE[1:]:
        raise ValueError(f"pause_at_pressure is one of {PRESSURE[1:]}")
    return Settings(min_valid_nodes=_whole(section["min_valid_nodes"], 1),
                    cpu_share_idle=_share(index["cpu_share_idle"]), cpu_share_busy=_share(index["cpu_share_busy"]),
                    slice_s=slice_s, max_files_per_pass=_whole(index["max_files_per_pass"], 1),
                    pause_at_pressure=index["pause_at_pressure"])


def settings() -> Optional[Settings]:
    """The policy's :class:`Settings`; None (said) when they are absent or do
    not hold: a store is then judged on its record alone and an index has no
    allowance of its own, as before."""
    try:
        from backend.core import policy_file
        return parse(policy_file.section("oracle_cache"))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[OracleIntegrity] oracle_cache in the policy does not hold (%s: %s): a store is judged on its "
                       "record alone, and an index has no allowance of its own", type(exc).__name__, exc)
        return None


@dataclass(frozen=True)
class Record:
    """What a completed index says of itself."""
    v: int
    roots: Dict[str, str]
    heads: Dict[str, str]
    nodes: int
    at: float

    def encode(self) -> str:
        return json.dumps({"v": self.v, "roots": self.roots, "heads": self.heads, "nodes": self.nodes, "at": self.at},
                          sort_keys=True)

    @staticmethod
    def decode(raw: Any) -> Optional["Record"]:
        """The record *raw* holds; None when there is none or it cannot be read as one."""
        try:
            data = json.loads(raw)
            roots, heads = data["roots"], data["heads"]
            if not all(isinstance(k, str) and isinstance(v, str) for m in (roots, heads) for k, v in m.items()):
                return None
            return Record(v=int(data["v"]), roots=dict(roots), heads=dict(heads), nodes=int(data["nodes"]),
                          at=float(data["at"]))
        except Exception:  # noqa: BLE001
            return None


def real(path: Any) -> str:
    """The real location of *path* (links followed), as text."""
    return os.path.realpath(str(path))


def roots_now(repos: Mapping[str, Any]) -> Dict[str, str]:
    """The real root of each repository that is there now."""
    return {name: real(path) for name, path in repos.items() if os.path.isdir(str(path))}


def _record_fault(record: Record, roots: Mapping[str, str], git_roots: Any) -> str:
    if record.v != VERSION:
        return f"its record is version {record.v}; this code reads version {VERSION}"
    for name, where in sorted(roots.items()):
        was = record.roots.get(name)
        if was is not None and was != where:
            return f"it indexed {name} at {was}; {name} is at {where}"
    for name in sorted(git_roots):
        if name in record.roots and not record.heads.get(name):
            return f"its record names no commit for {name}"
    return ""


def verdict(record: Optional[Record], *, raw: Any, roots: Mapping[str, str], git_roots: Any, nodes: int,
            settings: Optional[Settings], store_schema: Any, code_schema: Any) -> str:
    """``""`` when the store is an index of these repositories, else why it
    is not. *raw* is the record as stored (None: the store has none), *roots*
    the real root of each repository now, *git_roots* the names of those that
    are git work trees, *nodes* what the store holds, *store_schema* the
    schema version the store says it has and *code_schema* the one this code
    writes."""
    if str(store_schema) != str(code_schema):
        return f"its schema is version {store_schema}; this code writes version {code_schema}"
    if raw is not None and record is None:
        return "its record cannot be read"
    fault = _record_fault(record, roots, git_roots) if record is not None else ""
    if fault:
        return fault
    if settings is not None and nodes < settings.min_valid_nodes:
        return (f"it holds {nodes} node(s); an index holds at least {settings.min_valid_nodes} "
                f"(oracle_cache.min_valid_nodes)")
    return ""


def inside(path: Any, root_real: str) -> bool:
    """Whether the real location of *path* is *root_real* or under it (a
    root that is not known holds nothing)."""
    if not root_real:
        return False
    try:
        where = real(path)
        return where == root_real or where.startswith(root_real.rstrip(os.sep) + os.sep)
    except Exception:  # noqa: BLE001
        return False


def kind(path: Any, root_real: str) -> str:
    """What an index does with *path*: ``"dir"`` (enter it), ``"file"`` (read
    it) or ``""`` (neither: a linked directory, a link that leaves the root, a
    thing that is not there)."""
    try:
        item = Path(path)
        if item.is_symlink():
            return "file" if item.is_file() and inside(item, root_real) else ""
        if item.is_dir():
            return "dir"
        return "file" if item.is_file() else ""
    except OSError:
        return ""
