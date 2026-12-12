"""Exercise 11.8 — multi-file APPLY with batch rollback, done right (§63.2, §65.4).

Session W landed four files through ``GovernedOrchestrator._apply_multi_file_candidate``
(``governance/orchestrator.py:14950``): each file goes through the single-file ChangeEngine, and if
one fails, every file already applied in the batch is restored from a pre-apply snapshot. Rebuild
it over an in-memory filesystem, correcting two things the real helper gets wrong (see
``capture_snapshots`` and ``apply_batch``).

The filesystem is a dict from absolute POSIX path strings to file bytes. Fill in the functions. Run
    pytest docs/architecture/paper_assets/exercises/part-xi -k ex_11_8
Use only the standard library.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

# apply_flush_freeze.py:64 and :91-106.
FANOUT_DENIAL_REASON = "POLICY_DENIED reason=apply_fanout_ceiling"
DEFAULT_MAX_FILES_PER_OP = 5

#: engine(absolute_target, content) -> None on success, else an error string ("" allowed).
#: On success the engine has written the file; on failure it has undone its own file. It may raise.
Engine = Callable[[str, str], Optional[str]]


@dataclass
class BatchResult:
    success: bool
    rolled_back: bool
    failed_index: Optional[int] = None
    error: Optional[str] = None
    restored: List[str] = field(default_factory=list)   # file paths (as given) written back from a snapshot
    removed: List[str] = field(default_factory=list)    # file paths (as given) deleted because the batch created them


def iter_candidate_files(candidate: Dict[str, Any], multi_enabled: bool = True) -> List[Tuple[str, str]]:
    """``_iter_candidate_files`` (orchestrator.py:13568-13622), exactly.

    If ``multi_enabled`` and ``candidate["files"]`` is a non-empty list, return its usable entries in
    order: an entry must be a dict with a non-empty ``file_path`` (taken as ``str``) and a ``str``
    ``full_content`` (None counts as ""); a path already seen with the SAME spelling is skipped. If
    that leaves at least one pair, return it (the top-level ``file_path`` is then ignored).
    Otherwise return ``[(file_path or "", full_content or "")]`` from the top level.
    """
    raise NotImplementedError


def resolve(root: str, fp: str) -> str:
    """An absolute ``fp`` as is; a relative one joined to ``root`` with ``PurePosixPath`` (so
    ``./a.py`` and ``a.py`` resolve to the same path). Returned as ``str``."""
    raise NotImplementedError


def capture_snapshots(fs: Dict[str, bytes], exec_root: str, target_files: Iterable[str],
                      pairs: Iterable[Tuple[str, str]]) -> Dict[str, bytes]:
    """The pre-apply snapshots (phase_runners/slice4b_runner.py:754-770 on the default path;
    orchestrator.py:10509-10525 is the inline twin), keyed by path string as given.

    The targets are ``target_files`` plus every non-empty path in ``pairs``. A target whose resolved
    path (under ``exec_root``) exists in ``fs`` gets an entry; a missing one gets none, which later
    means "new in this batch". Correction 1: keep the exact BYTES. The real code keeps
    ``read_text(errors="replace")``, which loses CRLF line endings and invalid UTF-8.
    """
    raise NotImplementedError


def apply_batch(fs: Dict[str, bytes], files: List[Tuple[str, str]], snapshots: Dict[str, bytes],
                engine: Engine, exec_root: str, max_files: Optional[int] = None) -> BatchResult:
    """All-or-nothing apply of ``files`` (non-empty), in order. O(n) engine calls.

    * Fan-out guard: if ``max_files`` is not None and ``len(files) > max_files``, return
      ``BatchResult(False, False, error=FANOUT_DENIAL_REASON)`` before any engine call.
    * Each file's target is ``resolve(exec_root, fp)``. Correction 2: this is the tree the engine
      writes. The real helper computes the rollback target from ``project_root`` while the
      ChangeEngine redirects the write into the execution root.
    * The engine returning None means success. An error string, or an exception (error
      ``f"change_engine_raise: {exc}"``), means failure: stop, and for every previously applied file,
      in order, write its snapshot bytes back if ``fp in snapshots``, else delete it if it exists.
      The failed file itself is left to the engine. ``error`` is
      ``f"multi_file_apply failed on {fp} (file {i}/{n}): {err or 'unknown'}"`` (i is 1-based),
      ``failed_index`` is 0-based, and ``rolled_back`` is True iff something was restored or removed.
    * All succeed: ``BatchResult(True, False)``.
    """
    raise NotImplementedError
