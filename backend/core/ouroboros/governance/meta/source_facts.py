"""source_facts - what a governance source file says, read once and kept by content.

WHY
---
``shipped_code_invariants.validate_all()`` took ~35 s per call (measured
2026-12-10): two repo-wide checks (``cross_kingdom_boundary`` and
``provider_topology``) each read, parsed and walked the same ~1,420 files,
and nothing was kept between calls or between processes. 2,848 of the 3,170
parses per call repeated work already done.

WHAT
----
One walk of a file's AST yields a :class:`FileFacts` record: every import and
every attribute call, in ``ast.walk`` order. Every check that needs those
reads the record; none parses or walks again.

A record is kept BY CONTENT (a blake2b digest of the file's bytes) and by the
ANALYZER (a digest of this module's own source and the interpreter's
version), so a changed file, a changed extractor or another Python can never
be served an old record.

Two tiers:

- in this process, a bounded LRU by digest, and a stat index that lets an
  unchanged file skip even the read. A stat is trusted only when the file was
  already older than ``stat_trust_window_ns`` WHEN IT WAS RECORDED: an edit
  that keeps the size inside one timestamp tick (a mutant swapping ``==`` for
  ``!=``) cannot hide behind it.
- across processes, one SQLite file of plain JSON rows (never pickle) in the
  cache folder, 0600. Corrupt, locked or read-only, it is said once and the
  facts are computed: the cache can cost time, never an answer.

Bounds live in ``brain_selection_policy.yaml`` (``invariant_cache``). A
section that does not hold turns the cache off (said once); the facts are
still right.

Blocking. From a coroutine call :func:`facts_for_async`.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import ast
import asyncio
import hashlib
import json
import logging
import os
import sqlite3
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

SECTION = "invariant_cache"
CACHE_DIR_ENV = "JARVIS_SOURCE_FACTS_CACHE_DIR"
DB_NAME = "source_facts.sqlite3"
_QUERY_CHUNK = 500              # SQLite's default variable limit is 999

Import = Tuple[int, str, str]   # (line, "from" | "import", module)
AttrCall = Tuple[int, str]      # (line, attribute called)


@dataclass(frozen=True)
class FileFacts:
    """What one parsed file says. Both in ``ast.walk`` order."""
    imports: Tuple[Import, ...]
    attr_calls: Tuple[AttrCall, ...]


@dataclass(frozen=True)
class Bounds:
    stat_trust_window_ns: int
    memory_max_files: int
    ast_max_files: int
    disk_enabled: bool
    disk_busy_timeout_ms: int
    disk_max_rows: int


@dataclass
class _Seen:
    """A file as last read: its stat, its digest, and whether the stat may be trusted."""
    stat: Tuple[int, int, int]
    digest: str
    settled: bool


#: Counted work, for tests and telemetry: what was actually done.
counts: Dict[str, int] = {"read": 0, "parse": 0, "memory_hit": 0, "disk_hit": 0, "stat_hit": 0, "disk_fault": 0}

_lock = threading.RLock()
_memory: "OrderedDict[str, Optional[FileFacts]]" = OrderedDict()
_seen: Dict[str, _Seen] = {}
_trees: "OrderedDict[str, Tuple[ast.Module, str]]" = OrderedDict()
_said: set = set()
_disk_off = False
_analyzer: Optional[str] = None
_MISS = object()


# -- the extractor ------------------------------------------------------------------------------------
def extract(source: str) -> Optional[FileFacts]:
    """The facts of *source*, from ONE parse and ONE walk; None when it does not parse."""
    counts["parse"] += 1
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError):
        return None
    imports: List[Import] = []
    calls: List[AttrCall] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imports.append((int(node.lineno), "from", node.module or ""))
        elif isinstance(node, ast.Import):
            imports.extend((int(node.lineno), "import", alias.name or "") for alias in node.names)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            calls.append((int(node.lineno), str(node.func.attr)))
    return FileFacts(tuple(imports), tuple(calls))


def digest(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=20).hexdigest()


def analyzer() -> str:
    """Names this extractor: its own source and the interpreter. A change to either is a new cache."""
    global _analyzer
    if _analyzer is None:
        try:
            own = Path(__file__).read_bytes()
        except OSError:
            own = repr(sys.version_info).encode()
        _analyzer = f"{digest(own)[:16]}-py{sys.version_info[0]}.{sys.version_info[1]}"
    return _analyzer


def _encode(facts: Optional[FileFacts]) -> str:
    if facts is None:
        return "null"
    return json.dumps({"i": [list(row) for row in facts.imports], "c": [list(row) for row in facts.attr_calls]},
                      separators=(",", ":"))


def _decode(body: str) -> Optional[FileFacts]:
    """The record *body* holds; :class:`ValueError` when it is not one."""
    doc = json.loads(body)
    if doc is None:
        return None
    imports = tuple((int(line), str(kind), str(module)) for line, kind, module in doc["i"])
    calls = tuple((int(line), str(attr)) for line, attr in doc["c"])
    if any(kind not in ("from", "import") for _, kind, _ in imports):
        raise ValueError("unknown import kind")
    return FileFacts(imports, calls)


# -- policy -------------------------------------------------------------------------------------------
def _say_once(key: str, message: str, *args: Any) -> None:
    with _lock:
        if key in _said:
            return
        _said.add(key)
    logger.warning(message, *args)


def _whole(value: Any, least: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < least:
        raise ValueError(f"need a whole number >= {least}, not {value!r}")
    return value


def _parse_bounds(raw: Dict[str, Any]) -> Optional[Bounds]:
    """The section as bounds; None when it says the cache is off. :class:`ValueError` when it does not hold."""
    if raw.get("enabled") is not True:
        if raw.get("enabled") is False:
            return None
        raise ValueError("enabled must be true or false")
    disk = raw.get("disk")
    if not isinstance(disk, dict) or not isinstance(disk.get("enabled"), bool):
        raise ValueError("disk.enabled must be true or false")
    return Bounds(_whole(raw.get("stat_trust_window_ns"), 0), _whole(raw.get("memory_max_files"), 1),
                  _whole(raw.get("ast_max_files"), 1), disk["enabled"],
                  _whole(disk.get("busy_timeout_ms"), 0), _whole(disk.get("max_rows"), 1))


def bounds() -> Optional[Bounds]:
    """The policy's bounds, read now; None when the cache is off or the section does not hold (said once)."""
    try:
        from backend.core import policy_file
        return _parse_bounds(policy_file.section(SECTION))
    except Exception as exc:  # noqa: BLE001 -- an unreadable policy turns the cache off, never the check
        _say_once("policy", "[SourceFacts] policy section %s does not hold (%s): facts are computed, not kept",
                  SECTION, exc)
        return None


# -- across processes ---------------------------------------------------------------------------------
def cache_dir() -> Path:
    """``JARVIS_SOURCE_FACTS_CACHE_DIR``, else ``<cache_dir>/source-facts`` (``StateDirs``)."""
    raw = (os.environ.get(CACHE_DIR_ENV) or "").strip()
    if raw:
        return state_dirs.private_dir(Path(raw))
    return state_dirs.get().ensure("cache", "source-facts")


def _disk_fault(exc: BaseException) -> None:
    """The disk tier failed: stop using it in this process, and say so once."""
    global _disk_off
    _disk_off = True
    counts["disk_fault"] += 1
    _say_once("disk", "[SourceFacts] the cross-process cache is unusable (%s: %s): facts are computed",
              type(exc).__name__, exc)


def _connect(b: Bounds) -> sqlite3.Connection:
    path = state_dirs.private_file(cache_dir() / DB_NAME)
    conn = sqlite3.connect(str(path), timeout=b.disk_busy_timeout_ms / 1000.0, isolation_level=None)
    conn.execute("CREATE TABLE IF NOT EXISTS facts (digest TEXT NOT NULL, analyzer TEXT NOT NULL, "
                 "body TEXT NOT NULL, kept_ns INTEGER NOT NULL, PRIMARY KEY (digest, analyzer)) WITHOUT ROWID")
    return conn


def _on_disk(b: Bounds, work: Callable[[sqlite3.Connection], Any], default: Any) -> Any:
    """*work* on the cache file; *default* when the disk tier is off or fails (said once)."""
    if not b.disk_enabled or _disk_off:
        return default
    try:
        conn = _connect(b)
        try:
            return work(conn)
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 -- corrupt, locked, read-only, no folder: compute instead
        _disk_fault(exc)
        return default


def _disk_get(b: Bounds, digests: Sequence[str]) -> Dict[str, Optional[FileFacts]]:
    def read(conn: sqlite3.Connection) -> Dict[str, Optional[FileFacts]]:
        found: Dict[str, Optional[FileFacts]] = {}
        for at in range(0, len(digests), _QUERY_CHUNK):
            chunk = list(digests[at:at + _QUERY_CHUNK])
            marks = ",".join("?" * len(chunk))
            rows = conn.execute(f"SELECT digest, body FROM facts WHERE analyzer = ? AND digest IN ({marks})",  # noqa: S608
                                [analyzer(), *chunk])
            for key, body in rows:
                try:
                    found[key] = _decode(body)
                except (ValueError, KeyError, TypeError):
                    continue                    # a row that is not a record is a miss: computed and rewritten
        return found
    return _on_disk(b, read, {}) if digests else {}


def _disk_put(b: Bounds, made: Dict[str, Optional[FileFacts]]) -> None:
    def write(conn: sqlite3.Connection) -> None:
        now = time.time_ns()
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany("INSERT OR REPLACE INTO facts (digest, analyzer, body, kept_ns) VALUES (?, ?, ?, ?)",
                         [(key, analyzer(), _encode(facts), now) for key, facts in made.items()])
        conn.execute("DELETE FROM facts WHERE (digest, analyzer) IN (SELECT digest, analyzer FROM facts "
                     "ORDER BY kept_ns DESC, digest LIMIT -1 OFFSET ?)", [b.disk_max_rows])
        conn.execute("COMMIT")
    if made:
        _on_disk(b, write, None)


# -- in this process ----------------------------------------------------------------------------------
def _remember(b: Bounds, key: str, facts: Optional[FileFacts]) -> None:
    with _lock:
        _memory[key] = facts
        _memory.move_to_end(key)
        while len(_memory) > b.memory_max_files:
            _memory.popitem(last=False)


def _recalled(key: str) -> Any:
    with _lock:
        if key not in _memory:
            return _MISS
        _memory.move_to_end(key)
        return _memory[key]


def _stat_of(path: Path) -> Optional[Tuple[int, int, int]]:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (int(st.st_ino), int(st.st_mtime_ns), int(st.st_size))


def _trusted_digest(path: Path, stat: Tuple[int, int, int]) -> Optional[str]:
    """The digest recorded for *path*, when its stat is unchanged AND was settled when recorded."""
    with _lock:
        seen = _seen.get(str(path))
    if seen is not None and seen.settled and seen.stat == stat:
        counts["stat_hit"] += 1
        return seen.digest
    return None


def _read(path: Path, b: Optional[Bounds]) -> Optional[Tuple[str, bytes]]:
    """(*path*'s digest, its bytes); None when it cannot be read. Records the stat it was read under."""
    before = _stat_of(path)
    try:
        data = path.read_bytes()
    except OSError:
        return None
    counts["read"] += 1
    key = digest(data)
    if b is not None and before is not None and before == _stat_of(path):
        settled = time.time_ns() - before[1] > b.stat_trust_window_ns
        with _lock:
            _seen[str(path)] = _Seen(before, key, settled)
    return key, data


def _from_bytes(data: bytes) -> Optional[FileFacts]:
    try:
        return extract(data.decode("utf-8"))
    except UnicodeDecodeError:
        return None


# -- the reading --------------------------------------------------------------------------------------
def _digests(paths: Iterable[Path], b: Bounds) -> Tuple[Dict[Path, str], Dict[str, bytes]]:
    """Each readable path's digest, and the bytes of those whose facts are not in memory."""
    keys: Dict[Path, str] = {}
    unread: Dict[str, bytes] = {}
    for path in paths:
        stat = _stat_of(path)
        key = _trusted_digest(path, stat) if stat is not None else None
        if key is not None and _recalled(key) is not _MISS:
            keys[path] = key
            continue
        got = _read(path, b)
        if got is None:
            continue
        keys[path] = got[0]
        if _recalled(got[0]) is _MISS:
            unread[got[0]] = got[1]
    return keys, unread


def _fill(b: Bounds, unread: Dict[str, bytes]) -> Dict[str, Optional[FileFacts]]:
    """Facts for every digest in *unread*: from the disk tier, else computed and written there."""
    found = _disk_get(b, sorted(unread))
    counts["disk_hit"] += len(found)
    made = {key: _from_bytes(data) for key, data in unread.items() if key not in found}
    _disk_put(b, made)
    fresh = {**found, **made}
    for key, facts in fresh.items():
        _remember(b, key, facts)
    return fresh


def _uncached(path: Path) -> Optional[FileFacts]:
    got = _read(path, None)
    return None if got is None else _from_bytes(got[1])


def _kept(path: Path, key: Optional[str], fresh: Dict[str, Optional[FileFacts]]) -> Optional[FileFacts]:
    if key is None:
        return None                                         # unreadable
    if key in fresh:
        return fresh[key]
    kept = _recalled(key)
    if kept is _MISS:                                       # evicted meanwhile: more files than the bound
        return _uncached(path)
    counts["memory_hit"] += 1
    return kept


def facts_for(paths: Iterable[Path]) -> Dict[Path, Optional[FileFacts]]:
    """Each path's facts; None for one that cannot be read, decoded (UTF-8) or parsed. Never raises."""
    wanted = list(paths)
    b = bounds()
    if b is None:
        return {path: _uncached(path) for path in wanted}
    keys, unread = _digests(wanted, b)
    fresh = _fill(b, unread)
    return {path: _kept(path, keys.get(path), fresh) for path in wanted}


def _text(data: bytes) -> str:
    """*data* as ``Path.read_text(encoding="utf-8", errors="replace")`` gives it (universal newlines)."""
    return data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def _parse(path: Path, data: bytes) -> Tuple[ast.Module, str]:
    counts["parse"] += 1
    source = _text(data)
    return ast.parse(source, filename=str(path)), source


def _keep_tree(b: Bounds, key: str, made: Tuple[ast.Module, str]) -> None:
    with _lock:
        _trees[key] = made
        _trees.move_to_end(key)
        while len(_trees) > b.ast_max_files:
            _trees.popitem(last=False)


def _kept_tree(path: Path) -> Optional[Tuple[ast.Module, str]]:
    """The tree kept for *path*, when its stat says (settled) that it has not changed."""
    stat = _stat_of(path)
    key = _trusted_digest(path, stat) if stat is not None else None
    with _lock:
        if key is None or key not in _trees:
            return None
        _trees.move_to_end(key)
        return _trees[key]


def parsed(path: Path) -> Tuple[ast.Module, str]:
    """``(tree, source)`` of *path*, parsed once per content in this process. The tree is SHARED:
    a reader must not change it. Raises what reading or parsing raises (``OSError``, ``SyntaxError``...)."""
    b = bounds()
    if b is None:
        return _parse(path, path.read_bytes())
    kept = _kept_tree(path)
    if kept is not None:
        counts["memory_hit"] += 1
        return kept
    got = _read(path, b)
    if got is None:
        return _parse(path, path.read_bytes())              # raises the OSError the caller expects
    with _lock:
        kept = _trees.get(got[0])
    if kept is None:
        kept = _parse(path, got[1])
        _keep_tree(b, got[0], kept)
    return kept


async def facts_for_async(paths: Iterable[Path]) -> Dict[Path, Optional[FileFacts]]:
    """:func:`facts_for`, off the event loop."""
    return await asyncio.to_thread(facts_for, list(paths))


def reset_for_tests() -> None:
    global _disk_off, _analyzer
    with _lock:
        _memory.clear()
        _seen.clear()
        _trees.clear()
        _said.clear()
    _disk_off = False
    _analyzer = None
    for name in counts:
        counts[name] = 0


__all__ = ["AttrCall", "Bounds", "CACHE_DIR_ENV", "FileFacts", "Import", "SECTION", "analyzer", "bounds",
           "cache_dir", "counts", "digest", "extract", "facts_for", "facts_for_async", "parsed",
           "reset_for_tests"]
