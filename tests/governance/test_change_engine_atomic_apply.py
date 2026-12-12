"""APPLY writes atomically (O+V paper §104.5, defect 1).

``ChangeEngine`` used to call ``target.write_text(signed_content)``: open with
truncation, then write. A process killed between the two left a truncated
file. The write now goes through ``durable_io.atomic_write_text``: a temp file
beside the target, flushed and fsynced, renamed over it, the directory
fsynced. These tests stop the write at the rename (a kill at the worst point)
and check the original survives, and that the file keeps what an in-place
write kept: its permission bits, and a symlink stays a symlink. The rollback
path (``RollbackArtifact.apply``) is held to the same contract.
"""
from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path

import pytest

from backend.core.ouroboros.governance import durable_io
from backend.core.ouroboros.governance.change_engine import (
    ChangeEngine,
    ChangeRequest,
    RollbackArtifact,
)
from backend.core.ouroboros.governance.ledger import OperationLedger
from backend.core.ouroboros.governance.risk_engine import ChangeType, OperationProfile

ORIGINAL = "x = 0\n"


def _engine(tmp_path: Path) -> ChangeEngine:
    return ChangeEngine(project_root=tmp_path, ledger=OperationLedger(storage_dir=tmp_path / "ledger"))


def _request(target: Path, content: str, op_id: str) -> ChangeRequest:
    return ChangeRequest(
        goal="atomic apply test",
        target_file=target,
        proposed_content=content,
        profile=OperationProfile(
            files_affected=[target], change_type=ChangeType.MODIFY, blast_radius=1,
            crosses_repo_boundary=False, touches_security_surface=False,
            touches_supervisor=False, test_scope_confidence=1.0,
        ),
        op_id=op_id,
    )


def _target(tmp_path: Path, mode: int = 0o644) -> Path:
    (tmp_path / "src").mkdir(exist_ok=True)
    target = tmp_path / "src" / "app.py"
    target.write_text(ORIGINAL, encoding="utf-8")
    os.chmod(target, mode)
    return target


def _temps(directory: Path):
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(".tmp"))


class _Killed(BaseException):
    """Stands in for the process dying: not an Exception, so nothing on
    the way out can treat it as an ordinary, recoverable failure."""


def _kill_at_rename(monkeypatch):
    def _die(*_a, **_k):
        raise _Killed("killed at the rename")
    monkeypatch.setattr(durable_io, "_replace_tolerating_readers", _die)


def test_a_write_killed_before_the_rename_leaves_the_original_whole(tmp_path, monkeypatch):
    target = _target(tmp_path)
    _kill_at_rename(monkeypatch)
    with pytest.raises(_Killed):
        asyncio.run(_engine(tmp_path).execute(_request(target, "x = 1\n" * 500, "op-kill")))
    assert target.read_text(encoding="utf-8") == ORIGINAL
    assert _temps(target.parent) == []          # the temp is cleaned up


def test_apply_replaces_through_a_synced_temp_in_the_same_directory(tmp_path, monkeypatch):
    target = _target(tmp_path)
    seen = {"replace": [], "dir_sync": [], "file_sync": 0}
    real_replace, real_dir, real_file = (
        durable_io._replace_tolerating_readers, durable_io.fsync_dir, durable_io.fsync_file,
    )

    def _replace(tmp, dst):
        seen["replace"].append((Path(tmp), Path(dst)))
        real_replace(tmp, dst)

    def _dir(path):
        seen["dir_sync"].append(Path(path))
        real_dir(path)

    def _file(fd):
        seen["file_sync"] += 1
        real_file(fd)

    monkeypatch.setattr(durable_io, "_replace_tolerating_readers", _replace)
    monkeypatch.setattr(durable_io, "fsync_dir", _dir)
    monkeypatch.setattr(durable_io, "fsync_file", _file)
    res = asyncio.run(_engine(tmp_path).execute(_request(target, "x = 1\n", "op-sync")))
    assert res.success is True
    assert "x = 1" in target.read_text(encoding="utf-8")
    assert seen["file_sync"] >= 1
    (tmp, dst), = [r for r in seen["replace"] if r[1] == target]
    assert tmp.parent == target.parent and tmp != target
    assert target.parent in seen["dir_sync"]
    assert _temps(target.parent) == []


@pytest.mark.parametrize("mode", [0o755, 0o640, 0o600])
def test_apply_keeps_the_files_permission_bits(tmp_path, mode):
    target = _target(tmp_path, mode)
    res = asyncio.run(_engine(tmp_path).execute(_request(target, "x = 1\n", "op-mode")))
    assert res.success is True
    assert stat.S_IMODE(target.stat().st_mode) == mode


def test_a_new_file_gets_the_mode_open_would_give_it(tmp_path):
    (tmp_path / "src").mkdir()
    target = tmp_path / "src" / "fresh.py"
    umask = os.umask(0o022)
    try:
        res = asyncio.run(_engine(tmp_path).execute(_request(target, "x = 1\n", "op-new")))
    finally:
        os.umask(umask)
    assert res.success is True
    assert stat.S_IMODE(target.stat().st_mode) == 0o644      # not mkstemp's 0o600


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_a_symlinked_target_is_written_through_and_stays_a_link(tmp_path):
    real = _target(tmp_path)
    link = tmp_path / "src" / "link.py"
    link.symlink_to(real.name)
    res = asyncio.run(_engine(tmp_path).execute(_request(link, "x = 1\n", "op-link")))
    assert res.success is True
    assert link.is_symlink()
    assert "x = 1" in real.read_text(encoding="utf-8")


# ---------------------------------------------------------------- rollback


def test_rollback_restores_atomically_and_keeps_the_mode(tmp_path, monkeypatch):
    target = _target(tmp_path, 0o755)
    artifact = RollbackArtifact.capture(target)
    target.write_text("x = 99\n", encoding="utf-8")
    artifact.apply(target)
    assert target.read_text(encoding="utf-8") == ORIGINAL
    assert stat.S_IMODE(target.stat().st_mode) == 0o755
    # Killed mid-restore: the file it was restoring is still whole.
    target.write_text("x = 99\n", encoding="utf-8")
    _kill_at_rename(monkeypatch)
    with pytest.raises(_Killed):
        artifact.apply(target)
    assert target.read_text(encoding="utf-8") == "x = 99\n"
    assert _temps(target.parent) == []


# ------------------------------------------------------------ durable_io


def test_atomic_write_text_without_preserve_mode_is_unchanged(tmp_path):
    """Private state files keep mkstemp's 0o600: the default is untouched."""
    p = tmp_path / "state.json"
    p.write_text("{}")
    os.chmod(p, 0o644)
    durable_io.atomic_write_text(p, '{"a": 1}')
    assert stat.S_IMODE(p.stat().st_mode) == 0o600


def test_preserve_mode_cleans_up_when_the_write_itself_fails(tmp_path):
    p = tmp_path / "f.txt"
    p.write_text("old")
    with pytest.raises(UnicodeEncodeError):
        durable_io.atomic_write_text(p, "new \udc80", preserve_mode=True)
    assert p.read_text() == "old"
    assert _temps(tmp_path) == []
