"""
bounded_ledger - a small owner-only record file, bounded by count and age, written durably off the loop.

The shape two hearing ledgers share (``recognition_ledger``: what the
recogniser nearly heard; ``hearing_outcomes``: how an unsure hearing turned
out): records are dicts carrying their own ``at`` (unix seconds); the file is
``{"schema": ..., "records": [...]}``, written whole and atomically
(``durable_io.atomic_write_text``: owner-only 0600, synced); it is bounded by
the caller's policy (``max_records``, ``max_age_s``) on every write and read,
oldest first out. An unreadable file starts empty. One lock per ledger: a
write BLOCKS (call it off the loop); a read is from memory while the file is
the one held.

A ledger is written by one process (the runtime's sense) and may be read by
another (O+V's sense sensor, Senses -> O+V safeguard 1): what is held is
known by the file's identity when it was read or written (its inode, size
and modification time), and read again when the file on disk is no longer
that one -- a reader in another process sees each new record, and the
writer never re-reads its own write.

Every public method NEVER raises, but ``bounds_of`` (a policy that does not
hold is its ledger's to say).
"""
from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional

logger = logging.getLogger(__name__)


class BoundedLedger:
    """*schema*: the file's schema name. *path*: where it lives, asked at
    each use (a test or a moved data dir is honoured). *bounds*: the
    policy's ``{"max_records", "max_age_s"}`` now, or None when it does not
    hold (nothing is written; what is held is read unbounded)."""

    def __init__(self, schema: str, path: Callable[[], Path],
                 bounds: Callable[[], Optional[Mapping[str, Any]]]) -> None:
        self.schema = schema
        self._path = path
        self._bounds = bounds
        self._lock = threading.Lock()
        self._loaded = False
        self._records: List[Dict[str, Any]] = []
        #: The file's identity when what is held was read or written (None: no file).
        self._held: Optional[tuple] = None

    @staticmethod
    def bounds_of(declared: Any) -> Dict[str, Any]:
        """A policy section's ``max_records`` (a whole number) and
        ``max_age_s``, both above zero, as a ledger's bounds. RAISES
        ``ValueError`` when *declared* does not hold them: what an undeclared
        bound means is its ledger's to say."""
        if not isinstance(declared, Mapping):
            raise ValueError("no bounds are declared")
        found: Dict[str, float] = {}
        for name in ("max_records", "max_age_s"):
            value = declared.get(name)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 < value < float("inf"):
                raise ValueError(f"{name} is not a positive number")
            found[name] = float(value)
        if int(found["max_records"]) != found["max_records"]:
            raise ValueError("max_records is not a whole number")
        return {"max_records": int(found["max_records"]), "max_age_s": found["max_age_s"]}

    @staticmethod
    def _identity(path: Path) -> Optional[tuple]:
        """The file's identity now, or None when there is none."""
        try:
            found = path.stat()
        except OSError:
            return None
        return (found.st_ino, found.st_size, found.st_mtime_ns)

    def _load(self) -> None:
        path = self._path()
        now = self._identity(path)
        if self._loaded and now == self._held:
            return
        self._loaded, self._held, self._records = True, now, []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("records"), list):
                self._records = [r for r in data["records"]
                                 if isinstance(r, dict) and isinstance(r.get("at"), (int, float))
                                 and not isinstance(r.get("at"), bool)]
        except FileNotFoundError:
            pass
        except Exception:  # noqa: BLE001 -- an unreadable ledger starts empty
            logger.debug("[BoundedLedger] %s not read", self.schema, exc_info=True)

    @staticmethod
    def _bounded(records: List[Dict[str, Any]], bounds: Mapping[str, Any], now: float) -> List[Dict[str, Any]]:
        fresh = [r for r in records if now - float(r["at"]) <= float(bounds["max_age_s"])]
        return fresh[-int(bounds["max_records"]):]

    def keep(self, entry: Mapping[str, Any], *, now: Optional[float] = None) -> bool:
        """Add *entry* (a mapping that carries ``at``) and write the ledger.
        BLOCKS: call it off the loop. True when it was written; False for
        anything else, said nowhere -- a refusal is not a fault."""
        if not isinstance(entry, Mapping):
            return False
        bounds = self._bounds()
        at = entry.get("at")
        if bounds is None or isinstance(at, bool) or not isinstance(at, (int, float)):
            return False
        now = time.time() if now is None else now
        try:
            from backend.core.ouroboros.governance.durable_io import atomic_write_text
            with self._lock:
                self._load()
                self._records = self._bounded(self._records + [dict(entry)], bounds, now)
                data = json.dumps({"schema": self.schema, "records": self._records},
                                  separators=(",", ":"), sort_keys=True)
                path = self._path()
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_text(path, data)              # owner-only (0600), synced
                self._held = self._identity(path)          # its own write: never read back
            return True
        except Exception:  # noqa: BLE001
            logger.debug("[BoundedLedger] %s: record not kept", self.schema, exc_info=True)
            return False

    def records(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        """The records still inside the bounds, oldest first."""
        try:
            bounds = self._bounds()
            with self._lock:
                self._load()
                held = list(self._records)
            if bounds is None:
                return held
            return self._bounded(held, bounds, time.time() if now is None else now)
        except Exception:  # noqa: BLE001
            return []

    def reset(self) -> None:
        """Forget what is held in memory (the file is read again next use)."""
        with self._lock:
            self._loaded = False
            self._records = []
            self._held = None


__all__ = ["BoundedLedger"]
