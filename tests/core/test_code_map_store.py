"""The code map's store: one SQLite file, changed file by file, asked without ever holding the map."""
from __future__ import annotations

import sqlite3
import subprocess
import sys

import pytest

from backend.core.code_map import reader, store

LIMITS = store.Limits(mmap_bytes=1 << 20, cache_kib=512)
FILES = {
    "pkg/__init__.py": "from pkg.a import run\n",
    "pkg/a.py": '"""Runs things."""\ndef run():\n    """Start the audio engine."""\n    return helper()\n\n\ndef helper():\n    return 1\n',
    "pkg/b.py": "from pkg.a import run\n\n\ndef go():\n    run()\n",
    "pkg/c.py": "from pkg import run\n\n\ndef far(x):\n    run()\n    x.helper()\n",
    "pkg/d.py": "import pkg.c\n\n\ndef farther():\n    pkg.c.far(1)\n",
    "other.py": "def alone():\n    return 2\n",
}


def put(writer, files):
    writer.replace([store.read_file(path, text.encode()) for path, text in files.items()])


def digest(text):
    return store.digest(text.encode())


@pytest.fixture
def path(tmp_path):
    return tmp_path / "code_map.db"


@pytest.fixture
def writer(path):
    with store.Writer(path, LIMITS) as made:
        put(made, FILES)
        yield made


@pytest.fixture
def asks(path, writer):
    with store.Asker(path, LIMITS) as made:
        yield made


def names(answer):
    return [row["name"] for row in answer.rows]


def test_a_definition_is_found_by_its_full_name_and_by_its_last_part(asks):
    (row,) = asks.find_symbols(["pkg.a.run"], 9).rows
    assert row == {"name": "pkg.a.run", "kind": "function", "path": "pkg/a.py", "line": 2, "end_line": 4,
                   "doc": "Start the audio engine."}
    assert names(asks.find_symbols(["helper", "alone"], 9)) == ["other.alone", "pkg.a.helper"]
    assert asks.find_symbols(["nowhere"], 9) == store.Answer([], False)


def test_callers_are_found_through_what_a_package_passes_on(asks):
    rows = asks.callers_of("pkg.a.run", 9).rows
    assert [(r["name"], r["path"], r["line"], r["sure"]) for r in rows] == [
        ("pkg.b.go", "pkg/b.py", 5, True), ("pkg.c.far", "pkg/c.py", 5, True)]


def test_a_call_on_something_unknown_is_told_apart_from_a_sure_one(asks):
    rows = asks.callers_of("pkg.a.helper", 9).rows
    assert [(r["name"], r["sure"]) for r in rows] == [("pkg.a.run", True), ("pkg.c.far", False)]


def test_what_a_definition_calls(asks):
    assert names(asks.callees_of("pkg.c.far", 9)) == ["pkg.run", "?.helper"]


def test_what_a_change_reaches_hop_by_hop(asks):
    def reached(hops):
        return [(r["path"], r["hops"]) for r in asks.impact_radius(["pkg/a.py"], hops, 9).rows]
    assert reached(1) == [("pkg/__init__.py", 1), ("pkg/b.py", 1)]
    assert reached(2) == [("pkg/__init__.py", 1), ("pkg/b.py", 1), ("pkg/c.py", 2)]
    assert reached(9)[-1] == ("pkg/d.py", 3)
    assert asks.impact_radius(["other.py"], 9, 9).rows == [] == asks.impact_radius(["gone.py"], 9, 9).rows


def test_a_package_is_not_reached_through_its_modules(asks):
    """``import pkg.c`` uses the module, not what the package's own file says."""
    assert "pkg/d.py" not in [r["path"] for r in asks.impact_radius(["pkg/__init__.py"], 1, 9).rows]


def test_words_are_found_in_names_and_first_doc_lines(asks):
    assert names(asks.search("audio engine", 9)) == ["pkg.a.run"]
    assert names(asks.search("farther", 9)) == ["pkg.d.farther"]
    assert asks.search('"( * OR', 9).rows == [] == asks.search("  ", 9).rows


@pytest.mark.parametrize("ask", [
    lambda a, n: a.find_symbols(["pkg.a", "pkg.b", "pkg.c"], n), lambda a, n: a.callers_of("pkg.a.run", n),
    lambda a, n: a.callees_of("pkg.c.far", n), lambda a, n: a.impact_radius(["pkg/a.py"], 1, n),
    lambda a, n: a.search("pkg", n)])
def test_an_answer_cut_short_says_so(asks, ask):
    whole = ask(asks, 50)
    assert not whole.cut and len(whole.rows) >= 2
    exact, short = ask(asks, len(whole.rows)), ask(asks, 1)
    assert exact == whole and short.cut and short.rows == whole.rows[:1]


def test_a_changed_file_replaces_only_itself(writer, asks):
    put(writer, {"pkg/b.py": "def other_name():\n    return 3\n"})
    assert names(asks.callers_of("pkg.a.run", 9)) == ["pkg.c.far"]
    assert asks.find_symbols(["pkg.b.go"], 9).rows == [] == asks.search("go", 9).rows
    assert names(asks.search("other name", 9)) == ["pkg.b.other_name"]


def test_a_file_that_is_gone_leaves_nothing(writer, asks, path):
    writer.remove(list(FILES))
    with sqlite3.connect(path) as raw:
        assert [raw.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in
                ("files", "symbols", "refs", "aliases")] == [0, 0, 0, 0]
    assert asks.search("run", 9).rows == []


def test_only_what_changed_has_to_be_read_again(writer, monkeypatch):
    assert writer.stale({p: digest(t) for p, t in FILES.items()}) == ([], [])
    now = {p: digest(t) for p, t in FILES.items() if p != "other.py"}
    now["pkg/a.py"], now["new.py"] = digest("x = 1\n"), digest("")
    assert writer.stale(now) == (["new.py", "pkg/a.py"], ["other.py"])
    monkeypatch.setattr(reader, "VERSION", reader.VERSION + 1)
    assert len(writer.stale({p: digest(t) for p, t in FILES.items()})[0]) == len(FILES)


def test_a_file_python_refuses_is_kept_as_read_with_nothing_in_it(writer, asks):
    put(writer, {"other.py": "def ("})
    assert asks.find_symbols(["other.alone", "other"], 9).rows == []
    assert writer.stale({"other.py": digest("def (")})[0] == []


def test_a_batch_that_fails_changes_nothing(writer, asks):
    good = store.read_file("other.py", b"def changed():\n    pass\n")
    with pytest.raises(AttributeError):
        writer.replace([good, None])
    assert names(asks.find_symbols(["alone", "changed"], 9)) == ["other.alone"]


def test_whoever_asks_cannot_write_and_keeps_to_its_memory(asks):
    with pytest.raises(sqlite3.OperationalError):
        asks._db.execute("DELETE FROM files")
    found = [asks._db.execute(f"PRAGMA {p}").fetchone()[0] for p in ("query_only", "mmap_size", "cache_size")]
    assert found == [1, LIMITS.mmap_bytes, -LIMITS.cache_kib]


def test_asking_goes_on_while_a_batch_is_written(writer, asks):
    with writer._db:
        writer._db.execute("DELETE FROM files")
        assert len(asks.find_symbols(["pkg.a.run"], 9).rows) == 1
        writer._db.rollback()


@pytest.mark.parametrize("ask, step, wanted", [
    (lambda a: a.impact_radius(["pkg/a.py"], 9, 9), "_users", ["pkg/__init__.py", "pkg/b.py", "pkg/c.py", "pkg/d.py"]),
    (lambda a: a.callers_of("pkg.a.run", 9), "_also", ["pkg/b.py", "pkg/c.py"])])
def test_an_answer_of_several_lookups_is_of_one_moment(writer, asks, monkeypatch, ask, step, wanted):
    real = getattr(asks, step)

    def then_all_changes(name):
        found = real(name)
        writer.remove(list(FILES))
        return found
    monkeypatch.setattr(asks, step, then_all_changes)
    assert [row["path"] for row in ask(asks).rows] == wanted
    assert ask(asks).rows == [], "the next question sees the change"


def test_a_file_is_read_in_the_encoding_it_names(writer, asks):
    writer.replace([store.read_file("latin.py", '# coding: latin-1\ndef caf\xe9():\n    pass\n'.encode("latin-1"))])
    assert names(asks.find_symbols(["caf\xe9"], 9)) == ["latin.caf\xe9"]


def test_what_was_stored_is_there_the_next_time(path, writer):
    with store.Writer(path, LIMITS) as again:
        assert again.stale({p: digest(t) for p, t in FILES.items()}) == ([], [])


def test_the_word_index_keeps_to_what_is_stored(writer):
    put(writer, {"pkg/b.py": "x = 1\n"})
    writer.remove(["other.py"])
    writer._db.execute("INSERT INTO found(found, rank) VALUES ('integrity-check', 1)")     # raises when they differ


def test_whoever_writes_keeps_to_its_memory_and_lets_go_at_the_end(tmp_path):
    with store.Writer(tmp_path / "new" / "map.db", LIMITS) as made:
        found = [made._db.execute(f"PRAGMA {p}").fetchone()[0] for p in ("mmap_size", "cache_size", "journal_mode")]
    assert found == [LIMITS.mmap_bytes, -LIMITS.cache_kib, "wal"]
    with pytest.raises(sqlite3.ProgrammingError):
        made._db.execute("SELECT 1")


def test_files_that_use_each_other_are_each_named_once(writer, asks):
    put(writer, {"x.py": "import y\n", "y.py": "import x\nimport z\n", "z.py": "import y\n"})
    assert [(r["path"], r["hops"]) for r in asks.impact_radius(["x.py"], 9, 9).rows] == [("y.py", 1), ("z.py", 2)]


def test_a_name_the_module_does_not_show_is_still_a_use_of_it(writer, asks):
    put(writer, {"late.py": "from pkg.a import made_later\n"})
    assert "late.py" in [r["path"] for r in asks.impact_radius(["pkg/a.py"], 1, 9).rows]


@pytest.mark.parametrize("limit, asked", [(9, 5), (1, 1), (2, 3)])
def test_looking_further_ends_with_the_last_user_or_enough_rows(asks, monkeypatch, limit, asked):
    """a (1), its two users (2), c (1), d (1): five files asked about, and none twice."""
    real, seen = asks._users, []
    monkeypatch.setattr(asks, "_users", lambda path: seen.append(path) or real(path))
    asks.impact_radius(["pkg/a.py"], 9, limit)
    assert len(seen) == len(set(seen)) == asked


def test_a_store_of_another_shape_is_made_again(path, writer):
    writer._db.execute("PRAGMA user_version=999")
    with store.Writer(path, LIMITS) as again:
        assert sorted(again.stale({"other.py": digest(FILES["other.py"])})[0]) == ["other.py"]


def test_no_store_is_an_error_not_an_empty_answer(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        store.Asker(tmp_path / "none.db", LIMITS)
    assert not (tmp_path / "none.db").exists()


def test_the_store_loads_no_text_model():
    code = ("import sys, backend.core.code_map.store; "
            "print([m for m in ('torch', 'transformers', 'sentence_transformers', 'fastembed', 'numpy') if m in sys.modules])")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60).stdout.strip() == "[]"
