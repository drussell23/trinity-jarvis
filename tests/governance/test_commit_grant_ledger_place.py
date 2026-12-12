"""Where a commit grant is kept, and which checkout it names.

The 2026-12-09 incident: the operator ran the grant tool by file path in a
worktree. Run that way it imported ``backend`` from the editable install
(another checkout), and the grant ledger followed the imported code's
checkout, so the grant landed in a ledger the worktree's pre-commit hook
never reads: ``status`` said "authorized" while the hook said
``denied_no_grant``. A grant ledger whose place depends on where the code
came from cannot be trusted by two processes at once.

The rules pinned here:
  * one ledger per machine, beside the secret, enable record and presence;
  * a grant names its checkout by git's toplevel for the place the
    operator is in -- every spelling (symlink, case, subfolder) one print;
  * the grant tool, by file path or as a module, and the hook agree.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.core import state_dirs
from backend.core.ouroboros.governance import operator_commit_authority as oca

REPO = Path(__file__).resolve().parents[2]
CLI_FILE = REPO / "backend" / "core" / "ouroboros" / "governance" / "commit_authority_cli.py"
CLI_MODULE = "backend.core.ouroboros.governance.commit_authority_cli"
_OVERRIDES = ("JARVIS_COMMIT_AUTHORITY_GRANTS_PATH", "JARVIS_COMMIT_AUTHORITY_SECRET_PATH",
              "JARVIS_COMMIT_AUTHORITY_PRESENCE_FILE", "JARVIS_COMMIT_AUTHORITY_ENABLE_FILE",
              "JARVIS_COMMIT_CHANNEL", "JARVIS_COMMIT_PRESENCE_TTL_S")


@pytest.fixture()
def data_dir(monkeypatch, tmp_path):
    """Every OCA file under one throwaway data folder, through the resolver itself."""
    data = tmp_path / "data"
    data.mkdir(mode=0o700)
    monkeypatch.setenv("JARVIS_DATA_DIR", str(data))
    monkeypatch.setenv("JARVIS_OPERATOR_COMMIT_AUTHORITY_ENABLED", "true")
    for name in _OVERRIDES:
        monkeypatch.delenv(name, raising=False)
    return data


def git(cwd, *args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.run(["git", *args], cwd=str(cwd), env=env, check=True,
                          capture_output=True, text=True).stdout.strip()


def make_repo(path, branch="feat"):
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", branch)
    git(path, "config", "user.email", "t@example.invalid")
    git(path, "config", "user.name", "t")
    (path / "base.txt").write_text("base\n")
    git(path, "add", "base.txt")
    git(path, "commit", "-q", "-m", "base")
    return path


def run_cli(cwd, *args, as_file):
    """The grant tool as an operator runs it: by file path, or as a module."""
    env = {k: v for k, v in os.environ.items() if k not in _OVERRIDES}
    env.update(PYTHONPATH=str(REPO), GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    head = [sys.executable, str(CLI_FILE)] if as_file else [sys.executable, "-m", CLI_MODULE]
    return subprocess.run([*head, *args], cwd=str(cwd), env=env, capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=120)


# -- one ledger per machine ---------------------------------------------------------------------

def test_the_ledger_is_one_file_in_the_data_folder_beside_its_siblings(data_dir):
    assert oca.grants_path() == state_dirs.get().data_dir / "commit_authority" / "grants.jsonl"
    assert oca.grants_path().parent == oca.secret_path().parent == oca.presence_file_path().parent


def test_the_ledger_does_not_move_with_the_working_directory(data_dir, tmp_path, monkeypatch):
    first = oca.grants_path()
    for where in (make_repo(tmp_path / "a"), tmp_path):
        monkeypatch.chdir(where)
        assert oca.grants_path() == first


def test_the_operator_override_still_wins(data_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_COMMIT_AUTHORITY_GRANTS_PATH", str(tmp_path / "mine.jsonl"))
    assert oca.grants_path() == (tmp_path / "mine.jsonl").resolve()


# -- one name per checkout ----------------------------------------------------------------------

def test_a_symlink_and_a_subfolder_name_the_same_checkout(tmp_path):
    repo = make_repo(tmp_path / "r")
    (repo / "sub").mkdir()
    link = tmp_path / "link"
    link.symlink_to(repo)
    prints = {oca.repo_root_fingerprint(p) for p in (repo, link, repo / "sub", link / "sub")}
    assert len(prints) == 1


def _case_blind(path):
    swapped = path.with_name(path.name.swapcase())
    return swapped != path and swapped.exists()


def test_another_spelling_of_the_folder_names_the_same_checkout(tmp_path):
    repo = make_repo(tmp_path / "CaseRepo")
    if not _case_blind(repo):
        pytest.skip("this disk tells letter case apart: one spelling, one folder")
    assert oca.repo_root_fingerprint(repo.with_name("caserepo")) == oca.repo_root_fingerprint(repo)


def test_two_checkouts_and_a_worktree_are_three_names(tmp_path):
    a, b = make_repo(tmp_path / "a"), make_repo(tmp_path / "b")
    git(a, "worktree", "add", "-q", "-b", "wt", str(tmp_path / "a-wt"))
    assert len({oca.repo_root_fingerprint(p) for p in (a, b, tmp_path / "a-wt")}) == 3


def test_a_folder_git_does_not_know_is_named_as_it_resolves(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    assert oca.canonical_repo_root(plain) == plain.resolve()
    assert oca.canonical_repo_root(tmp_path / "missing") == (tmp_path / "missing").resolve()


def test_a_folder_git_does_not_know_is_one_name_by_link_or_relative_path(tmp_path, monkeypatch):
    plain = tmp_path / "plain"
    plain.mkdir()
    (tmp_path / "plain-link").symlink_to(plain)
    monkeypatch.chdir(tmp_path)
    names = {oca.canonical_repo_root(p) for p in (plain, tmp_path / "plain-link", Path("plain"))}
    assert names == {plain.resolve()}


def test_a_checkout_with_no_commit_yet_has_no_branch_not_head(tmp_path):
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    git(fresh, "init", "-q", "-b", "feat")
    assert oca.resolve_repo_root_and_branch(fresh) == (fresh.resolve(), "")


def test_the_default_is_the_working_directory_not_this_code(tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "r")
    monkeypatch.chdir(repo / ".git")
    assert oca.canonical_repo_root() != REPO.resolve()
    monkeypatch.chdir(repo)
    assert oca.canonical_repo_root() == repo.resolve()
    assert oca.resolve_repo_root_and_branch() == (repo.resolve(), "feat")


def test_a_deleted_working_directory_does_not_raise(tmp_path, monkeypatch):
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()
    assert oca.canonical_repo_root() == Path(".")


# -- the acts follow the operator, not the code --------------------------------------------------

def test_a_grant_without_a_root_names_the_checkout_the_operator_is_in(data_dir, tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "r")
    monkeypatch.chdir(repo)
    out = oca.issue_grant(channel="ide", operator_label="op", ttl_s=600, branch="feat")
    assert out.ok and Path(out.grants_path_str) == oca.grants_path()
    staged = oca.CommitAuthorityContext(channel="ide", repo_root=str(repo), branch="feat", staged_files=("x",))
    assert oca.verify_pre_commit(staged).authorized()
    elsewhere = oca.CommitAuthorityContext(channel="ide", repo_root=str(REPO), branch="feat", staged_files=("x",))
    assert not oca.verify_pre_commit(elsewhere).authorized()


def test_enabling_marks_the_operator_present_in_their_checkout_not_this_code(data_dir, tmp_path, monkeypatch):
    repo = make_repo(tmp_path / "r")
    monkeypatch.chdir(repo)
    assert oca.enable_authority("op")
    assert oca.valid_operator_presence(repo, "feat") is True
    assert oca.valid_operator_presence(REPO, "feat") is False


# -- the incident, end to end: the tool and the hook agree ---------------------------------------

def _staged_repo(tmp_path, name):
    repo = make_repo(tmp_path / name)
    (repo / "reports").mkdir()
    (repo / "reports" / "x.md").write_text("x\n")
    git(repo, "add", "reports/x.md")
    return repo


@pytest.mark.parametrize("as_file", [True, False], ids=["by-file-path", "as-module"])
def test_a_grant_from_the_tool_authorizes_the_hook_in_that_checkout_only(data_dir, tmp_path, as_file):
    repo, other = _staged_repo(tmp_path, "r"), _staged_repo(tmp_path, "o")
    issued = run_cli(repo, "grant", "--branch", "feat", "--scope", "reports/", "--label", "t", as_file=as_file)
    assert issued.returncode == 0, issued.stderr
    assert f"ledger={data_dir / 'commit_authority' / 'grants.jsonl'}" in issued.stdout
    status = run_cli(repo, "status", as_file=as_file)
    assert "dry verify (ide)      : authorized" in status.stdout
    hook = run_cli(repo, "hook", "pre-commit", as_file=False)
    assert hook.returncode == 0 and "OCA: authorized" in hook.stderr, hook.stderr
    elsewhere = run_cli(other, "hook", "pre-commit", as_file=False)
    assert "authorized by grant" not in elsewhere.stderr  # no presence there: not an operator commit
