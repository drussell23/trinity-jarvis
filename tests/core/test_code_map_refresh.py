"""The code map follows the repository's files: only what changed is read, a bounded batch at a time."""
from __future__ import annotations

import subprocess
import sys

import pytest

from backend.core.code_map import refresh, store

LIMITS = store.Limits(mmap_bytes=1 << 20, cache_kib=512)
WIDE = refresh.Bounds(batch_files=100, batch_bytes=1 << 20, max_mb=1000.0, list_timeout_s=60.0)


def bounds(**changed):
    return refresh.Bounds(**{**WIDE.__dict__, **changed})


@pytest.fixture
def root(tmp_path):
    top = tmp_path / "repo"
    top.mkdir()
    subprocess.run(["git", "init", "-q", str(top)], check=True, timeout=60)
    for name in ("a", "b", "c", "d"):
        (top / f"{name}.py").write_text(f"def {name}_one():\n    return 1\n", encoding="utf-8")
    return top


@pytest.fixture
def writer(tmp_path):
    with store.Writer(tmp_path / "map" / "code_map.db", LIMITS) as made:
        yield made


def run(root, writer, limits=WIDE, used=lambda: 1.0):
    return refresh.refresh(root, writer, limits, used)


def stored(writer):
    return [row[0] for row in writer._db.execute("SELECT path FROM files ORDER BY path")]


def test_the_first_run_reads_everything_and_the_next_one_nothing(root, writer):
    assert run(root, writer) == refresh.Outcome(read=4, removed=0, left=0)
    assert stored(writer) == ["a.py", "b.py", "c.py", "d.py"]
    assert run(root, writer) == refresh.Outcome(0, 0, 0)


def test_only_a_changed_file_is_read_and_one_that_is_gone_is_dropped(root, writer):
    run(root, writer)
    (root / "a.py").write_text("def other():\n    pass\n", encoding="utf-8")
    (root / "b.py").unlink()
    assert run(root, writer) == refresh.Outcome(read=1, removed=1, left=0)
    assert stored(writer) == ["a.py", "c.py", "d.py"]
    names = {row[0] for row in writer._db.execute("SELECT name FROM symbols")}
    assert "a.other" in names and not {"a.a_one", "b.b_one"} & names


def test_what_git_ignores_and_what_is_not_python_stay_out(root, writer):
    (root / ".gitignore").write_text("made/\n", encoding="utf-8")
    (root / "made").mkdir()
    (root / "made" / "x.py").write_text("x = 1\n", encoding="utf-8")
    (root / "notes.txt").write_text("def no(): pass\n", encoding="utf-8")
    (root / "näme x.py").write_text("y = 1\n", encoding="utf-8")
    run(root, writer)
    assert len(stored(writer)) == 5 and "made/x.py" not in stored(writer)


def test_at_the_memory_limit_it_stops_and_the_next_run_goes_on(root, writer):
    one = bounds(batch_files=1, max_mb=10.0)
    used = iter([10.0, 10.1])
    assert run(root, writer, one, lambda: next(used)) == refresh.Outcome(read=2, removed=0, left=2)
    assert stored(writer) == ["a.py", "b.py"]
    assert run(root, writer, one, lambda: 99.0) == refresh.Outcome(1, 0, 1), "every run gets somewhere"
    assert run(root, writer, one, lambda: None) == refresh.Outcome(1, 0, 0), "memory that cannot be told stops nothing"


def test_a_batch_keeps_to_both_bounds_and_a_big_file_goes_alone():
    seen = {name: refresh._Seen("", size) for name, size in
            {"a": 4, "b": 6, "c": 3, "c2": 7, "big": 50, "d": 1, "e": 1, "f": 1, "g": 1}.items()}
    assert list(refresh._batches(list(seen), seen, bounds(batch_files=3, batch_bytes=10))) == [
        ["a", "b"], ["c", "c2"], ["big"], ["d", "e", "f"], ["g"]]
    assert list(refresh._batches([], {}, WIDE)) == []


def test_each_batch_is_stored_before_the_next_is_read(root, writer):
    counts = []
    run(root, writer, bounds(batch_files=2), lambda: counts.append(len(stored(writer))))
    assert counts == [2, 4]


def test_a_file_that_goes_while_it_runs_is_passed_over(root, writer, monkeypatch):
    real = refresh._content
    asked = []

    def content(top, path):
        asked.append(path)
        return None if path == "b.py" and asked.count("b.py") == 2 else real(top, path)
    monkeypatch.setattr(refresh, "_content", content)
    run(root, writer)
    assert stored(writer) == ["a.py", "c.py", "d.py"]


@pytest.mark.skipif(sys.platform == "win32", reason="making a link needs a right there")
def test_a_link_is_not_read_as_a_file_of_its_own(root, writer):
    (root / "link.py").symlink_to(root / "a.py")
    run(root, writer)
    assert "link.py" not in stored(writer)


def test_when_git_cannot_list_the_files_the_map_stays_as_it_was(root, writer, tmp_path, monkeypatch):
    run(root, writer)
    with pytest.raises(refresh.NoListing):
        run(tmp_path / "nowhere", writer)

    def slow(*_args, **kwargs):
        raise subprocess.TimeoutExpired("git", kwargs["timeout"])
    monkeypatch.setattr(refresh.subprocess, "run", slow)
    with pytest.raises(refresh.NoListing):
        run(root, writer)
    assert len(stored(writer)) == 4
