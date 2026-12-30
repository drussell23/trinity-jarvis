"""
backlog_store - ``.jarvis/backlog.json`` read and changed by one rule, across processes.

WHY
---
The backlog is O+V's inbox: an operator's goal that could not be dispatched
at once is filed there, and the organism's Backlog sensor collects it -- in
whichever process O+V runs, now or at its next start. Two things were wrong
with how it was written:

* Every writer read the file, changed the list and wrote it back with no lock
  (``_append_to_backlog_json``). The cockpit, the Coding Council's front door
  (in the JARVIS backend) and the sensor (in ``ov``) are different processes:
  two of them at once lost one of the writes.
* Nothing wrote back that an entry had been TAKEN. The sensor remembered it in
  memory only (``_seen_task_ids``), so every start of ``ov`` collected every
  operator goal ever filed, again; and a request filed twice was two goals.

WHAT
----
:func:`update` is the one read-change-write: an exclusive advisory lock on a
sibling lock file for the duration, then a durable atomic replace
(``durable_io``). :func:`mark_taken` records that intake has an entry (status
``in_progress``, the operation's id, when, the verdict); :func:`pending_twin`
finds a pending entry asking for the same thing (:func:`normalized_goal`:
case, spacing and the punctuation around it do not make a different goal).

NEVER raises: a backlog that cannot be read or written is reported as such
to the caller, which says so.
"""
from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

#: An entry intake has taken (``mark_taken``): not offered again.
STATUS_TAKEN = "in_progress"
STATUS_PENDING = "pending"

_EDGE_PUNCTUATION = re.compile(r"^[\W_]+|[\W_]+$", re.UNICODE)


def normalized_goal(text: Any) -> str:
    """What a goal asks, for comparing two of them: Unicode-normalised,
    case-folded, runs of white space made one space, punctuation at either
    end dropped ("Add a weather command." == "add a  weather command")."""
    folded = unicodedata.normalize("NFKC", str(text or "")).casefold()
    return _EDGE_PUNCTUATION.sub("", " ".join(folded.split()))


def lock_path(path: Path) -> Path:
    return path.with_name(path.name + ".lock")


@contextlib.contextmanager
def _exclusive(path: Path) -> Iterator[None]:
    """Hold the backlog's advisory lock (a sibling file, so the atomic
    replace of the backlog itself never drops it)."""
    from backend.core import portable_fcntl

    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(lock_path(path)), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        portable_fcntl.flock(fd, portable_fcntl.LOCK_EX)
        try:
            yield
        finally:
            portable_fcntl.flock(fd, portable_fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _read(path: Path) -> List[Any]:
    """The backlog's list. One that is not a JSON list is moved aside
    (``backlog.json.unreadable-<time>-<ns>``) and the backlog starts again empty:
    nothing in it is lost, and filing still works."""
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    try:
        parsed = json.loads(raw) if raw.strip() else []
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, list):
        return parsed
    # Unique to the nanosecond: an earlier one kept aside is never replaced.
    aside = path.with_name(f"{path.name}.unreadable-{time.strftime('%Y%m%dT%H%M%S')}-{time.time_ns()}")
    os.replace(path, aside)
    logger.warning("[BacklogStore] %s was not a JSON list: kept as %s, the backlog starts again", path, aside.name)
    return []


def update(path: Path, change: Callable[[List[Any]], T]) -> Tuple[bool, Optional[T]]:
    """Read the backlog, let *change* alter its list in place (and answer
    something), write it back -- under the lock, durably. ``(False, None)``
    when it could not be read or written; a backlog that is not a JSON list
    is kept aside first (:func:`_read`), never overwritten. NEVER raises.
    BLOCKS."""
    from backend.core.ouroboros.governance.durable_io import atomic_write_text

    path = Path(path)
    try:
        with _exclusive(path):
            existed = path.exists()
            entries = _read(path)
            before = json.dumps(entries, sort_keys=True)
            answer = change(entries)
            if json.dumps(entries, sort_keys=True) != before or (existed and not path.exists()):
                atomic_write_text(path, json.dumps(entries, indent=2), preserve_mode=True)
                _announce(json.loads(before), entries)
            return True, answer
    except (OSError, ValueError) as exc:
        logger.warning("[BacklogStore] %s not updated: %s", path, exc)
        return False, None


def _by_task(entries: List[Any]) -> Dict[str, Dict[str, Any]]:
    return {str(e["task_id"]): e for e in entries if isinstance(e, dict) and e.get("task_id")}


def _announce(before: List[Any], after: List[Any]) -> None:
    """Say on the event spine what a write changed: each goal newly filed,
    each goal intake has now taken. Every writer goes through :func:`update`,
    so this is every change. An enqueue per event; NEVER raises."""
    try:
        from backend.core import event_spine
        from backend.core.ouroboros.governance import op_events
        was = _by_task(before)
        for task_id, entry in _by_task(after).items():
            status = str(entry.get("status") or STATUS_PENDING)
            data = {"task_id": task_id, "source": str(entry.get("source") or "")}
            said = str(entry.get("description") or task_id)
            if task_id not in was:
                event_spine.publish("backlog.filed", said, data=data)
            if status == STATUS_TAKEN and str(was.get(task_id, {}).get("status") or STATUS_PENDING) != STATUS_TAKEN:
                ref = op_events.known_ref(entry.get("op_id"))
                event_spine.publish("backlog.taken", said, refs=[ref] if ref else (),
                                    data=dict(data, op_id=str(entry.get("op_id") or "")))
    except Exception as exc:  # noqa: BLE001 -- the backlog is written whether or not it is announced
        logger.debug("[BacklogStore] change not announced: %s", exc)


def default_path(root: Optional[os.PathLike] = None) -> Path:
    """The backlog of the checkout at *root* (default: the working folder):
    the file intake's BacklogSensor reads and every filer writes."""
    return Path(root if root is not None else os.getcwd()) / ".jarvis" / "backlog.json"


def view(path: Path) -> Dict[str, Any]:
    """The backlog as every surface says it (the cockpit's hint line,
    ``/backlog``, the supervisor's report): how many goals wait, how many
    intake has taken, and the waiting ones, oldest first. Reads only: a
    backlog that is absent or unreadable is empty here and is not moved
    aside. NEVER raises. BLOCKS."""
    try:
        parsed = json.loads(Path(path).read_text(encoding="utf-8") or "[]")
    except (OSError, ValueError):
        parsed = []
    entries = [e for e in parsed if isinstance(e, dict)] if isinstance(parsed, list) else []
    waiting = [e for e in entries if str(e.get("status") or STATUS_PENDING) == STATUS_PENDING]
    taken = sum(1 for e in entries if str(e.get("status") or "") == STATUS_TAKEN)
    return {"pending": len(waiting), "in_progress": taken, "waiting": waiting}


def append(path: Path, entry: Dict[str, Any]) -> bool:
    """Add *entry* (the old ``_append_to_backlog_json``, under the lock)."""
    ok, _ = update(path, lambda entries: entries.append(entry))
    return ok


def pending_twin(entries: List[Any], *, source: str, description: str) -> Optional[Dict[str, Any]]:
    """A pending entry from *source* that asks what *description* asks."""
    want = normalized_goal(description)
    if not want:
        return None
    for entry in entries:
        if (isinstance(entry, dict) and entry.get("source") == source
                and str(entry.get("status") or STATUS_PENDING) == STATUS_PENDING
                and normalized_goal(entry.get("description")) == want):
            return entry
    return None


def mark_taken(path: Path, task_id: str, *, op_id: str, verdict: str) -> bool:
    """Intake has *task_id*'s goal (as *op_id*, answering *verdict*): it is
    in progress, and no start of the organism offers it again. True when
    the entry was found and recorded. NEVER raises. BLOCKS."""
    def change(entries: List[Any]) -> bool:
        for entry in entries:
            if isinstance(entry, dict) and entry.get("task_id") == task_id:
                entry.update({"status": STATUS_TAKEN, "op_id": op_id, "taken_verdict": verdict,
                              "taken_unix": time.time()})
                return True
        return False

    ok, found = update(path, change)
    return bool(ok and found)


__all__ = ["STATUS_PENDING", "STATUS_TAKEN", "append", "default_path", "lock_path", "mark_taken",
           "normalized_goal", "pending_twin", "update", "view"]
