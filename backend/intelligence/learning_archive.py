"""
learning_archive - the learning database holds the voiceprint and nothing else.

WHY
---
``~/.jarvis/learning/jarvis_learning.db`` is the operator's biometric store:
the speaker profile and the voice samples the voice gate verifies against.
It also held a goal / pattern / workspace learning system's 27 other tables.
None of them is read by the assistant -- what JARVIS remembers lives in
``backend.core.voice_memory`` (the operator's decision, 2026-11-13) -- and
measured 2026-11-15, what was still written there was kernel boot events into
a table named ``conversation_history`` (1,465 rows) and memory-pressure
telemetry into ``actions`` (623 rows); no conversation with the user since
2026-03-25. The operator decided (2026-11-15): the live file is voiceprint
only; every other table is kept in a cold archive.

WHAT
----
:func:`retire` runs when the learning database opens, before its connection
does -- after the voice-profile sanitizer, which can restore a whole-file
snapshot taken before this (and with it the old tables): each open finds and
retires them again, so the file cannot drift back.

1. Every retired table present in the live file is copied into the archive
   file (``JARVIS_LEARNING_ARCHIVE_PATH``; beside the live file by default),
   one transaction: a table new to the archive takes its columns; one already
   there receives only the rows it does not hold yet (a restored snapshot's
   rows are not archived twice). The archive is created ``0600`` and nothing
   but this function writes it.
2. Each table's rows are proven to be in the archive (none of them is
   missing there) -- or nothing is dropped.
3. The retired tables are dropped from the live file (their indexes with
   them) in one transaction, and the file is compacted (``VACUUM``) -- or, when
   another connection holds it, compacted at the next open.

NEVER raises: a learning database that cannot be retired still opens (its
voiceprint is what it is for); what happened is logged and returned.

Configuration:
  JARVIS_LEARNING_ARCHIVE_PATH      the archive (<live stem>_archive.db beside the live file)
  JARVIS_LEARNING_BUSY_TIMEOUT_S    another process holding either file is waited for, at most (10)
"""
from __future__ import annotations

import logging
import os
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: The tables of the learning system the old schema created beside the
#: voiceprint (``_create_full_schema`` before 2026-11-15): what is retired.
#: A record of what that schema was, not a setting -- a table any other code
#: creates in this file is never touched.
RETIRED_TABLES: Tuple[str, ...] = (
    "goals", "actions", "patterns", "user_preferences", "goal_action_mappings", "display_patterns",
    "learning_metrics", "pattern_similarity_cache", "context_embeddings", "workspace_usage",
    "app_usage_patterns", "user_workflows", "space_transitions", "behavioral_patterns", "temporal_patterns",
    "proactive_suggestions", "conversation_history", "interaction_corrections", "conversation_embeddings",
    "voice_transcriptions", "acoustic_adaptations", "misheard_queries", "query_retries",
)

ARCHIVE_ENV = "JARVIS_LEARNING_ARCHIVE_PATH"


def _num(name: str, default: float, lo: float, hi: float) -> float:
    try:
        return min(hi, max(lo, float((os.environ.get(name) or "").strip() or default)))
    except ValueError:
        return default


def busy_timeout_s() -> float:
    return _num("JARVIS_LEARNING_BUSY_TIMEOUT_S", 10.0, 0.0, 600.0)


def archive_path(live: Path) -> Path:
    named = (os.environ.get(ARCHIVE_ENV) or "").strip()
    return Path(os.path.expanduser(named)) if named else live.with_name(f"{live.stem}_archive{live.suffix}")


@dataclass
class Retirement:
    """What :func:`retire` did."""
    archive: Optional[Path] = None
    archived: Dict[str, int] = field(default_factory=dict)    # table -> rows newly archived
    dropped: List[str] = field(default_factory=list)
    compacted: bool = False
    error: str = ""

    @property
    def done(self) -> bool:
        return not self.error


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _tables(con: sqlite3.Connection, schema: str) -> List[str]:
    return [r[0] for r in con.execute(f"SELECT name FROM {schema}.sqlite_master WHERE type = 'table'")]


def _columns(con: sqlite3.Connection, schema: str, table: str) -> List[str]:
    return [r[1] for r in con.execute(f"PRAGMA {schema}.table_info({_quote(table)})")]


def _private_file(path: Path) -> None:
    """*path* exists, readable and writable by its owner only."""
    path.parent.mkdir(parents=True, exist_ok=True)
    os.close(os.open(str(path), os.O_CREAT | os.O_WRONLY, 0o600))
    os.chmod(path, 0o600)


def _archive_rows(con: sqlite3.Connection, table: str) -> int:
    """Copy *table*'s rows the archive does not hold yet; how many."""
    t = _quote(table)
    if table not in _tables(con, "archive"):
        con.execute(f"CREATE TABLE archive.{t} AS SELECT * FROM main.{t} WHERE 0")
    live = _columns(con, "main", table)
    have = set(_columns(con, "archive", table))
    for col in live:                      # a column the live table gained since it was first archived
        if col not in have:
            con.execute(f"ALTER TABLE archive.{t} ADD COLUMN {_quote(col)}")
    cols = ", ".join(_quote(c) for c in live)
    before = con.execute(f"SELECT count(*) FROM archive.{t}").fetchone()[0]
    con.execute(f"INSERT INTO archive.{t} ({cols}) SELECT {cols} FROM main.{t} "
                f"EXCEPT SELECT {cols} FROM archive.{t}")
    return int(con.execute(f"SELECT count(*) FROM archive.{t}").fetchone()[0] - before)


def _all_archived(con: sqlite3.Connection, table: str) -> bool:
    t = _quote(table)
    cols = ", ".join(_quote(c) for c in _columns(con, "main", table))
    missing = con.execute(f"SELECT count(*) FROM (SELECT {cols} FROM main.{t} "
                          f"EXCEPT SELECT {cols} FROM archive.{t})").fetchone()[0]
    return int(missing) == 0


def _compact(con: sqlite3.Connection, live: Path) -> bool:
    """VACUUM *live*; False (and said) when another connection holds it --
    its free pages are compacted at the next open."""
    try:
        con.execute("VACUUM")
        return True
    except sqlite3.OperationalError as exc:
        logger.info("[LearningArchive] %s not compacted now (%s); at the next open", live, exc)
        return False


def retire(live: Path, *, retired: Sequence[str] = RETIRED_TABLES) -> Retirement:
    """Archive, prove, drop and compact the retired tables of *live* (see the
    module docstring). Synchronous (run it off the event loop). NEVER raises."""
    out = Retirement()
    live = Path(live)
    if not live.exists():
        return out
    con: Optional[sqlite3.Connection] = None
    try:
        con = sqlite3.connect(str(live), timeout=busy_timeout_s(), isolation_level=None)
        present = [t for t in retired if t in set(_tables(con, "main"))]
        if not present:
            # Retired before but not compacted then (another connection held
            # the file): the pages they left are free; compact now.
            if int(con.execute("PRAGMA freelist_count").fetchone()[0]) > 0:
                out.compacted = _compact(con, live)
            return out
        out.archive = archive_path(live)
        _private_file(out.archive)
        con.execute("ATTACH DATABASE ? AS archive", (str(out.archive),))
        con.execute("PRAGMA foreign_keys = OFF")          # a retired table's key to another is history now
        con.execute("BEGIN IMMEDIATE")
        try:
            for table in present:
                out.archived[table] = _archive_rows(con, table)
            unproven = [t for t in present if not _all_archived(con, t)]
            if unproven:
                raise RuntimeError(f"rows of {', '.join(unproven)} are not all in the archive")
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        con.execute("DETACH DATABASE archive")
        con.execute("BEGIN IMMEDIATE")
        try:
            for table in present:
                con.execute(f"DROP TABLE main.{_quote(table)}")
            con.execute("COMMIT")
        except BaseException:
            con.execute("ROLLBACK")
            raise
        out.dropped = present
        out.compacted = _compact(con, live)
        logger.info("[LearningArchive] %d retired table(s) archived to %s (%d new row(s)) and dropped from %s",
                    len(present), out.archive, sum(out.archived.values()), live)
    except Exception as exc:  # noqa: BLE001 -- the voiceprint still opens
        out.error = f"{type(exc).__name__}: {exc}"
        out.dropped = []
        logger.warning("[LearningArchive] retired tables left in %s: %s", live, out.error)
    finally:
        if con is not None:
            con.close()
    return out


__all__ = ["ARCHIVE_ENV", "RETIRED_TABLES", "Retirement", "archive_path", "busy_timeout_s", "retire"]
