"""The code map on disk: one SQLite file, changed file by file and never held whole.

``Writer`` belongs to the map's own process. ``Asker`` opens the same file read
only and answers with at most the rows it is asked for, saying when there were
more. What a name points at is worked out when it is asked, so one file can be
replaced without touching another. Python 3.9+, standard library only.
"""
from __future__ import annotations

import hashlib
import importlib.util
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Sequence, Set, Tuple

from backend.core.code_map import reader

#: Bump when the tables change: a store of another shape is dropped and read again.
SHAPE = 1
_TABLES = ("found", "aliases", "refs", "symbols", "names", "files", "whole")
_SCHEMA = """
CREATE TABLE files(id INTEGER PRIMARY KEY, path TEXT NOT NULL UNIQUE, module TEXT NOT NULL,
                   digest TEXT NOT NULL, version INTEGER NOT NULL);
CREATE TABLE names(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE symbols(id INTEGER PRIMARY KEY, file INTEGER NOT NULL, name TEXT NOT NULL, last TEXT NOT NULL,
                     kind TEXT NOT NULL, line INTEGER NOT NULL, end_line INTEGER NOT NULL, doc TEXT NOT NULL);
CREATE TABLE refs(file INTEGER NOT NULL, source INTEGER NOT NULL, target INTEGER NOT NULL,
                  kind TEXT NOT NULL, line INTEGER NOT NULL);
CREATE TABLE aliases(file INTEGER NOT NULL, name INTEGER NOT NULL, target INTEGER NOT NULL);
CREATE TABLE whole(once INTEGER PRIMARY KEY);
CREATE INDEX symbols_name ON symbols(name);
CREATE INDEX symbols_last ON symbols(last);
CREATE INDEX symbols_file ON symbols(file);
CREATE INDEX refs_target ON refs(target, kind);
CREATE INDEX refs_source ON refs(source, kind);
CREATE INDEX refs_file ON refs(file);
CREATE INDEX aliases_target ON aliases(target);
CREATE INDEX aliases_file ON aliases(file);
CREATE VIRTUAL TABLE found USING fts5(name, doc, content='symbols', content_rowid='id');
"""
_SYMBOL = "s.name, s.kind, f.path, s.line, s.end_line, s.doc FROM symbols s JOIN files f ON f.id = s.file"


@dataclass(frozen=True)
class Limits:
    """What one connection may keep in memory (policy ``oracle.sqlite_*``)."""
    mmap_bytes: int
    cache_kib: int


@dataclass(frozen=True)
class FileRead:
    path: str
    digest: str
    module: reader.Module


@dataclass(frozen=True)
class Answer:
    rows: List[Dict[str, Any]]
    cut: bool                   # there was more than was asked for


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def read_file(path: str, data: bytes) -> FileRead:
    """One file's part of the map. A file Python refuses is kept with nothing in it, so it is not read again unchanged."""
    try:
        module = reader.read(importlib.util.decode_source(data), path)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        module = reader.Module(reader.module_name(path))
    return FileRead(path, digest(data), module)


class _Connected:
    _db: sqlite3.Connection

    def __enter__(self) -> Any:
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()

    def close(self) -> None:
        self._db.close()

    def _limit(self, limits: Limits) -> None:
        self._db.execute(f"PRAGMA mmap_size={int(limits.mmap_bytes)}")
        self._db.execute(f"PRAGMA cache_size={-int(limits.cache_kib)}")


class Writer(_Connected):
    def __init__(self, path: Path, limits: Limits) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path))
        self._limit(limits)
        self._db.execute("PRAGMA journal_mode=WAL")
        if self._db.execute("PRAGMA user_version").fetchone()[0] != SHAPE:
            drop = "".join(f"DROP TABLE IF EXISTS {table};" for table in _TABLES)
            self._db.executescript(f"BEGIN;{drop}{_SCHEMA}PRAGMA user_version={SHAPE};COMMIT;")

    def stale(self, now: Dict[str, str]) -> Tuple[List[str], List[str]]:
        """Of the files there are *now* (path: digest): which must be read, and which stored ones are gone."""
        stored = {path: (seen, version) for path, seen, version in
                  self._db.execute("SELECT path, digest, version FROM files")}
        changed = [path for path, seen in now.items() if stored.get(path) != (seen, reader.VERSION)]
        return sorted(changed), sorted(set(stored) - set(now))

    def replace(self, files: Iterable[FileRead]) -> None:
        """Store *files* in place of what was known of them: all of them, or none."""
        with self._db:
            for file in files:
                self._drop(file.path)
                self._add(file)

    def remove(self, paths: Iterable[str]) -> None:
        with self._db:
            for path in paths:
                self._drop(path)

    def mark_whole(self) -> None:
        """The repository was read to its end: from now on the map can be asked."""
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO whole VALUES (1)")

    def _drop(self, path: str) -> None:
        row = self._db.execute("SELECT id FROM files WHERE path = ?", (path,)).fetchone()
        if row is None:
            return
        self._db.execute("INSERT INTO found(found, rowid, name, doc) "
                         "SELECT 'delete', id, name, doc FROM symbols WHERE file = ?", row)
        for table in ("symbols", "refs", "aliases"):
            self._db.execute(f"DELETE FROM {table} WHERE file = ?", row)
        self._db.execute("DELETE FROM files WHERE id = ?", row)

    def _add(self, file: FileRead) -> None:
        run, module = self._db.execute, file.module
        at = run("INSERT INTO files(path, module, digest, version) VALUES (?, ?, ?, ?)",
                 (file.path, module.name, file.digest, reader.VERSION)).lastrowid
        self._db.executemany(
            "INSERT INTO symbols(file, name, last, kind, line, end_line, doc) VALUES (?, ?, ?, ?, ?, ?, ?)",
            [(at, s.name, _last(s.name), s.kind, s.line, s.end_line, s.doc) for s in module.symbols])
        run("INSERT INTO found(rowid, name, doc) SELECT id, name, doc FROM symbols WHERE file = ?", (at,))
        known = self._ids({n for r in module.references for n in (r.source, r.target)}
                          | {n for pair in module.aliases.items() for n in pair})
        self._db.executemany("INSERT INTO refs VALUES (?, ?, ?, ?, ?)",
                             [(at, known[r.source], known[r.target], r.kind, r.line) for r in module.references])
        self._db.executemany("INSERT INTO aliases VALUES (?, ?, ?)",
                             [(at, known[name], known[target]) for name, target in module.aliases.items()])

    def _ids(self, names: Set[str]) -> Dict[str, int]:
        self._db.executemany("INSERT OR IGNORE INTO names(name) VALUES (?)", [(n,) for n in sorted(names)])
        return {n: self._db.execute("SELECT id FROM names WHERE name = ?", (n,)).fetchone()[0] for n in names}


class Asker(_Connected):
    def __init__(self, path: Path, limits: Limits) -> None:
        self._db = sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro", uri=True)
        self._db.row_factory = sqlite3.Row
        self._limit(limits)
        self._db.execute("PRAGMA query_only=ON")

    def whole(self) -> bool:
        """Was the repository ever read to its end, in the shape this reads?"""
        shape = self._db.execute("PRAGMA user_version").fetchone()[0]
        return shape == SHAPE and self._db.execute("SELECT 1 FROM whole").fetchone() is not None

    def find_symbols(self, names: Sequence[str], limit: int) -> Answer:
        """Definitions with one of *names* as their full name or its last part."""
        marks = _marks(names)
        return self._rows(f"SELECT {_SYMBOL} WHERE s.name IN ({marks}) OR s.last IN ({marks}) "
                          "ORDER BY s.name, f.path, s.line", [*names, *names], limit)

    def callers_of(self, name: str, limit: int) -> Answer:
        """Who calls *name*. Not ``sure``: a call of that name on a value whose type the file does not say."""
        with self._one_moment():
            known, maybe = sorted(self._also(name)), f"{reader.UNKNOWN}.{_last(name)}"
            return self._rows(
                "SELECT a.name, f.path, r.line, b.name != ? AS sure FROM refs r JOIN names a ON a.id = r.source "
                "JOIN names b ON b.id = r.target JOIN files f ON f.id = r.file "
                f"WHERE r.kind = ? AND b.name IN ({_marks(known)}, ?) ORDER BY sure DESC, f.path, r.line",
                [maybe, reader.CALLS, *known, maybe], limit)

    def callees_of(self, name: str, limit: int) -> Answer:
        return self._rows("SELECT b.name, f.path, r.line FROM refs r JOIN names a ON a.id = r.source "
                          "JOIN names b ON b.id = r.target JOIN files f ON f.id = r.file "
                          "WHERE r.kind = ? AND a.name = ? ORDER BY f.path, r.line, b.name", [reader.CALLS, name], limit)

    def search(self, words: str, limit: int) -> Answer:
        """Definitions whose name or first doc line has every one of *words*, best first."""
        wanted = " ".join(f'"{word}"' for word in re.findall(r"[^\W_]+", words))
        if not wanted:
            return Answer([], False)
        return self._rows(f"SELECT {_SYMBOL} JOIN found ON found.rowid = s.id WHERE found MATCH ? "
                          "ORDER BY found.rank, s.name, f.path, s.line", [wanted], limit)

    def impact_radius(self, paths: Sequence[str], max_hops: int, limit: int) -> Answer:
        """The files that use *paths*, then those that use these, up to *max_hops* away; nearest first."""
        seen, edge, rows = set(paths), sorted(paths), []
        with self._one_moment():
            for hops in range(1, max_hops + 1):
                edge = sorted({user for path in edge for user in self._users(path)} - seen)
                seen.update(edge)
                rows += [{"path": path, "hops": hops} for path in edge]
                if not edge or len(rows) > limit:
                    break
        return Answer(rows[:limit], len(rows) > limit)

    @contextmanager
    def _one_moment(self) -> Iterator[None]:
        """An answer made of several lookups sees the map of one moment, also while a batch is stored."""
        self._db.execute("BEGIN")
        try:
            yield
        finally:
            self._db.rollback()

    def _users(self, path: str) -> List[str]:
        """Files that name this file or something in it. A package's modules are files of their own."""
        row = self._db.execute("SELECT id, module FROM files WHERE path = ?", (path,)).fetchone()
        if row is None:
            return []
        inside, args = "n.name = ? OR (n.name > ? AND n.name < ?)", [row["module"], f"{row['module']}.", f"{row['module']}/"]
        if path.endswith("__init__.py"):
            inside = ("n.name = ? OR n.name IN (SELECT name FROM symbols WHERE file = ?) OR n.id IN "
                      "(SELECT name FROM aliases WHERE file = ?)")
            args = [row["module"], row["id"], row["id"]]
        return [found[0] for found in self._db.execute(
            "SELECT DISTINCT f.path FROM names n JOIN refs r ON r.target = n.id JOIN files f ON f.id = r.file "
            f"WHERE {inside}", args)]

    def _also(self, name: str) -> Set[str]:
        """*name* and every name it is passed on under (``from x import y`` in a package)."""
        known, edge = {name}, [name]
        while edge:
            edge = [row[0] for row in self._db.execute(
                "SELECT DISTINCT a.name FROM aliases l JOIN names a ON a.id = l.name JOIN names t ON t.id = l.target "
                f"WHERE t.name IN ({_marks(edge)})", edge) if row[0] not in known]
            known.update(edge)
        return known

    def _rows(self, sql: str, args: Sequence[Any], limit: int) -> Answer:
        rows = [{key: bool(row[key]) if key == "sure" else row[key] for key in row.keys()}
                for row in self._db.execute(f"{sql} LIMIT ?", [*args, limit + 1])]
        return Answer(rows[:limit], len(rows) > limit)


def _last(name: str) -> str:
    return name.rsplit(".", 1)[-1]


def _marks(values: Sequence[str]) -> str:
    return ", ".join("?" * len(values))
