"""The function-length ratchet as the git hooks run it (2026-12-05).

Four commits reached main from another machine with no check run at all, and
main went red the moment the ratchet merged. So pre-commit and pre-push run
the one canonical check (``function_length.gate``) on what git holds: the
index, or the tip of a push, in the files that change touches. Every test
here builds its own throwaway repository; none touches this checkout's git
state or installs a hook anywhere.
"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from backend.core.ouroboros.governance import function_length as fl

REPO = Path(__file__).resolve().parents[2]
LIMIT = fl.rule().limit


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def func(name, n):
    return f"def {name}():\n" + "".join(f"    x{i} = {i}\n" for i in range(n))


def commit(repo, message="c"):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    """A repository with the ratchet in it: ``old.py::legacy`` in the baseline
    at LIMIT + 10, and ``debt.py::debt`` over the limit but NOT in it --
    someone else's unchecked commit, which an unrelated change never answers for."""
    r = tmp_path / "r"
    r.mkdir()
    git(r, "init", "-q")
    for key, value in (("user.email", "t@example.invalid"), ("user.name", "t"), ("core.autocrlf", "false"),
                       ("core.hooksPath", str(tmp_path / "no-hooks"))):
        git(r, "config", key, value)
    home = r / fl.HOME
    home.mkdir(parents=True)
    (home / "function_length.py").write_text("# the module's place in this repository\n")
    fl.Baseline(LIMIT, {"old.py::legacy": LIMIT + 10}).save(home / fl.BASELINE_NAME)
    (r / "old.py").write_text(func("legacy", LIMIT + 10))
    (r / "debt.py").write_text(func("debt", LIMIT + 5))
    commit(r, "base")
    return r


def staged(repo):
    return fl.gate(repo, staged=True)


# ------------------------------------------------------------ line endings

def test_crlf_and_lone_cr_measure_exactly_as_lf():
    lf = func("f", 3) + "    # note\n\n    y = 1\n"
    assert fl.universal(lf.replace("\n", "\r\n")) == fl.universal(lf.replace("\n", "\r")) == lf
    assert fl.measure("m.py", lf.replace("\n", "\r\n")) == fl.measure("m.py", lf) == {"m.py::f": 4}


def test_a_file_committed_with_crlf_reads_from_git_as_it_reads_from_disk(repo):
    (repo / "w.py").write_bytes(func("w", LIMIT + 1).replace("\n", "\r\n").encode())
    sha = commit(repo)
    from_git = fl.read_at(repo, sha)("w.py")
    assert "\r" not in from_git and from_git == fl._read(repo, "w.py")
    assert fl.measure("w.py", from_git) == {"w.py::w": LIMIT + 1}


# --------------------------------------------------------------- pre-commit

def test_a_staged_function_over_the_limit_fails_even_if_the_disk_copy_is_fixed(repo):
    (repo / "new.py").write_text(func("big", LIMIT + 1))
    git(repo, "add", "new.py")
    (repo / "new.py").write_text(func("big", LIMIT))               # fixed on disk, not staged
    reading = staged(repo)
    assert reading.new == {"new.py::big": LIMIT + 1} and not reading.ok
    assert reading.scanned == 1 and reading.scope == "files this commit records"


def test_a_staged_fix_passes_while_the_disk_copy_is_still_long(repo):
    (repo / "new.py").write_text(func("big", LIMIT))
    git(repo, "add", "new.py")
    (repo / "new.py").write_text(func("big", LIMIT + 9))
    assert staged(repo).ok


def test_someone_elses_debt_in_an_untouched_file_never_blocks_a_change(repo):
    (repo / "ok.py").write_text(func("small", 2))
    git(repo, "add", "ok.py")
    reading = staged(repo)
    assert reading.ok and "debt.py" not in reading.measured


def test_growth_and_a_deleted_or_renamed_baselined_function_are_judged(repo):
    (repo / "old.py").write_text(func("legacy", LIMIT + 11))
    git(repo, "add", "old.py")
    assert staged(repo).grew == {"old.py::legacy": (LIMIT + 10, LIMIT + 11)}
    git(repo, "checkout", "-q", "HEAD", "--", "old.py")
    git(repo, "mv", "old.py", "moved.py")
    reading = staged(repo)
    assert reading.loose == {"old.py::legacy": (LIMIT + 10, None)}
    assert reading.new == {"moved.py::legacy": LIMIT + 10}


# ----------------------------------------------------------------- pre-push

def test_a_push_is_judged_at_its_tip_in_the_files_its_commits_touch(repo):
    base = git(repo, "rev-parse", "HEAD")
    (repo / "a.py").write_text(func("a", LIMIT + 2))
    commit(repo)
    (repo / "b.py").write_text(func("b", 1))
    tip = commit(repo)
    reading = fl.gate(repo, revs=[tip, f"^{base}"])
    assert reading.new == {"a.py::a": LIMIT + 2} and set(reading.measured) == {"a.py", "b.py"}
    (repo / "a.py").write_text(func("a", LIMIT))
    fixed = commit(repo)
    assert fl.gate(repo, revs=[fixed, f"^{base}"]).ok             # only the tip counts
    assert fl.gate(repo, revs=[fixed, f"^{base}"]).scope == "files the pushed commits touch"


def test_a_push_that_moves_a_baselined_function_is_judged_on_both_sides(repo):
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "mv", "old.py", "moved.py")
    tip = commit(repo)
    reading = fl.gate(repo, revs=[tip, f"^{base}"])
    assert reading.loose == {"old.py::legacy": (LIMIT + 10, None)}
    assert reading.new == {"moved.py::legacy": LIMIT + 10}


def test_one_secret_seen_in_two_pushed_refs_is_reported_once(tmp_path):
    gate = load_gate()
    found = types.SimpleNamespace(path="a.py", line=3, kind="k", name="n")
    scanner = types.SimpleNamespace(scan_revisions=lambda root, revs: [found])
    updates = [["r1", "1" * 40, "r1", "0" * 40], ["r2", "2" * 40, "r2", "0" * 40]]
    assert gate._findings(tmp_path, "nowhere-remote", updates, [("a", scanner), ("b", scanner)]) == [found]


def test_a_revision_older_than_the_ratchet_has_nothing_to_judge(repo, capsys):
    git(repo, "rm", "-q", "-r", "backend")
    (repo / "x.py").write_text(func("x", LIMIT + 1))
    old = commit(repo)
    assert fl.gate(repo, revs=[old, "^HEAD~1"]) is None
    assert fl.main(["--root", str(repo), "--commits", old, "^HEAD~1"]) == 0
    assert "predates the ratchet" in capsys.readouterr().out


def test_the_module_without_its_baseline_fails_closed(repo):
    git(repo, "rm", "-q", f"{fl.HOME}/{fl.BASELINE_NAME}")
    reading = staged(repo)
    assert not reading.ok and "<baseline>" in reading.unreadable


def test_git_that_cannot_list_or_answer_fails_closed(repo, monkeypatch):
    real = fl._git
    monkeypatch.setattr(fl, "_git", lambda root, *a: None if a[0] in ("diff", "log") else real(root, *a))
    assert "<files>" in staged(repo).unreadable
    monkeypatch.undo()

    def hang(*a, **k):
        raise subprocess.TimeoutExpired(a[0], 120)
    monkeypatch.setattr(fl.subprocess, "run", hang)
    with pytest.raises(OSError):
        fl.read_at(repo, "")("old.py")


# --------------------------------------------------------- the command line

def test_staged_tighten_lowers_only_what_this_change_shortened(repo, capsys):
    (repo / "old.py").write_text(func("legacy", LIMIT + 4))
    git(repo, "add", "old.py")
    assert fl.main(["--root", str(repo), "--staged", "--tighten"]) == 0
    path = repo / fl.HOME / fl.BASELINE_NAME
    assert fl.Baseline.load(path).functions == {"old.py::legacy": LIMIT + 4}
    (repo / "big.py").write_text(func("big", LIMIT + 1))
    (repo / "old.py").write_text(func("legacy", LIMIT + 2))
    git(repo, "add", "big.py", "old.py")
    assert fl.main(["--root", str(repo), "--staged", "--tighten"]) == 1       # something new: refused
    assert fl.Baseline.load(path).functions == {"old.py::legacy": LIMIT + 4}


# --------------------------------------------------------------- the hooks

def hook_env():
    return dict(os.environ, PYTHONPATH=str(REPO))


def test_the_pre_commit_hook_blocks_an_over_long_function_and_passes_a_clean_one(repo):
    hook = [sys.executable, str(REPO / "scripts" / "hooks" / "pre-commit.project")]
    (repo / "new.py").write_text(func("big", LIMIT + 1))
    git(repo, "add", "new.py")
    done = subprocess.run(hook, cwd=repo, env=hook_env(), capture_output=True, text=True)
    assert done.returncode == 1 and "new.py::big" in done.stdout
    (repo / "new.py").write_text(func("big", LIMIT))
    git(repo, "add", "new.py")
    done = subprocess.run(hook, cwd=repo, env=hook_env(), capture_output=True, text=True)
    assert done.returncode == 0, done.stdout


def load_gate():
    spec = importlib.util.spec_from_file_location("pre_push_gate_t", REPO / "scripts" / "hooks" / "pre_push_gate.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_pre_push_gate_refuses_a_tip_over_the_limit(repo, monkeypatch, capsys):
    gate = load_gate()
    monkeypatch.chdir(repo)
    monkeypatch.setenv("PYTHONPATH", str(REPO))
    base = git(repo, "rev-parse", "HEAD")
    (repo / "a.py").write_text(func("a", LIMIT + 1))
    bad = commit(repo)
    assert gate._length_gate(repo, "origin", [["refs/heads/x", bad, "refs/heads/x", base]]) == 1
    assert "push refused" in capsys.readouterr().err
    (repo / "a.py").write_text(func("a", 3))
    good = commit(repo)
    assert gate._length_gate(repo, "origin", [["refs/heads/x", good, "refs/heads/x", base]]) == 0


def test_a_checkout_without_the_module_is_not_judged(tmp_path):
    gate = load_gate()
    assert gate._length_gate(tmp_path, "origin", [["r", "1" * 40, "r", "0" * 40]]) == 0


@pytest.mark.parametrize("secret, length, native, expect, ran_after", [
    (0, 0, 0, 0, ["length", "native"]), (0, 1, 0, 1, ["length"]), (1, 0, 0, 1, []), (0, 0, 1, 1, ["length", "native"])])
def test_a_network_push_runs_the_secret_gate_then_the_length_gate_then_the_native_gate(
        monkeypatch, secret, length, native, expect, ran_after):
    gate = load_gate()
    ran = []
    monkeypatch.setattr(gate, "_secret_gate", lambda *a: secret)
    monkeypatch.setattr(gate, "_length_gate", lambda *a: ran.append("length") or length)
    monkeypatch.setattr(gate, "_native_gate", lambda *a: ran.append("native") or native)
    monkeypatch.setattr(gate, "_chain", lambda argv, stdin: 0)
    monkeypatch.setattr(gate.sys, "argv", ["pre_push_gate.py", "origin", "https://example.invalid/r.git"])
    monkeypatch.setattr(gate.sys, "stdin", type("S", (), {"buffer": type("B", (), {"read": lambda self: b""})()})())
    assert gate.main() == expect and ran == ran_after
