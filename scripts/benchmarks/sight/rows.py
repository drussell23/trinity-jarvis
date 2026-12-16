"""rows -- ``sight_bench.v1``: one row format for every level (and, later, every sense).

One run is one file, ``<data>/bench/sight/<run id>.jsonl``, created new at
0600 (it says which apps were open and what the machine was doing). Its rows:

``run``
    The header: the Mac, its power and thermal state, the apps open (names
    and sizes only), the display, and every policy value the run used
    (:mod:`host`).
``sample``
    One measurement. ``what`` says of what (a frame, a capture case, a
    reading, a model's answer); ``scenario`` and ``case`` say under which
    conditions; ``provider_path`` which way a model was reached ("" when
    none was); ``stages`` are monotonic nanoseconds on ONE clock (the frame
    ring's, which is ``time.monotonic_ns()``: tests/core/
    test_ring_one_clock_native.py); ``sizes`` are bytes and pixels;
    ``metrics`` are the numbers a summary takes quantiles of; ``outcome`` is
    what happened; ``cost_usd`` is what it cost where it cost anything.
``end``
    How the run ended (``outcome``: ok, capped, refused, failed, stopped, or one of
    ``validity.INVALID``: it ran, and did not measure what it says).

Every row also carries the run's id, the git commit, the level and the
condition, so rows of several runs can be put in one table.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import json
import os
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional

SCHEMA = "sight_bench.v1"
KINDS = ("run", "sample", "end")
OUTCOMES = ("ok", "capped", "refused", "failed", "stopped", "invalid_env", "invalid_blackout", "invalid_incomplete")


def folder() -> Path:
    """Where runs are kept on this machine (made 0700 if missing)."""

    return state_dirs.get().ensure("data", "bench", "sight")


def new_run_id(now: Optional[datetime] = None) -> str:
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{uuid.uuid4().hex[:6]}"


class Run:
    """One run's file, open for appending."""

    def __init__(self, path: Path, *, run_id: str, commit: str, level: int, condition: str) -> None:
        from backend.core.sovereign_observer.capture import create_private

        self.path, self.run_id = Path(path), run_id
        self._common = {"schema": SCHEMA, "run": run_id, "commit": commit, "level": int(level),
                        "condition": condition}
        self._fd: Optional[int] = create_private(str(self.path))      # new, 0600; never an existing file
        self.ended = ""

    @classmethod
    def open(cls, *, level: int, condition: str, commit: str, into: Optional[Path] = None) -> "Run":
        run_id = new_run_id()
        return cls((into or folder()) / f"{run_id}.jsonl", run_id=run_id, commit=commit, level=level,
                   condition=condition)

    def row(self, kind: str, **fields: Any) -> Dict[str, Any]:
        """Append one row; returns it. A row after the end, or of an unknown kind, is refused."""
        if kind not in KINDS:
            raise ValueError(f"a {SCHEMA} row is one of {KINDS}, not {kind!r}")
        if self._fd is None:
            raise ValueError(f"run {self.run_id} has ended ({self.ended}): no more rows")
        row = {**self._common, "kind": kind, "t_ns": time.monotonic_ns(), **fields}
        os.write(self._fd, (json.dumps(row, separators=(",", ":"), sort_keys=True) + "\n").encode())
        return row

    def sample(self, what: str, *, scenario: str = "", case: Optional[Mapping[str, Any]] = None,
               provider_path: str = "", stages: Optional[Mapping[str, int]] = None,
               sizes: Optional[Mapping[str, Any]] = None, metrics: Optional[Mapping[str, Any]] = None,
               outcome: str = "ok", cost_usd: Optional[float] = None, **more: Any) -> Dict[str, Any]:
        return self.row("sample", what=what, scenario=scenario, case=dict(case or {}), provider_path=provider_path,
                        stages=dict(stages or {}), sizes=dict(sizes or {}), metrics=dict(metrics or {}),
                        outcome=outcome, cost_usd=cost_usd, **more)

    def end(self, outcome: str, why: str = "") -> None:
        """The last row, then the file is closed. Said once: a second end changes nothing."""
        if self._fd is None:
            return
        if outcome not in OUTCOMES:
            raise ValueError(f"a run ends as one of {OUTCOMES}, not {outcome!r}")
        self.row("end", outcome=outcome, why=why)
        os.close(self._fd)
        self._fd, self.ended = None, outcome


def load(path: Any) -> List[Dict[str, Any]]:
    """A run's rows. A line of another schema, or one that is not a row, is an error naming it."""
    found: List[Dict[str, Any]] = []
    with open(path, encoding="utf-8") as lines:
        for number, line in enumerate(lines, 1):
            if not line.strip():
                continue
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("schema") != SCHEMA or row.get("kind") not in KINDS:
                raise ValueError(f"{path}:{number} is not a {SCHEMA} row")
            found.append(row)
    return found


def of_kind(found: Iterable[Mapping[str, Any]], kind: str) -> List[Mapping[str, Any]]:
    return [row for row in found if row.get("kind") == kind]
