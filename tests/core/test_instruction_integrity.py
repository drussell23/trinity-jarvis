"""What ``CLAUDE.md`` and ``AGENTS.md`` cite exists.

Both files are read into every session, so a stale citation in one of them is
an instruction to look for something that is not there. The rules, and what is
not a citation, are in ``tests/support/instruction_citations``.
"""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

import pytest

from tests import derived_cache, host_paths
from tests.support import instruction_citations as cites
from tools.dead_code import sync_baselines

REPO = Path(__file__).resolve().parents[2]
INSTRUCTIONS = ("CLAUDE.md", "AGENTS.md")
ABSENT = "no tracked file or folder has this path"


@pytest.fixture(scope="module")
def repo_tree():
    drops = sync_baselines.snapshot_drops(REPO, sync_baselines.load_policy())
    return cites.Tree(REPO, host_paths.tracked_files(REPO), drops)


@pytest.fixture
def tree(tmp_path, monkeypatch):
    """A small repository: one module, one note, one ignored folder."""
    monkeypatch.setenv(derived_cache.ENV, derived_cache.OFF)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text(".state/\n*.log\nbuilt.py\n")
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "sub" / "engine.py").write_text(
        "CAP = 1\nLIMIT: int = 2\nclass Gate:\n    FLOOR = 3\n    def shut(self):\n        width = 4\n"
        "try:\n    import fast\nexcept ImportError:\n    fast = None\nSQUARES = [each * each for each in ()]\n")
    (tmp_path / "pkg" / "built.py").write_text("")
    return cites.Tree(tmp_path, ["pkg/sub/engine.py", "pkg/built.py", "pkg/notes.md", "top.md"], ["held/*"])


@pytest.mark.parametrize("name", INSTRUCTIONS)
def test_every_citation_holds(repo_tree, name):
    text = (REPO / name).read_text(encoding="utf-8")
    assert list(cites.citations(text)), f"{name}: no citation was read, so nothing was checked"
    assert cites.faults(repo_tree, text) == []


@pytest.mark.parametrize("text", [
    "`engine.py`", "`sub/engine.py`", "`pkg/sub/engine.py`", "`pkg/{sub/engine.py,notes.md}`", "`pkg/`", "`sub/`",
    "`pkg/*/engine.py`", "`eng*.py`", "see pkg/sub/ for it", "  pkg/   # the tree",
    "`engine.py::CAP`", "`engine.py::LIMIT`", "`engine.py::Gate`", "`engine.py::Gate.FLOOR`", "`engine.py::shut()`",
    "`engine.py::fast`", "it is in engine.py::Gate.shut.",
    "https://example.com/gone.md", "`/srv/gone.py`", "`~/gone.py`", "`$HOME/gone.py`", "`runs/<id>/gone.md`",
    "`summary.json`", "`events.jsonl`", "`/srv/gone/`", "`runs/<id>/`", "`.state/now.yaml`", "`out/run.log`", "layered w/ care", "`gone.python`", "`{pkg/sub,sub}/{engine,eng*}.py`", "and/or", "`held/back.md`",
])
def test_a_citation_that_holds_or_is_not_one(tree, text):
    assert cites.faults(tree, text) == []


@pytest.mark.parametrize("text, wrong", [
    ("`gone.py`", f"gone.py -- {ABSENT}"),
    ("`gine.py`", f"gine.py -- {ABSENT}"),
    ("`other/engine.py`", f"other/engine.py -- {ABSENT}"),
    ("`pkg/{notes,gone}.md`", f"pkg/gone.md -- {ABSENT}"),
    ("`gone/`", f"gone/ -- {ABSENT}"),
    ("intro\n  gone/   # the tree", f"gone/ -- {ABSENT}"),
    ("see pkg/gone/ for it", f"pkg/gone/ -- {ABSENT}"),
    ("`held.md`", f"held.md -- {ABSENT}"),
    ("`pkg/gone.json`", f"pkg/gone.json -- {ABSENT}"),
    ("`other/eng*.py`", f"other/eng*.py -- {ABSENT}"),
    ("`engine.py/`", f"engine.py/ -- {ABSENT}"),
    ("`top.md/`", f"top.md/ -- {ABSENT}"),
    ("`engine.py::each`", "engine.py::each -- the file defines no such name"),
    ("`notes.md::Gone`", "notes.md::Gone -- the file defines no such name"),
    ("`built.py::Gone`", "built.py::Gone -- the file defines no such name"),
    ("`engine.py::Gone`", "engine.py::Gone -- the file defines no such name"),
    ("`engine.py::width`", "engine.py::width -- the file defines no such name"),
    ("`engine.py::hut`", "engine.py::hut -- the file defines no such name"),
    ("`engine.py::Other.FLOOR`", "engine.py::Other.FLOOR -- the file defines no such name"),
    ("`engine.py:12`", "engine.py:12 -- a line number, wrong after the next edit above it: name the symbol"),
    ("`memory/project_x.md`", "memory/project_x.md -- design notes live in docs/memory_topics/"),
    ("`memory/project_*.md`", "memory/project_*.md -- design notes live in docs/memory_topics/"),
])
def test_a_citation_that_does_not_hold_is_named_with_why(tree, text, wrong):
    assert cites.faults(tree, text) == [wrong]


def test_a_fault_named_twice_is_reported_once(tree):
    assert len(cites.faults(tree, "`gone.py` and `gone.py`")) == 1


def test_what_a_citation_says_and_what_holds_are_plain_text(tree):
    assert list(cites.citations("`engine.py`")) == [cites.Citation("engine.py", "", "")]
    assert [tree.fault(cites.Citation(path)) for path in ("engine.py", "held/back.md")] == ["", ""]


def test_a_plain_name_is_looked_up_not_searched_for(tree, monkeypatch):
    monkeypatch.setattr(cites, "named_like", lambda *_a: pytest.fail("searched every name"))
    assert tree.matching("engine.py") == ["pkg/sub/engine.py"]


def test_git_is_asked_only_about_what_is_missing(tree, monkeypatch):
    assert cites.ignored(tree.root, [".state/now", "pkg/notes.md"]) == {".state/now"}
    monkeypatch.setattr(cites.subprocess, "run", lambda *_a, **_k: pytest.fail("asked for nothing"))
    assert cites.ignored(tree.root, []) == set()


def test_names_are_read_once_and_kept(tmp_path, monkeypatch):
    monkeypatch.setenv(derived_cache.ENV, str(tmp_path / "kept"))
    module = tmp_path / "m.py"
    module.write_text("CAP = 1\n")
    assert cites.symbols(module) == {"CAP"}
    monkeypatch.setattr(cites, "names", lambda _tree: pytest.fail("parsed again"))
    assert cites.symbols(module) == {"CAP"}


def test_a_changed_module_is_read_again(tmp_path, monkeypatch):
    monkeypatch.setenv(derived_cache.ENV, str(tmp_path / "kept"))
    module = tmp_path / "m.py"
    module.write_text("CAP = 1\n")
    cites.symbols(module)
    module.write_text("OTHER_CAP = 1\n")
    assert cites.symbols(module) == {"OTHER_CAP"}


def test_an_answer_git_could_not_give_is_an_error_not_a_pass(tmp_path):
    with pytest.raises(RuntimeError, match="check-ignore failed"):
        cites.ignored(tmp_path / "nowhere", ["gone.py"])


def test_locals_of_a_nested_block_stay_local():
    source = "def f():\n    if True:\n        inner = 1\n    def g(): pass\n"
    assert list(cites.names(ast.parse(source))) == ["f", "f.g"]
