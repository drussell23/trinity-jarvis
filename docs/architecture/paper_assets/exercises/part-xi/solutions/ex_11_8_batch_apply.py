"""Reference solution for Exercise 11.8."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

FANOUT_DENIAL_REASON = "POLICY_DENIED reason=apply_fanout_ceiling"
DEFAULT_MAX_FILES_PER_OP = 5

Engine = Callable[[str, str], Optional[str]]


@dataclass
class BatchResult:
    success: bool
    rolled_back: bool
    failed_index: Optional[int] = None
    error: Optional[str] = None
    restored: List[str] = field(default_factory=list)
    removed: List[str] = field(default_factory=list)


def iter_candidate_files(candidate: Dict[str, Any], multi_enabled: bool = True) -> List[Tuple[str, str]]:
    primary = (candidate.get("file_path", "") or "", candidate.get("full_content", "") or "")
    files = candidate.get("files") if multi_enabled else None
    if isinstance(files, list) and files:
        pairs: List[Tuple[str, str]] = []
        seen = set()
        for entry in files:
            if not isinstance(entry, dict):
                continue
            fp = str(entry.get("file_path", "") or "")
            fc = entry.get("full_content", "") or ""
            if not fp or not isinstance(fc, str) or fp in seen:
                continue  # exact-spelling dedup only: "a.py" and "./a.py" both survive
            seen.add(fp)
            pairs.append((fp, fc))
        if pairs:
            return pairs
    return [primary]


def resolve(root: str, fp: str) -> str:
    p = PurePosixPath(fp)
    return str(p if p.is_absolute() else PurePosixPath(root) / p)


def capture_snapshots(fs: Dict[str, bytes], exec_root: str, target_files: Iterable[str],
                      pairs: Iterable[Tuple[str, str]]) -> Dict[str, bytes]:
    targets = {str(f) for f in target_files}
    targets.update(fp for fp, _ in pairs if fp)
    # Bytes, not text: the real code reads text with errors="replace" and universal
    # newlines, so a restore from its snapshot is not byte-exact.
    return {f: fs[resolve(exec_root, f)] for f in targets if resolve(exec_root, f) in fs}


def apply_batch(fs: Dict[str, bytes], files: List[Tuple[str, str]], snapshots: Dict[str, bytes],
                engine: Engine, exec_root: str, max_files: Optional[int] = None) -> BatchResult:
    if max_files is not None and len(files) > max_files:
        return BatchResult(success=False, rolled_back=False, error=FANOUT_DENIAL_REASON)
    applied: List[Tuple[str, str]] = []
    for idx, (fp, fc) in enumerate(files):
        # The tree the engine writes: the execution root (the real code uses project_root here).
        target = resolve(exec_root, fp)
        try:
            err = engine(target, fc)
        except Exception as exc:  # noqa: BLE001 - an engine raise is a failed file
            err = f"change_engine_raise: {exc}"
        if err is None:
            applied.append((fp, target))
            continue
        res = BatchResult(success=False, rolled_back=False, failed_index=idx,
                          error=f"multi_file_apply failed on {fp} (file {idx + 1}/{len(files)}): {err or 'unknown'}")
        for done_fp, done_abs in applied:
            if done_fp in snapshots:
                fs[done_abs] = snapshots[done_fp]
                res.restored.append(done_fp)
            elif done_abs in fs:
                del fs[done_abs]  # created by this batch: undo the creation
                res.removed.append(done_fp)
        res.rolled_back = bool(res.restored or res.removed)
        return res
    return BatchResult(success=True, rolled_back=False)
