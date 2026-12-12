"""Live-fire journals go to the StateDirs log folder and describe the run, not
the machine (scripts/livefire_journal.py)."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from backend.core import state_dirs
from scripts import livefire_journal as lj

REPO_ROOT = Path(__file__).resolve().parents[2]
WRITERS = ("scripts/livefire_gap6.py", "scripts/livefire_gap6_clients.py", "scripts/livefire_plan_approval.py")


@pytest.fixture
def state(tmp_path, monkeypatch):
    for role, var in state_dirs.ROLE_ENV.items():
        monkeypatch.setenv(var, str(tmp_path / role))
    state_dirs.reset_for_tests()
    yield tmp_path
    state_dirs.reset_for_tests()


def test_a_run_goes_under_the_log_folder_by_default(state) -> None:
    folder = lj.run_dir("gap6")
    assert folder.parent == state / "log" / "livefire"
    assert re.fullmatch(r"gap6-\d{8}-\d{6}", folder.name)


def test_output_dir_moves_the_run_folder(state, tmp_path) -> None:
    folder = lj.run_dir("plan-approval", str(tmp_path / "elsewhere"))
    assert folder.parent == (tmp_path / "elsewhere").resolve()
    assert lj.parse_args("x", ["--output-dir", "/a/b"]).output_dir == "/a/b"
    assert lj.parse_args("x", []).output_dir is None


def test_the_journal_records_paths_relative_to_the_checkout_or_home(state, tmp_path) -> None:
    journal = lj.Journal(tag="t")
    home_file = os.path.join(os.path.expanduser("~"), "elsewhere", "x.js")
    journal.step("found", path=str(REPO_ROOT / "extensions" / "a.js"), other=home_file,
                 nested={"p": [str(REPO_ROOT)]}, plain="not/a/path", url="http://127.0.0.1:1/x")
    folder = tmp_path / "run"
    assert journal.finish(folder, 0) == 0
    step = json.loads((folder / "journal.json").read_text())["steps"][0]
    assert step["path"] == os.path.join("extensions", "a.js")
    assert step["other"] == os.path.join("~", "elsewhere", "x.js")
    assert step["nested"] == {"p": ["."]}
    assert step["plain"] == "not/a/path" and step["url"] == "http://127.0.0.1:1/x"
    text = (folder / "journal.json").read_text()
    assert str(REPO_ROOT) not in text and os.path.expanduser("~") + os.sep not in text


def test_a_path_that_only_shares_a_prefix_is_left_alone() -> None:
    sibling = str(REPO_ROOT) + "-devtest" + os.sep + "x"
    assert lj.portable(sibling) != os.path.join("-devtest", "x")


def test_a_failed_run_still_writes_its_journal(state, tmp_path) -> None:
    journal = lj.Journal()
    journal.fail("boom")
    assert journal.finish(tmp_path / "r", 1) == 1
    assert json.loads((tmp_path / "r" / "journal.json").read_text())["failures"] == ["boom"]


def test_scratch_files_go_to_the_cache_folder(state) -> None:
    assert lj.scratch_file("d.js").parent == state / "cache" / "livefire"


def test_no_writer_puts_output_in_the_checkout() -> None:
    for rel in WRITERS:
        text = (REPO_ROOT / rel).read_text()
        assert '".livefire"' not in text, rel
        assert "from scripts.livefire_journal import" in text, rel
        assert "class Journal" not in text, f"{rel} keeps its own Journal copy"
