"""runs -- a measured run's folder: ``<data>/bench/body/<run id>/`` (0700, files 0600).

``run.json``: what was asked, the preflight, the kernel's pid (``start`` becomes the kernel: same pid)
and when it began. The rest are rows: ``phases``, ``compressed`` (the guide's), ``imports``,
``loop-stalls`` (written inside JARVIS).
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Mapping

from scripts.benchmarks.sight.rows import new_run_id
from scripts.benchmarks.sight.settings import Refused

HEAD = "run.json"


def root() -> Path:
    from backend.core import state_dirs

    return state_dirs.get().ensure("data", "bench", "body")


def create(head: Mapping[str, Any]) -> Path:
    from backend.core.sovereign_observer.capture import create_private

    here = root() / new_run_id()
    here.mkdir(mode=0o700)
    fd = create_private(str(here / HEAD))
    try:
        os.write(fd, json.dumps(dict(head), indent=1).encode())
    finally:
        os.close(fd)
    return here


def head(run: Path) -> Dict[str, Any]:
    try:
        return json.loads((run / HEAD).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Refused(f"{run} is not a measured run: {exc}") from None


def find(name: str = "") -> Path:
    """The run called *name*, or the newest."""
    if name:
        return root() / name
    kept = sorted(path for path in root().iterdir() if (path / HEAD).is_file())
    if not kept:
        raise Refused("no measured run yet: begin one with `start`")
    return kept[-1]


def rows(path: Path) -> List[Dict[str, Any]]:
    """The rows of a file and of the older one it was turned over to; none when it is not there."""
    from backend.core.turn_trace import ring_records

    return ring_records(path)


def add(run: Path, name: str, row: Mapping[str, Any]) -> None:
    from backend.core.gc_timing import append
    from backend.core.measured_run import positive, section

    append(run / f"{name}.jsonl", [dict(row)], int(positive(section("queue"), "max_bytes")["max_bytes"]))
