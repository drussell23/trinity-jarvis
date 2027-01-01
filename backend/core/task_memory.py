"""task_memory - what a task keeps, in JARVIS's one memory file (``voice_memory``).

WHY
---
The agentic runner had stores of its own beside the voice memory: one whose
every write failed, kept in a temporary folder, and one that kept words
without taking secrets out. The operator chose one store (2026-12-29).

WHAT
----
Two namespaces in one table (``tasks``), written on the voice memory's one
worker thread, over its one connection and through its one scrubber:

* ``task_working`` -- a step's scratchpad, keyed by (task, goal revision,
  step): writing it again replaces it. Never recalled. Gone when its task
  ends or is cancelled, or after ``working_ttl_s``.
* ``task_outcome`` -- what a task came to, in a few words. Recalled beside
  earlier conversations, by a voice turn and by a later task.

Every record says where its words came from (``provenance``) and whether
they may leave this Mac (``egress_class``). ``local_only`` words, words with
no class or an unknown one, and words that hold a secret are refused here,
before they reach the file. The table itself refuses them too.

Bounds are the policy's (``voice_memory.tasks``). ``task_totals`` is kept
exact by triggers, so a write learns whether it is over a bound without
counting rows, and evicts the least recently used first.
"""
from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

WORKING, OUTCOME = "task_working", "task_outcome"
#: The kind ``voice_memory`` recalls an outcome as.
TASK = "task"
USER_VERIFIED, TOOL_OUTPUT, UNTRUSTED_SCREEN = "USER_VERIFIED", "TOOL_OUTPUT", "UNTRUSTED_SCREEN"
#: Most trusted first: words made from several sources are as trusted as the least of them.
PROVENANCES = (USER_VERIFIED, TOOL_OUTPUT, UNTRUSTED_SCREEN)
ALLOWED, LOCAL_ONLY = "allowed", "local_only"

SCHEMA = (
    f"""CREATE TABLE IF NOT EXISTS tasks (
           id INTEGER PRIMARY KEY, namespace TEXT NOT NULL CHECK (namespace IN ('{WORKING}', '{OUTCOME}')),
           key TEXT NOT NULL, task_id TEXT NOT NULL, at REAL NOT NULL, used_at REAL NOT NULL, expires_at REAL,
           text TEXT NOT NULL, bytes INTEGER NOT NULL,
           provenance TEXT NOT NULL CHECK (provenance IN {PROVENANCES}),
           egress_class TEXT NOT NULL CHECK (egress_class = '{ALLOWED}'),
           UNIQUE (namespace, key))""",
    "CREATE INDEX IF NOT EXISTS tasks_used ON tasks(namespace, used_at, id)",
    "CREATE INDEX IF NOT EXISTS tasks_expiry ON tasks(expires_at) WHERE expires_at IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS tasks_task ON tasks(task_id, namespace)",
    """CREATE TABLE IF NOT EXISTS task_totals (
           namespace TEXT PRIMARY KEY, entries INTEGER NOT NULL, bytes INTEGER NOT NULL)""",
    f"INSERT OR IGNORE INTO task_totals VALUES ('{WORKING}', 0, 0), ('{OUTCOME}', 0, 0)",
    """CREATE TRIGGER IF NOT EXISTS tasks_added AFTER INSERT ON tasks BEGIN
           UPDATE task_totals SET entries = entries + 1, bytes = bytes + NEW.bytes
           WHERE namespace = NEW.namespace; END""",
    """CREATE TRIGGER IF NOT EXISTS tasks_gone AFTER DELETE ON tasks BEGIN
           UPDATE task_totals SET entries = entries - 1, bytes = bytes - OLD.bytes
           WHERE namespace = OLD.namespace; END""",
    """CREATE TRIGGER IF NOT EXISTS tasks_resized AFTER UPDATE OF bytes ON tasks BEGIN
           UPDATE task_totals SET bytes = bytes - OLD.bytes + NEW.bytes
           WHERE namespace = NEW.namespace; END""",
)


@dataclass(frozen=True)
class Limits:
    """``voice_memory.tasks`` of the policy. A value missing or not above zero is an error, never a guess."""
    max_entries: Mapping[str, int]
    max_bytes: Mapping[str, int]
    max_record_bytes: int
    working_ttl_s: float
    write_timeout_s: float
    query_timeout_s: float


def limits() -> Limits:
    from backend.core import policy_file
    said = policy_file.section("voice_memory")["tasks"]

    def above_zero(value: Any) -> float:
        if isinstance(value, bool) or not float(value) > 0:
            raise ValueError(f"voice_memory.tasks: {value!r} is not above zero")
        return float(value)

    def each(name: str) -> Dict[str, int]:
        return {space: int(above_zero(said[name][space])) for space in (WORKING, OUTCOME)}
    return Limits(each("max_entries_per_namespace"), each("max_bytes_per_namespace"),
                  int(above_zero(said["max_record_bytes"])), above_zero(said["working_ttl_s"]),
                  above_zero(said["write_timeout_s"]), above_zero(said["query_timeout_s"]))


@dataclass(frozen=True)
class Record:
    """One thing a task keeps."""
    task_id: str
    text: str
    provenance: str
    egress_class: str
    namespace: str = OUTCOME
    goal_revision: int = 0
    step_id: str = ""

    @property
    def key(self) -> str:
        if self.namespace == OUTCOME:
            return self.task_id
        return json.dumps([self.task_id, self.goal_revision, self.step_id])


def least_trusted(*provenances: str) -> str:
    """The provenance of words made from all of these. An unknown one is the least trusted."""
    ranks = [PROVENANCES.index(p) if p in PROVENANCES else len(PROVENANCES) - 1 for p in provenances]
    return PROVENANCES[max(ranks, default=len(PROVENANCES) - 1)]


def refused(record: Record, max_record_bytes: int) -> str:
    """Why *record* may not be kept ("" when it may): the one gate before the file."""
    from backend.core.voice_memory import scrub
    if record.egress_class != ALLOWED:
        return "its words may not leave the screen they were on"
    if record.provenance not in PROVENANCES:
        return "where its words came from is not said"
    if record.namespace not in (WORKING, OUTCOME) or not record.task_id or not record.text.strip():
        return "it names no task, no namespace or no words"
    if len(record.text.encode("utf-8")) > max_record_bytes:
        return "it is over the size one record may have"
    return "it holds a secret" if scrub(record.text)[1] else ""


def clipped(text: str, max_bytes: int) -> str:
    """*text* on one line, cut to *max_bytes* without splitting a character."""
    return " ".join(text.split()).encode("utf-8")[:max_bytes].decode("utf-8", "ignore")


class TaskMemory:
    """The tasks' face of the one store. Writes never raise: a task does not fail on its memory."""

    def __init__(self, store: Any) -> None:
        self._store = store

    # -- on the store's worker thread -------------------------------------------------
    def _atomically(self, change: Callable[[sqlite3.Connection], Any]) -> Any:
        db = self._store._conn()
        try:
            db.execute("BEGIN IMMEDIATE")
            result = change(db)
            db.commit()
            return result
        except BaseException:
            if db.in_transaction:
                db.rollback()
            self._store._forget_cached_vectors()     # the file no longer agrees with what was cached
            raise

    def _drop(self, db: sqlite3.Connection, where: str, args: Tuple[Any, ...]) -> int:
        gone = db.execute(f"SELECT id, namespace FROM tasks WHERE {where}", args).fetchall()
        for ref, namespace in gone:
            db.execute("DELETE FROM tasks WHERE id = ?", (ref,))
            if namespace == OUTCOME:
                self._store._drop_from_recall(TASK, int(ref))
        return len(gone)

    def _evict(self, db: sqlite3.Connection, namespace: str, bound: Limits) -> None:
        """Least recently used first, until the namespace is within both of its bounds."""
        while True:
            entries, size = db.execute("SELECT entries, bytes FROM task_totals WHERE namespace = ?",
                                       (namespace,)).fetchone()
            if entries <= bound.max_entries[namespace] and size <= bound.max_bytes[namespace]:
                return
            if not self._drop(db, "id = (SELECT id FROM tasks WHERE namespace = ? ORDER BY used_at, id LIMIT 1)",
                              (namespace,)):
                return logger.warning("[TaskMemory] %s counts %d entries and holds none", namespace, entries)

    def _put(self, db: sqlite3.Connection, record: Record, bound: Limits, now: float) -> None:
        self._drop(db, "expires_at IS NOT NULL AND expires_at <= ?", (now,))
        ends = now + bound.working_ttl_s if record.namespace == WORKING else None
        ref = db.execute(
            "INSERT INTO tasks(namespace, key, task_id, at, used_at, expires_at, text, bytes, provenance, egress_class) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(namespace, key) DO UPDATE SET at = excluded.at, "
            "used_at = excluded.used_at, expires_at = excluded.expires_at, text = excluded.text, "
            "bytes = excluded.bytes, provenance = excluded.provenance RETURNING id",
            (record.namespace, record.key, record.task_id, now, now, ends, record.text,
             len(record.text.encode("utf-8")), record.provenance, record.egress_class)).fetchone()[0]
        if record.namespace == OUTCOME:
            self._store._drop_from_recall(TASK, int(ref))
            self._store._index(TASK, int(ref), record.text)
        self._evict(db, record.namespace, bound)

    def _keep(self, record: Record, bound: Limits, now: float) -> bool:
        why = refused(record, bound.max_record_bytes)
        if why:
            logger.info("[TaskMemory] a %s record was not kept: %s", record.namespace, why)
            return False
        self._atomically(lambda db: self._put(db, record, bound, now))
        return True

    def _finish(self, task_id: str, outcome: Optional[Record], bound: Limits, now: float) -> bool:
        why = refused(outcome, bound.max_record_bytes) if outcome is not None else "there is none"

        def change(db: sqlite3.Connection) -> None:
            self._drop(db, "task_id = ? AND namespace = ?", (task_id, WORKING))
            if not why:
                self._put(db, outcome, bound, now)      # type: ignore[arg-type]
        self._atomically(change)
        if why and outcome is not None:
            logger.info("[TaskMemory] an outcome was not kept: %s", why)
        return not why

    def _working(self, task_id: str, now: float) -> List[Dict[str, Any]]:
        rows = self._store._conn().execute(
            "SELECT key, text, provenance FROM tasks WHERE task_id = ? AND namespace = ? AND expires_at > ? "
            "ORDER BY id", (task_id, WORKING, now)).fetchall()
        return [{"goal_revision": json.loads(key)[1], "step_id": json.loads(key)[2], "text": text,
                 "provenance": provenance} for key, text, provenance in rows]

    # -- the async face ---------------------------------------------------------------
    async def _bounded(self, seconds: float, fn: Callable[..., Any], *args: Any) -> Any:
        """*fn* on the worker, waited for at most *seconds*. One already queued
        still runs, whole: the caller stops waiting, the write is not cut."""
        return await asyncio.wait_for(asyncio.shield(self._store._run(fn, *args)), timeout=seconds)

    async def _write(self, fn: Callable[..., bool], *args: Any) -> bool:
        from backend.core.voice_memory import enabled
        if not enabled() or self._store._closing:
            return False
        try:
            bound = limits()
            return await self._bounded(bound.write_timeout_s, fn, *args, bound, time.time())
        except asyncio.TimeoutError:
            logger.warning("[TaskMemory] the write is slow; the task goes on without waiting for it")
        except Exception as exc:  # noqa: BLE001 -- a task never fails on its memory
            logger.warning("[TaskMemory] not written: %r", exc)
        return False

    async def keep(self, record: Record) -> bool:
        """Keep *record*, replacing the one of the same key. Whether it is known to be kept."""
        return await self._write(self._keep, record)

    async def finish(self, task_id: str, outcome: Optional[Record] = None) -> bool:
        """*task_id* ended (or was cancelled: no *outcome*): its scratchpad goes
        and its outcome is kept, as one change."""
        return await self._write(self._finish, task_id, outcome)

    async def working(self, task_id: str) -> List[Dict[str, Any]]:
        """What the steps of a running task have kept. Raises when it cannot be read in time."""
        return await self._bounded(limits().query_timeout_s, self._working, task_id, time.time())

    async def reached(self, task_id: str, step: str) -> bool:
        """*task_id* reached *step*: its name only, never what it read or did."""
        return await self.keep(Record(task_id, step, TOOL_OUTPUT, ALLOWED, WORKING, step_id=step))

    async def ended(self, task_id: str, came_to: Optional[Tuple[str, bool, int]]) -> bool:
        """*task_id* ended with *came_to* (goal, whether it worked, actions), or was
        cancelled (None). Its messages and errors are not kept: they may quote the
        screen, and nothing says whether those words may leave this Mac."""
        if came_to is None:
            return await self.finish(task_id)
        goal, worked, actions = came_to
        ending = f"{'Done' if worked else 'Not done'}, after {actions} actions. Goal: "
        try:
            room = limits().max_record_bytes - len(ending.encode("utf-8"))
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("[TaskMemory] its policy cannot be read: %r", exc)
            return False
        return await self.finish(task_id, Record(task_id, ending + clipped(goal, room), TOOL_OUTPUT, ALLOWED))

    async def notes_for(self, goal: str, most: int) -> str:
        """What earlier tasks like *goal* came to, for a prompt; "" when there is
        nothing or it cannot be read in time."""
        from backend.core.voice_memory import enabled, notes_text
        if not enabled() or self._store._closing:
            return ""
        try:
            asked = self._store.recall(goal, k=most, kinds=(TASK,))
            return notes_text(await asyncio.wait_for(asked, timeout=limits().query_timeout_s))
        except Exception as exc:  # noqa: BLE001 -- a task never fails on its memory
            logger.warning("[TaskMemory] earlier tasks not read: %r", exc)
            return ""


def get_task_memory() -> TaskMemory:
    from backend.core.voice_memory import get_voice_memory
    return TaskMemory(get_voice_memory())


__all__ = ["ALLOWED", "LOCAL_ONLY", "Limits", "OUTCOME", "PROVENANCES", "Record", "SCHEMA", "TASK", "TOOL_OUTPUT",
           "TaskMemory", "UNTRUSTED_SCREEN", "USER_VERIFIED", "WORKING", "clipped", "get_task_memory", "least_trusted",
           "limits", "refused"]
