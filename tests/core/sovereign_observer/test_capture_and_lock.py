"""Private, bounded capture files, and one observer per machine."""
from __future__ import annotations

import json
import os
import time

import pytest

from backend.core.sovereign_observer import lock
from backend.core.sovereign_observer.capture import PREFIX, SUFFIX, Capture, captures, create_private, prune

from .conftest import private


def test_a_capture_opens_where_the_os_has_no_fchmod(tmp_path, monkeypatch):
    """Windows: ``os.fchmod`` is missing there, and every capture failed on it."""
    monkeypatch.delattr(os, "fchmod", raising=False)
    os.close(create_private(str(tmp_path / "new")))
    with pytest.raises(FileExistsError):
        create_private(str(tmp_path / "new"))


def test_a_row_is_one_line_feed_on_every_os(tmp_path):
    fd = create_private(str(tmp_path / "new"))
    os.write(fd, b"{}\n")
    os.close(fd)
    assert (tmp_path / "new").read_bytes() == b"{}\n"


@pytest.mark.parametrize("umask", [0, 0o277])
def test_a_capture_is_0600_from_its_first_byte_whatever_the_umask(tmp_path, umask):
    old = os.umask(umask)
    try:
        c = Capture(str(tmp_path), max_active_mb=1, max_files=5, max_total_mb=10)
        path = c.open()
        c.write({"a": 1})
        c.close()
    finally:
        os.umask(old)
    assert private(path)
    assert [json.loads(line) for line in open(path)] == [{"a": 1}]


def test_an_existing_file_is_never_reused(tmp_path):
    path = tmp_path / f"{PREFIX}x{SUFFIX}"
    path.write_text("theirs")
    with pytest.raises(FileExistsError):
        create_private(str(path))
    assert path.read_text() == "theirs"


def test_past_the_active_bound_the_session_continues_in_a_new_part(tmp_path):
    c = Capture(str(tmp_path), max_active_mb=200 / (1024 * 1024), max_files=10, max_total_mb=10)
    first = c.open()
    for i in range(5):
        c.write({"i": i, "pad": "x" * 60})
    c.close()
    parts = captures(str(tmp_path))
    assert first == parts[0] and len(parts) == 2 and parts[-1] == c.path      # 3 rows cross 200 bytes
    rows = [json.loads(line)["i"] for path in parts for line in open(path)]
    assert rows == [0, 1, 2, 3, 4] and all(private(p) for p in parts)


def test_a_write_to_a_closed_capture_is_refused(tmp_path):
    c = Capture(str(tmp_path), 1, 1, 1)
    with pytest.raises(RuntimeError):
        c.write({})
    c.open()
    c.close()
    c.close()


def _old(tmp_path, name: str, size: int, age: int) -> str:
    path = tmp_path / f"{PREFIX}{name}{SUFFIX}"
    path.write_bytes(b"x" * size)
    os.utime(path, (time.time() - age, time.time() - age))
    return str(path)


def test_prune_keeps_at_most_the_file_count_oldest_first(tmp_path):
    a, b, c = _old(tmp_path, "a", 1, 30), _old(tmp_path, "b", 1, 20), _old(tmp_path, "c", 1, 10)
    (tmp_path / "unrelated.txt").write_text("kept")
    assert prune(str(tmp_path), c, max_files=2, max_total_bytes=1e9) == [a]
    assert captures(str(tmp_path)) == [b, c] and (tmp_path / "unrelated.txt").exists()


def test_prune_keeps_at_most_the_total_size_oldest_first(tmp_path):
    a, b, c = _old(tmp_path, "a", 400, 30), _old(tmp_path, "b", 400, 20), _old(tmp_path, "c", 400, 10)
    assert prune(str(tmp_path), c, max_files=10, max_total_bytes=800) == [a]
    assert prune(str(tmp_path), c, max_files=10, max_total_bytes=800) == []
    assert prune(str(tmp_path), c, max_files=10, max_total_bytes=799) == [b]


def test_prune_never_deletes_the_file_being_written(tmp_path):
    active = _old(tmp_path, "a", 5000, 30)
    other = _old(tmp_path, "b", 10, 20)
    assert prune(str(tmp_path), active, max_files=1, max_total_bytes=100) == [other]
    assert captures(str(tmp_path)) == [active]


def test_opening_a_capture_prunes_the_folder(tmp_path):
    for i in range(4):
        _old(tmp_path, f"old{i}", 10, 100 - i)
    c = Capture(str(tmp_path), max_active_mb=1, max_files=2, max_total_mb=10)
    path = c.open()
    c.close()
    assert len(captures(str(tmp_path))) == 2 and path in captures(str(tmp_path))


def test_one_holder_at_a_time_and_it_says_who_it_is(tmp_path):
    path = str(tmp_path / "observer.lock")
    assert lock.holder(path) is None
    fd = lock.hold(path, {"observer_pid": 7, "kernel_pid": 8})
    assert fd is not None and private(path)
    assert lock.hold(path, {"observer_pid": 9}) is None
    assert lock.holder(path) == {"observer_pid": 7, "kernel_pid": 8}
    os.close(fd)
    assert lock.holder(path) is None
    fd = lock.hold(path, {"observer_pid": 10})
    assert lock.holder(path) == {"observer_pid": 10}
    os.close(fd)


@pytest.mark.parametrize("body", [b"not json", b"[1, 2]"])
def test_an_unreadable_holder_is_still_a_holder(tmp_path, body):
    path = str(tmp_path / "observer.lock")
    fd = lock.hold(path, {})
    os.lseek(fd, 0, os.SEEK_SET)
    os.write(fd, body)
    os.ftruncate(fd, len(body))
    assert lock.holder(path) == {}
    os.close(fd)
