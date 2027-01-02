"""Without a map the files' text is searched: it knows less, says so, and stops at its limit."""
from __future__ import annotations

import subprocess

import pytest

from backend.core.code_map import plain
from backend.core.code_map.store import Answer

FILES = {
    "pkg/__init__.py": "",
    "pkg/a.py": "# pkg.a\nclass Thing:\n    async def run_it(self):\n        return helper()\n\n\ndef helper():\n    return 1\n",
    "pkg/b.py": "from pkg.a import helper\nfrom pkg import (c, a)\n\nhelper ()\nmy_helper()\nhelper.x = 1\n",
    "pkg/c.py": "# pkg.c\n'''\nClass of things that run it\n'''\nimport pkg.a as other\nimport pkg.abc\n",
    "pkg/d.py": "from pkg import ab, c\nx = 'pkg-a'\n",
    "top.py": "import top_level\n",
    "uses.py": "import top\n",
}


@pytest.fixture
def root(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True, timeout=60)
    for path, text in FILES.items():
        (tmp_path / path).parent.mkdir(exist_ok=True)
        (tmp_path / path).write_text(text, encoding="utf-8")
    (tmp_path / "notes.txt").write_text("def helper(): pass\n", encoding="utf-8")
    return tmp_path


def test_definitions_by_the_last_part_of_their_name(root):
    found = plain.find_symbols(root, ["pkg.a.helper", "run_it", "Thing"], 9)
    assert [(r["name"], r["kind"], r["path"], r["line"]) for r in found.rows] == [
        ("pkg.a.Thing", "class", "pkg/a.py", 2), ("pkg.a.run_it", "function", "pkg/a.py", 3),
        ("pkg.a.helper", "function", "pkg/a.py", 7)]
    assert found.cut is False and plain.find_symbols(root, ["help", "h.lper", "elper"], 9) == Answer([], False)


def test_callers_are_lines_that_call_the_name_and_never_sure(root):
    assert plain.callers_of(root, "pkg.a.helper", 9) == Answer([
        {"name": "pkg.a", "path": "pkg/a.py", "line": 4, "sure": False},
        {"name": "pkg.b", "path": "pkg/b.py", "line": 4, "sure": False}], False)


def test_definitions_that_have_every_word(root):
    assert [r["name"] for r in plain.search(root, "RUN it", 9).rows] == ["pkg.a.run_it"]
    assert plain.search(root, "run helper", 9).rows == [] == plain.search(root, "( *", 9).rows


def test_what_a_change_reaches_are_the_files_that_name_its_module(root):
    found = plain.impact_radius(root, ["pkg/a.py"], 3, 9)
    assert [(r["path"], r["hops"]) for r in found.rows] == [("pkg/b.py", 1), ("pkg/c.py", 1)] and found.cut
    assert [r["path"] for r in plain.impact_radius(root, ["top.py"], 3, 9).rows] == ["uses.py"]
    assert [r["path"] for r in plain.impact_radius(root, ["pkg/a.py", "pkg/c.py"], 3, 9).rows] == ["pkg/b.py", "pkg/d.py"]


def test_what_text_cannot_tell_is_marked(root):
    assert plain.callees_of(root, "pkg.a.helper", 9) == Answer([], True)


@pytest.mark.parametrize("ask", [lambda r, n: plain.find_symbols(r, ["Thing", "run_it", "helper"], n),
                                 lambda r, n: plain.callers_of(r, "helper", n), lambda r, n: plain.search(r, "e", n)])
def test_an_answer_stops_at_its_limit_and_says_so(root, ask):
    whole = ask(root, 50)
    assert len(whole.rows) >= 2 and not whole.cut
    assert ask(root, len(whole.rows)) == whole
    assert ask(root, 1) == Answer(whole.rows[:1], True)


def test_the_limit_holds_for_what_a_change_reaches(root):
    """The changed files name themselves too: they are left out, and take nobody's place."""
    assert [r["path"] for r in plain.impact_radius(root, ["pkg/a.py", "pkg/c.py"], 1, 2).rows] == ["pkg/b.py", "pkg/d.py"]
    assert len(plain._lines(root, 2, "-n", "-e", "import")) == 2
    assert [r["path"] for r in plain.impact_radius(root, ["pkg/a.py"], 1, 1).rows] == ["pkg/b.py"]


def test_where_there_is_no_git_nothing_is_found(root, tmp_path, monkeypatch):
    assert plain.find_symbols(tmp_path / "nowhere", ["helper"], 9).rows == []
    monkeypatch.setenv("PATH", str(tmp_path))
    assert plain.find_symbols(root, ["helper"], 9) == Answer([], False)
