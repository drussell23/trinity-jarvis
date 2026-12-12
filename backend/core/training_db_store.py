"""Canonical private SQLite store for ``jarvis_training.db`` (StateDirs 0700/0600).

Eliminates three divergent hardcoded paths across the autonomy stack and stops
mutating a tracked ``data/training_db/jarvis_training.db`` inside the Git
working tree (which dirtied the repository and blocked ``git reset --keep``
during ``landing_apply`` rollbacks).

 Guarantees:
  * **Single path authority**: explicit ``JARVIS_TRAINING_DB`` /
    ``JARVIS_TRAINING_DB_PATH`` env var if set, else
    ``state_dirs.get().data_dir / "training_db" / "jarvis_training.db"``.
  * **Owner-only permissions**: directory narrowed/created at ``0700``
    (:func:`state_dirs.private_dir`), DB and any ``-wal`` / ``-shm`` sidecars
    narrowed/created at ``0600`` (:func:`state_dirs.private_file`).
  * **Zero data loss migration**: when the private DB does not yet exist and a
    non-empty legacy checkout DB is present, copies it atomically via SQLite's
    online ``Connection.backup()`` into an exclusive ``0600`` temporary file
    before ``os.replace()``.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import tempfile
from pathlib import Path
from typing import Iterable, List, Optional

logger = logging.getLogger("JARVIS.TrainingDbStore")

_ENV_KEYS = ("JARVIS_TRAINING_DB", "JARVIS_TRAINING_DB_PATH")


def _state_dirs_mod():
    try:
        from backend.core import state_dirs
    except ModuleNotFoundError:
        from core import state_dirs  # type: ignore[no-redef]
    return state_dirs


def default_training_db_path() -> Path:
    """Resolve the canonical ``jarvis_training.db`` location without touching disk."""
    for env_key in _ENV_KEYS:
        raw = (os.environ.get(env_key, "") or "").strip()
        if raw:
            return Path(raw).expanduser()
    sd = _state_dirs_mod()
    return sd.get().data_dir / "training_db" / "jarvis_training.db"


def _default_legacy_candidates(extra: Optional[Iterable[Path]] = None) -> List[Path]:
    if extra is not None:
        return [Path(item) for item in extra if item is not None]
    repo_root = Path(__file__).resolve().parents[2]
    candidates: List[Path] = [
        repo_root / "data" / "training_db" / "jarvis_training.db",
        Path.home() / "Documents" / "repos" / "JARVIS-AI-Agent" / "data" / "training_db" / "jarvis_training.db",
    ]
    deduped: List[Path] = []
    for p in candidates:
        if p not in deduped:
            deduped.append(p)
    return deduped


def _narrow_sqlite_sidecars(db_path: Path) -> None:
    if not hasattr(os, "chmod"):
        return
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = Path(f"{db_path}{suffix}")
        try:
            if sidecar.exists():
                os.chmod(sidecar, 0o600)
        except OSError:
            continue


def ensure_private_training_db(
    path: Optional[Path] = None,
    *,
    legacy_candidates: Optional[Iterable[Path]] = None,
) -> Path:
    """Ensure ``path`` (default :func:`default_training_db_path`) exists at ``0600``
    inside a ``0700`` parent directory, migrating rows once from any non-empty
    legacy DB if ``path`` does not yet exist.
    """
    sd = _state_dirs_mod()
    target = Path(path).expanduser() if path is not None else default_training_db_path()
    sd.private_dir(target.parent)

    target_nonempty = False
    try:
        target_nonempty = target.is_file() and target.stat().st_size > 0
    except OSError:
        target_nonempty = False

    if not target_nonempty:
        for legacy in _default_legacy_candidates(legacy_candidates):
            try:
                if legacy.resolve() == target.resolve():
                    continue
                if not legacy.is_file() or legacy.stat().st_size == 0:
                    continue
            except OSError:
                continue

            fd, tmp_name = tempfile.mkstemp(
                prefix=".jarvis_training-",
                suffix=".db.tmp",
                dir=str(target.parent),
            )
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                if hasattr(os, "chmod"):
                    os.chmod(tmp_path, 0o600)
                src_conn = sqlite3.connect(f"file:{legacy}?mode=ro", uri=True)
                dst_conn = sqlite3.connect(str(tmp_path))
                try:
                    src_conn.backup(dst_conn)
                finally:
                    dst_conn.close()
                    src_conn.close()
                os.replace(tmp_path, target)
                logger.info(
                    "[TrainingDbStore] Migrated legacy training DB %s -> %s (0600)",
                    legacy,
                    target,
                )
                break
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "[TrainingDbStore] Legacy DB migration skipped from %s: %s",
                    legacy,
                    exc,
                )
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    sd.private_file(target)
    _narrow_sqlite_sidecars(target)
    return target


__all__ = [
    "default_training_db_path",
    "ensure_private_training_db",
]
