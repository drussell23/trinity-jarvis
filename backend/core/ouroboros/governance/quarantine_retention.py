"""quarantine_retention - the boot-recovery quarantine is kept for a time, then archived, then let go.

The quarantine (``boot_recovery_quarantine``) holds the raw payload of every
operation boot recovery could not roll back. Nothing ever left it: by
2026-12-06 it held 2,584 records, most of them half a year old, and that
number is what ``/landings`` and the cockpit's header showed -- a count that
no longer said anything about this run.

This module is the retention the policy declares (``quarantine_retention``
in ``brain_selection_policy.yaml``):

* a record older than ``archive_after_s`` -- by the time in its own name,
  the one the storm breaker reads -- is MOVED whole (one ``os.replace``: never
  half a record, never a copy and a delete) to ``archive/<YYYY-MM>/`` inside
  the quarantine folder, private like the folder itself. It is out of the
  count and still on disk for the operator to read;
* an archived record older than ``purge_after_s`` is deleted (``null``: an
  archive is kept for good) -- before the pass archives anything, so a
  record is never archived and deleted in one pass;
* a pass moves and deletes at most ``batch_max`` records, and says how many
  it left for the next one.

What it never does: touch a record still inside the storm breaker's window
(the posture's ``quarantine_window_s`` -- archiving one would hide a storm),
a record whose name carries no time (its age is not known: it is counted
and left), or anything when the policy does not hold (said once per pass).

A pass is blocking file work: :func:`sweep_off_loop` runs it on a thread.
Two processes sweeping at once are safe: a record another pass already
moved is simply gone.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from backend.core.ouroboros.governance import boot_recovery_quarantine as quarantine

logger = logging.getLogger(__name__)

SECTION = "quarantine_retention"
ARCHIVE = "archive"


@dataclass(frozen=True)
class Settings:
    """``quarantine_retention``, validated."""

    enabled: bool
    archive_after_s: float
    purge_after_s: Optional[float]
    batch_max: int


@dataclass(frozen=True)
class Swept:
    """What one pass did. ``left`` are due and waiting for the next pass;
    ``undated`` carry no time in their name; ``failed`` could not be moved or deleted."""

    archived: int = 0
    purged: int = 0
    left: int = 0
    undated: int = 0
    failed: int = 0


def _positive(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < float("inf"):
        raise ValueError(f"{name} is not a number above zero")
    return float(value)


def parse(found: object) -> Settings:
    """*found* as :class:`Settings`. Raises ``ValueError`` / ``KeyError`` / ``TypeError``."""
    enabled = found["enabled"]                                              # type: ignore[index]
    if not isinstance(enabled, bool):
        raise ValueError("enabled is true or false")
    archive = _positive(found["archive_after_s"], "archive_after_s")       # type: ignore[index]
    purge = found["purge_after_s"]                                          # type: ignore[index]
    if purge is not None:
        purge = _positive(purge, "purge_after_s")
        if purge <= archive:
            raise ValueError("purge_after_s is not above archive_after_s: a record would be deleted unarchived")
    batch = found["batch_max"]                                              # type: ignore[index]
    if isinstance(batch, bool) or not isinstance(batch, int) or batch < 1:
        raise ValueError("batch_max is not a whole number of one or more")
    return Settings(enabled, archive, purge, batch)


def settings() -> Optional[Settings]:
    """The policy's retention, or None when it does not hold (nothing is swept, said)."""
    try:
        from backend.core import policy_file
        return parse(policy_file.section(SECTION))
    except Exception as exc:  # noqa: BLE001
        logger.warning("[QuarantineRetention] %s does not hold (%s: %s): nothing is archived or deleted",
                       SECTION, type(exc).__name__, exc)
        return None


def stamp(name: str) -> Optional[int]:
    """The time in a record's name (``<seconds>_<op>.json``), or None."""
    head = name.split("_", 1)[0]
    return int(head) if head.isascii() and head.isdigit() and "_" in name else None


def archive_dir() -> Path:
    return quarantine.quarantine_dir() / ARCHIVE


def _breaker_window_s() -> float:
    """The storm breaker's window, or 0 when none is declared."""
    try:
        bound = quarantine._bound()
        return float(bound[1]) if bound else 0.0
    except Exception:  # noqa: BLE001 - a posture that cannot be read is no breaker
        return 0.0


def _private(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    return folder


def _month(at: int) -> str:
    return datetime.fromtimestamp(at, tz=timezone.utc).strftime("%Y-%m")


def _archived_records() -> Iterator[Path]:
    folder = archive_dir()
    if not folder.is_dir():
        return
    for month in sorted(p for p in folder.iterdir() if p.is_dir()):
        yield from sorted(month.glob("*.json"), key=lambda p: p.name)


def archived() -> int:
    """How many records are in the archive. NEVER raises: an archive that cannot be listed counts as none."""
    try:
        return sum(1 for _ in _archived_records())
    except Exception:  # noqa: BLE001
        return 0


def said() -> str:
    """What a header says of the quarantine, or "" when it holds nothing and nothing is archived."""
    held, kept = quarantine.count(), archived()
    if not held and not kept:
        return ""
    return f"quarantined {held}" + (f" ({kept} archived)" if kept else "")


def _due(now: float, found: Settings) -> Tuple[List[Tuple[int, Path]], int]:
    """``([(time, record)] old enough to archive, oldest first; how many carry no time)``."""
    older_than = max(found.archive_after_s, _breaker_window_s())
    due, undated = [], 0
    for path in quarantine._records():
        at = stamp(path.name)
        if at is None:
            undated += 1
        elif now - at > older_than:
            due.append((at, path))
    return sorted(due, key=lambda pair: (pair[0], pair[1].name)), undated


def _archive(at: int, path: Path) -> Optional[bool]:
    """Move one record to its month. True moved, None already gone, False failed (logged)."""
    try:
        os.replace(path, _private(_private(archive_dir()) / _month(at)) / path.name)
        return True
    except FileNotFoundError:
        return None
    except OSError as exc:
        logger.warning("[QuarantineRetention] %s was not archived (%s: %s)", path.name, type(exc).__name__, exc)
        return False


def _purge(now: float, found: Settings, room: int) -> Tuple[int, int, int]:
    """Delete up to *room* archived records past ``purge_after_s``: ``(deleted, left, failed)``."""
    if found.purge_after_s is None:
        return 0, 0, 0
    deleted = left = failed = 0
    for path in _archived_records():
        at = stamp(path.name)
        if at is None or now - at <= found.purge_after_s:
            continue
        if deleted + failed >= room:
            left += 1
            continue
        try:
            path.unlink()
            deleted += 1
        except FileNotFoundError:
            pass
        except OSError as exc:
            failed += 1
            logger.warning("[QuarantineRetention] %s was not deleted (%s: %s)", path.name, type(exc).__name__, exc)
    return deleted, left, failed


def _drop_empty_months() -> None:
    folder = archive_dir()
    if not folder.is_dir():
        return
    for month in folder.iterdir():
        try:
            if month.is_dir():
                month.rmdir()
        except OSError:
            pass                                            # not empty (or not ours to remove): kept


def _pass(now: float, found: Settings) -> Swept:
    """Delete from the archive first, then archive: what this pass archives
    is on disk until the next one at least, however old it is. Archiving has
    the first call on the pass's bound (it is what the count shows)."""
    due, undated = _due(now, found)
    taking = due[:found.batch_max]
    deleted, waiting, unlinked = _purge(now, found, found.batch_max - len(taking))
    if deleted:
        _drop_empty_months()
    moved = failed = 0
    for at, path in taking:
        done = _archive(at, path)
        moved += done is True
        failed += done is False
    return Swept(archived=moved, purged=deleted, left=len(due) - len(taking) + waiting,
                 undated=undated, failed=failed + unlinked)


def sweep(*, now: Optional[float] = None) -> Swept:
    """One retention pass over the quarantine. Blocking. NEVER raises."""
    try:
        found = settings()
        if found is None or not found.enabled:
            return Swept()
        did = _pass(time.time() if now is None else float(now), found)
    except Exception:  # noqa: BLE001 - retention never breaks a boot
        logger.warning("[QuarantineRetention] the pass did not finish", exc_info=True)
        return Swept()
    if did != Swept():
        logger.info("[QuarantineRetention] archived %d, deleted %d from the archive; %d left for the next pass, "
                    "%d without a time in their name, %d failed (%s)", did.archived, did.purged, did.left,
                    did.undated, did.failed, quarantine.quarantine_dir())
    return did


async def sweep_off_loop() -> Swept:
    """:func:`sweep` on a thread (it is file work). NEVER raises; a cancellation passes through."""
    try:
        return await asyncio.to_thread(sweep)
    except Exception:  # noqa: BLE001
        logger.debug("[QuarantineRetention] the pass was not run", exc_info=True)
        return Swept()


__all__ = ["ARCHIVE", "SECTION", "Settings", "Swept", "archive_dir", "archived", "parse", "said", "settings",
           "stamp", "sweep", "sweep_off_loop"]
