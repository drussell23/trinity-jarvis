"""Brings the stored code map up to date with the files of a repository, a few at a time.

Each batch is stored before the next is read and its trees are dropped with it, so
memory follows the batch and not the repository. A run that reaches its memory limit
stops there and says how many files are left: what it stored stays, and a fresh
process goes on with the rest. Python 3.9+, standard library and git only.

``python -m backend.core.code_map.refresh --db FILE --root REPOSITORY`` is one run, in
a program of its own: 0 when all is read, :data:`LEFT` when it is to be started again.
"""
from __future__ import annotations

import argparse
import logging
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Sequence

from backend.core.code_map import store

logger = logging.getLogger("JARVIS.CodeMap")
#: Exit codes, beside 0: files are left for the next run; git did not list them; the policy has no code map.
LEFT, NO_LISTING, SWITCHED_OFF = 3, 4, 78


class NoListing(RuntimeError):
    """git could not say which files there are; the stored map is left as it is."""


@dataclass(frozen=True)
class Bounds:
    """How much one run may take on (policy ``oracle.*``)."""
    batch_files: int
    batch_bytes: int
    max_mb: float
    list_timeout_s: float


@dataclass(frozen=True)
class Outcome:
    read: int
    removed: int
    left: int                   # files still to read: the memory limit was reached


@dataclass(frozen=True)
class _Seen:
    digest: str
    size: int


def sources(root: Path, timeout_s: float) -> List[str]:
    """Every Python file git knows or would add, from the repository's top."""
    command = ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.py"]
    try:
        done = subprocess.run(command, capture_output=True, timeout=timeout_s)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise NoListing(type(exc).__name__) from exc
    if done.returncode != 0:
        raise NoListing(f"git ended with {done.returncode}")
    return sorted({name for name in done.stdout.decode("utf-8", "surrogateescape").split("\0") if name})


def refresh(root: Path, writer: store.Writer, bounds: Bounds, used_mb: Callable[[], Optional[float]]) -> Outcome:
    """Read what changed, drop what is gone. *used_mb*: this process's memory, None when it cannot be told."""
    now = _seen(root, sources(root, bounds.list_timeout_s))
    changed, gone = writer.stale({path: seen.digest for path, seen in now.items()})
    writer.remove(gone)
    read = 0
    for batch in _batches(changed, now, bounds):
        writer.replace(_read(root, batch))
        read += len(batch)
        used = used_mb()
        if used is not None and used > bounds.max_mb:
            break
    left = len(changed) - read
    if not left:
        writer.mark_whole()
    return Outcome(read, len(gone), left)


def _content(root: Path, path: str) -> Optional[bytes]:
    """The file's bytes; None when it is not there, is a link, or cannot be read."""
    file = root / path
    try:
        return None if file.is_symlink() else file.read_bytes()
    except OSError:
        return None


def _seen(root: Path, paths: Sequence[str]) -> Dict[str, _Seen]:
    found = {}
    for path in paths:
        data = _content(root, path)
        if data is not None:
            found[path] = _Seen(store.digest(data), len(data))
    return found


def _read(root: Path, paths: Sequence[str]) -> Iterator[store.FileRead]:
    """One at a time, so that only what is being stored is held."""
    for path in paths:
        data = _content(root, path)
        if data is not None:    # gone since it was listed: the next run drops it
            yield store.read_file(path, data)


def _batches(paths: Sequence[str], seen: Dict[str, _Seen], bounds: Bounds) -> Iterator[List[str]]:
    """*paths* in order, each batch within both bounds; a file over the byte bound goes alone."""
    batch: List[str] = []
    size = 0
    for path in paths:
        if batch and (len(batch) >= bounds.batch_files or size + seen[path].size > bounds.batch_bytes):
            yield batch
            batch, size = [], 0
        batch.append(path)
        size += seen[path].size
    if batch:
        yield batch


def main(argv: Optional[Sequence[str]] = None) -> int:
    from backend.core.code_map import policy as cp
    from backend.core.import_ledger import footprint_reader
    from brainstem import parent_watch

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    parser = argparse.ArgumentParser(prog="code_map.refresh")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    asked, how = parser.parse_args(argv), cp.current()
    if how is None:
        return SWITCHED_OFF
    parent_watch.install()
    try:
        with store.Writer(asked.db, how.limits) as writer:
            outcome = refresh(asked.root, writer, how.bounds, footprint_reader())
    except NoListing as exc:
        logger.warning("[CodeMap] the files could not be listed: %s", exc)
        return NO_LISTING
    logger.info("[CodeMap] pid %s read %s, dropped %s, left %s", os.getpid(), outcome.read, outcome.removed,
                outcome.left)
    return LEFT if outcome.left else 0


if __name__ == "__main__":
    sys.exit(main())
