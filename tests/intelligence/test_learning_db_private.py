"""The learning database is owner-only (live 2026-11-28: ~/.jarvis/learning was
0755 and jarvis_learning.db 0644 -- every account on the Mac could read the
voice samples and what was said in them).

* ``state_dirs.private_dir`` / ``private_file``: a folder 0700 and a file 0600,
  created so from the first byte (never a world-readable moment) and an
  existing one narrowed.
* ``learning_database.create_sqlite_connection`` makes the database file
  owner-only before SQLite opens it, so the -wal / -shm SQLite creates beside
  it are owner-only too; an in-memory database has no file.
"""
from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path

import pytest

from backend.core import state_dirs
from backend.intelligence import learning_database as ld


def mode(path: Path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


@pytest.fixture(autouse=True)
def _permissive_umask():
    """Whatever the user's umask, the result is owner-only."""
    old = os.umask(0o022)
    yield
    os.umask(old)


def test_a_private_folder_is_created_and_narrowed_owner_only(tmp_path):
    made = state_dirs.private_dir(tmp_path / "a" / "b")
    assert made == tmp_path / "a" / "b" and mode(made) == 0o700 and mode(tmp_path / "a") == 0o700
    open_dir = tmp_path / "open"
    open_dir.mkdir(mode=0o755)
    os.chmod(open_dir, 0o755)
    state_dirs.private_dir(open_dir)
    assert mode(open_dir) == 0o700


def test_a_private_file_is_created_owner_only_and_an_existing_one_narrowed(tmp_path):
    new = state_dirs.private_file(tmp_path / "new.db")
    assert new.exists() and new.stat().st_size == 0 and mode(new) == 0o600
    old = tmp_path / "old.db"
    old.write_bytes(b"kept")
    os.chmod(old, 0o644)
    state_dirs.private_file(old)
    assert mode(old) == 0o600 and old.read_bytes() == b"kept"                # narrowed, never truncated


def test_a_new_database_and_the_files_sqlite_makes_beside_it_are_owner_only(tmp_path):
    path = tmp_path / "jarvis_learning.db"

    async def go():
        conn = await ld.create_sqlite_connection(str(path))
        await conn.execute("CREATE TABLE t (x)")
        await conn.execute("INSERT INTO t VALUES (1)")
        await conn.commit()
        sizes = {p.name: mode(p) for p in tmp_path.iterdir()}
        await conn.close()
        return sizes
    seen = asyncio.run(go())
    assert seen["jarvis_learning.db"] == 0o600
    assert {name: m for name, m in seen.items() if name.endswith(("-wal", "-shm"))} and \
        all(m == 0o600 for name, m in seen.items() if name.endswith(("-wal", "-shm")))


def test_an_existing_world_readable_database_and_its_wal_are_narrowed_on_open(tmp_path):
    path = tmp_path / "jarvis_learning.db"
    for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")):
        p.write_bytes(b"")
        os.chmod(p, 0o644)
    ld._private_sqlite_files(str(path))
    assert all(mode(p) == 0o600 for p in (path, Path(str(path) + "-wal"), Path(str(path) + "-shm")))


@pytest.mark.parametrize("path", [":memory:", "file:x?mode=memory", ""])
def test_a_database_with_no_file_makes_none(tmp_path, monkeypatch, path):
    monkeypatch.chdir(tmp_path)
    ld._private_sqlite_files(path)
    assert list(tmp_path.iterdir()) == []


def test_the_learning_database_folder_is_owner_only(tmp_path):
    folder = tmp_path / "learning"
    folder.mkdir(mode=0o755)
    os.chmod(folder, 0o755)
    ld._private_dir(folder)
    assert mode(folder) == 0o700
    source = Path(ld.__file__).read_text(encoding="utf-8")
    assert "_private_dir(self.db_dir)" in source and "self.db_dir.mkdir(" not in source
    assert "await asyncio.to_thread(_private_sqlite_files, path)" in source


def test_a_new_private_file_is_owner_only_from_its_first_byte(tmp_path, monkeypatch):
    """Created 0600 by the open itself -- never readable by others before a later chmod."""
    monkeypatch.setattr(state_dirs.os, "chmod", lambda *_a, **_k: None)
    assert mode(state_dirs.private_file(tmp_path / "born.db")) == 0o600
