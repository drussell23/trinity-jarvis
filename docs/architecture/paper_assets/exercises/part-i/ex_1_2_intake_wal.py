"""Exercise 1.2 — the intake write-ahead log: fold, replay and compaction (§1.4).

§1.4: "The router saves the envelope to a file before doing anything else, so a crash cannot lose
it", and "Queued for later" is a WAL row that is not acked. The file is ``intake/wal.py``: an
append-only JSONL log in which a lease is born ``pending`` and later receives a status tombstone
(``acked`` or ``dead_letter``). Rebuild it so that your file and the real one are interchangeable.

Run the tests with
    pytest docs/architecture/paper_assets/exercises/part-i -k ex_1_2
Use only the standard library.

Record formats (one JSON object per line; ``wal.py:219-241``):

    envelope record: {"v": 1, "lease_id": L, "envelope": {...}, "status": "pending",
                      "ts_monotonic": float, "ts_utc": iso-8601 str}
    status record:   {"v": 1, "lease_id": L, "status": "acked" | "dead_letter",
                      "ts_monotonic": float, "ts_utc": iso-8601 str, "_type": "status_update"}

Simplifications: no cross-process ``flock`` (``wal.py:243-279``), and the clock is passed in.
"""
# (No "from __future__ import annotations": the loader does not register modules, and dataclass needs real annotations then.)

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

WAL_VERSION = 1                                        # wal.py:24
TERMINAL_STATUSES = frozenset({"acked", "dead_letter"})  # wal.py:25
DEFAULT_MAX_AGE_DAYS = 7                               # wal.py:48


@dataclass
class WALEntry:
    lease_id: str
    envelope_dict: Dict[str, Any]
    status: str
    ts_monotonic: float
    ts_utc: str


class WAL:
    def __init__(self, path: Path, max_age_days: int = DEFAULT_MAX_AGE_DAYS) -> None:
        """Remember the path and age limit; create the parent directory. Do not create the file."""
        raise NotImplementedError

    def append(self, entry: WALEntry) -> bool:
        """Append ``entry`` as an envelope record, flush and fsync.

        Return True iff the line reached disk; return False (never raise) when the entry cannot be
        serialised or the write fails. Serialise with ``json.dumps(record, default=str)``.
        """
        raise NotImplementedError

    def update_status(self, lease_id: str, status: str, *, ts_monotonic: float, ts_utc: str) -> None:
        """Append a status record. Raise ``ValueError`` BEFORE writing anything if ``status`` is not
        in ``TERMINAL_STATUSES`` (there is no way to write "pending" back)."""
        raise NotImplementedError

    def pending_entries(self) -> List[WALEntry]:
        """Fold the whole log; return the leases whose effective status is ``"pending"``.

        Rules (``wal.py:90-141``), one pass, O(number of lines):
        * a missing file gives ``[]``; blank lines and lines that are not valid JSON are skipped;
          records with an empty or missing ``lease_id`` are skipped;
        * a status record sets that lease's override to its ``status`` (default ``"pending"`` when
          the field is missing); the LAST status record for a lease wins, wherever it sits in the
          file, even before the lease's envelope record;
        * an envelope record (has an ``"envelope"`` key and is not a status record) sets the lease's
          entry; a later envelope record for the same lease replaces the earlier one's contents but
          the lease keeps the position of its first envelope record;
        * an override with no envelope record is ignored;
        * return entries in that position order (first envelope appearance).
        """
        raise NotImplementedError

    def compact(self, *, now_utc: datetime, now_monotonic: float) -> int:
        """Rewrite the log without old resolved lines; return how many lines were removed.

        Rules (``wal.py:143-213``):
        * a missing file gives 0 and creates nothing;
        * effective status of a lease = its LAST status record's status if it has any, else the
          status of its FIRST envelope record; a line whose lease has no effective status (including
          a line with no ``lease_id``) counts as ``"pending"``;
        * every line of a pending lease is kept, whatever its age;
        * any other line is kept iff its age is below ``max_age_days * 86400`` seconds, where the age
          is ``now_utc - fromisoformat(ts_utc.replace("Z", "+00:00"))``; if that raises ``ValueError``
          or ``TypeError`` (missing, malformed or timezone-naive ``ts_utc``), the age is
          ``now_monotonic - ts_monotonic`` (``ts_monotonic`` defaulting to ``now_monotonic``);
        * a line that is not valid JSON is removed (and counted); blank lines vanish uncounted;
        * kept lines keep their order and are written stripped, one per line, to a temporary file that
          is fsynced and then ``os.replace``d over the log, so a crash leaves the old or the new file.
        """
        raise NotImplementedError
