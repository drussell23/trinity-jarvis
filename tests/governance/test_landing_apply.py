"""governance/landing_apply.py -- applying the landings that waited, and taking them back (step 6b core).

Real git repositories. The promoter itself is stood in for (a fast-forward
of the target onto the landing), since what is under test is WHEN an apply
may run, what it records first, and when a rollback may and may not move
the target -- never whether a landing deserves promotion.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from backend.core import kernel_checkout as kc
from backend.core.ouroboros.governance import landing_apply as la
from backend.core.ouroboros.governance import ready_landings as rl


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path, monkeypatch):
    root = tmp_path / "checkout"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.email", "t@example.invalid")
    git(root, "config", "user.name", "t")
    (root / "a.txt").write_text("one\n")
    (root / ".gitignore").write_text(".jarvis/\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    git(root, "checkout", "-q", "-b", "acc")
    shas = []
    for n in ("two", "three"):
        (root / "a.txt").write_text(n + "\n")
        git(root, "commit", "-q", "-am", n)
        shas.append(git(root, "rev-parse", "HEAD"))
    git(root, "checkout", "-q", "main")
    monkeypatch.setattr(kc, "_running_supervisor", lambda: None)
    return root, git(root, "rev-parse", "main"), shas


def ff(root: Path):
    """The promoter, stood in: fast-forward main onto the landing."""
    def promote(sha: str):
        done = subprocess.run(["git", "merge", "-q", "--ff-only", sha], cwd=root, capture_output=True, text=True)
        return ("promoted", "") if done.returncode == 0 else ("diverged", done.stderr.strip()[:80])
    return promote


def ready(root: Path, *shas: str) -> None:
    for sha in shas:
        assert rl.keep(root, sha=sha, target="main", branch="acc", why="kernel running")


# -- applying -------------------------------------------------------------------------------------------

def test_with_nothing_waiting_nothing_is_done_or_recorded(repo):
    root, base, _ = repo
    report = la.apply_ready(root, promote=ff(root))
    assert (report.ok, report.said) == (True, "no landing is waiting") and la.last_known_good(root) is None


def test_ready_landings_are_applied_oldest_first_and_the_commit_before_them_is_kept(repo):
    root, base, (two, three) = repo
    ready(root, two, three)
    report = la.apply_ready(root, promote=ff(root), clock=lambda: 50.0)
    assert report.ok and report.applied == [two, three] and report.waiting == [] and report.last_known_good == base
    assert report.said == f"2 landing(s) applied onto main; last known good {base[:12]}"
    assert git(root, "rev-parse", "main") == three and (root / "a.txt").read_text() == "three\n"
    assert la.last_known_good(root) == {"schema": la.SCHEMA, "sha": base, "target": "main", "at": 50.0,
                                        "applied": [two, three], "tip": three}
    assert la.status(root).said == "0 landing(s) waiting for the kernel to stop"      # they reached their target


def test_the_last_known_good_is_written_before_anything_moves(repo):
    root, base, (two, _three) = repo
    ready(root, two)
    seen = []

    def promote(sha):
        seen.append(la.last_known_good(root))
        return ff(root)(sha)
    la.apply_ready(root, promote=promote)
    assert seen[0]["sha"] == base and seen[0]["applied"] == [] and seen[0]["tip"] == base


def test_under_a_running_kernel_nothing_is_applied(repo, monkeypatch):
    root, base, (two, _three) = repo
    ready(root, two)
    monkeypatch.setattr(kc, "_running_supervisor",
                        lambda: {"pid": 77, "command_line": "python unified_supervisor.py", "working_dir": str(root)})
    report = la.apply_ready(root, promote=ff(root))
    assert report.ok is False and report.said.startswith("nothing applied: JARVIS kernel PID 77 is running from")
    assert git(root, "rev-parse", "main") == base and la.last_known_good(root) is None

    def unreadable():
        raise OSError("x")
    monkeypatch.setattr(kc, "_running_supervisor", unreadable)
    assert "could not be told (OSError)" in la.apply_ready(root, promote=ff(root)).said


def test_a_landing_the_promoter_refuses_stays_waiting_with_why(repo):
    root, base, (two, three) = repo
    ready(root, two, three)

    def picky(sha):
        return ff(root)(sha) if sha == two else ("needs_human_review", "production code is reviewed by a person")
    report = la.apply_ready(root, promote=picky)
    assert report.applied == [two] and report.waiting == [(three, "needs_human_review: production code is reviewed by a person")]
    assert report.said.startswith("1 landing(s) applied onto main, 1 still waiting")
    assert [sha for sha, _why in la.status(root).waiting] == [three]


def test_landings_for_two_targets_or_an_unreadable_target_apply_nothing(repo):
    root, base, (two, three) = repo
    rl.keep(root, sha=two, target="main", branch="acc", why="k")
    rl.keep(root, sha=three, target="release", branch="acc", why="k")
    assert "as targets, not one" in la.apply_ready(root, promote=ff(root)).said
    assert git(root, "rev-parse", "main") == base


def test_a_target_that_does_not_exist_applies_nothing(repo):
    root, _base, (two, _three) = repo
    rl.keep(root, sha=two, target="gone", branch="acc", why="k")
    report = la.apply_ready(root, promote=ff(root))
    assert report.ok is False and "the target 'gone' cannot be read" in report.said


def test_an_apply_that_breaks_never_raises(repo):
    root, _base, (two, _three) = repo
    ready(root, two)

    def broken(sha):
        raise RuntimeError("promoter unavailable")
    report = la.apply_ready(root, promote=broken)
    assert report.ok is False and report.said == "apply failed: RuntimeError: promoter unavailable"


# -- taking them back -------------------------------------------------------------------------------------

def test_a_rollback_returns_the_target_and_keeps_the_operators_uncommitted_file(repo):
    root, base, (two, three) = repo
    ready(root, two, three)
    la.apply_ready(root, promote=ff(root))
    (root / "notes.txt").write_text("the operator's own, uncommitted\n")
    report = la.roll_back(root)
    assert report.ok and report.said.startswith(f"main is back at its last known good {base[:12]}")
    assert git(root, "rev-parse", "main") == base and (root / "a.txt").read_text() == "one\n"
    assert (root / "notes.txt").read_text() == "the operator's own, uncommitted\n"
    assert la.status(root).waiting == [] and git(root, "rev-parse", "acc") == three   # on their branch, set aside
    assert la.roll_back(root).said == f"main is already at its last known good {base[:12]}"


def test_a_rollback_never_overwrites_a_file_the_operator_changed(repo):
    root, base, (two, three) = repo
    ready(root, two)
    la.apply_ready(root, promote=ff(root))
    (root / "a.txt").write_text("the operator is editing this\n")
    report = la.roll_back(root)
    assert report.ok is False and report.said.startswith("not rolled back: git would not move main")
    assert git(root, "rev-parse", "main") == two and (root / "a.txt").read_text() == "the operator is editing this\n"


def test_a_rollback_never_throws_away_what_was_committed_since(repo):
    root, _base, (two, _three) = repo
    ready(root, two)
    la.apply_ready(root, promote=ff(root))
    (root / "b.txt").write_text("later work\n")
    git(root, "add", "b.txt")
    git(root, "commit", "-q", "-m", "someone's later commit")
    later = git(root, "rev-parse", "main")
    report = la.roll_back(root)
    assert report.ok is False and "has moved since the apply" in report.said and git(root, "rev-parse", "main") == later


def test_a_rollback_needs_no_kernel_a_record_and_the_target_checked_out(repo, monkeypatch):
    root, _base, (two, _three) = repo
    assert la.roll_back(root).said == "not rolled back: no last known good commit is recorded"
    ready(root, two)
    la.apply_ready(root, promote=ff(root))
    git(root, "checkout", "-q", "acc")
    assert la.roll_back(root).said == "not rolled back: this checkout is on acc, not main"
    git(root, "checkout", "-q", "main")
    monkeypatch.setattr(kc, "_running_supervisor",
                        lambda: {"pid": 77, "command_line": "python unified_supervisor.py", "working_dir": str(root)})
    assert la.roll_back(root).said.startswith("not rolled back: JARVIS kernel PID 77")
    assert git(root, "rev-parse", "main") == two


def test_an_unreadable_record_is_no_record(repo):
    root, _base, _ = repo
    la.record_path(root).parent.mkdir(parents=True, exist_ok=True)
    la.record_path(root).write_text("not json")
    assert la.last_known_good(root) is None
    la.record_path(root).write_text(json.dumps({"schema": "other", "sha": "x"}))
    assert la.last_known_good(root) is None


# -- the operator's command ---------------------------------------------------------------------------------

def test_the_command_says_what_it_did_and_exits_by_it(repo, capsys, monkeypatch):
    root, base, (two, _three) = repo
    ready(root, two)
    assert la.main(["status", str(root)]) == 0
    assert "1 landing(s) waiting for the kernel to stop" in capsys.readouterr().out
    monkeypatch.setattr(la, "_promote", ff(root))
    assert la.main(["apply", str(root)]) == 0
    out = capsys.readouterr().out
    assert "1 landing(s) applied onto main" in out and f"applied  {two[:12]}" in out
    assert la.main(["rollback", str(root)]) == 0 and "back at its last known good" in capsys.readouterr().out
    assert la.main(["explode", str(root)]) == 2 and "usage:" in capsys.readouterr().out
    monkeypatch.setattr(kc, "_running_supervisor",
                        lambda: {"pid": 77, "command_line": "python unified_supervisor.py", "working_dir": str(root)})
    assert la.main(["apply", str(root)]) == 1


def test_one_landing_goes_through_the_promoter_itself(monkeypatch):
    from types import SimpleNamespace
    from backend.core.ouroboros.governance import main_promoter

    async def promoted(sha, *, at_restart):
        return SimpleNamespace(verdict=SimpleNamespace(promoted=True, state="promoted", detail=""))

    async def refused(sha, *, at_restart):
        return SimpleNamespace(verdict=SimpleNamespace(promoted=False, state="needs_human_review", detail="a person"))
    monkeypatch.setattr(main_promoter, "promote_landing", promoted)
    assert la._promote("a" * 40) == ("promoted", "")
    monkeypatch.setattr(main_promoter, "promote_landing", refused)
    assert la._promote("a" * 40) == ("needs_human_review", "a person")


# -- a refusal is a failure, not only a sentence (what mutation testing showed was unpinned) ----------------

def test_every_refusal_reports_failure_and_every_success_success(repo, monkeypatch):
    root, base, (two, three) = repo
    assert la.roll_back(root).ok is False                                   # no record
    rl.keep(root, sha=two, target="main", branch="acc", why="k")
    rl.keep(root, sha=three, target="release", branch="acc", why="k")
    assert la.apply_ready(root, promote=ff(root)).ok is False               # two targets
    la.record_path(root).write_text(json.dumps({"schema": la.SCHEMA, "sha": base, "target": "gone", "tip": base}))
    gone = la.roll_back(root)
    assert (gone.ok, gone.said) == (False, "not rolled back: the target 'gone' cannot be read")
    la.record_path(root).write_text(json.dumps({"schema": la.SCHEMA, "sha": base, "target": "main", "tip": base}))
    already = la.roll_back(root)
    assert already.ok is True and already.last_known_good == base
    git(root, "merge", "-q", "--ff-only", two)
    la.record_path(root).write_text(json.dumps({"schema": la.SCHEMA, "sha": base, "target": "main", "tip": two}))
    git(root, "checkout", "-q", "acc")
    assert la.roll_back(root).ok is False                                   # not on the target
    git(root, "checkout", "-q", "main")
    monkeypatch.setattr(kc, "_running_supervisor",
                        lambda: {"pid": 7, "command_line": "python unified_supervisor.py", "working_dir": str(root)})
    assert la.roll_back(root).ok is False                                   # a kernel holds it


def test_a_rollback_or_a_status_that_breaks_never_raises_and_reports_failure(repo, monkeypatch):
    root, _base, _ = repo

    def broken(*a, **k):
        raise RuntimeError("git unavailable")
    monkeypatch.setattr(la, "last_known_good", broken)
    failed = la.roll_back(root)
    assert (failed.ok, failed.said) == (False, "rollback failed: RuntimeError: git unavailable")
    monkeypatch.setattr(rl, "pending", broken)
    status = la.status(root)
    assert (status.ok, status.said) == (False, "status failed: RuntimeError: git unavailable")


def test_status_names_what_waits_and_why_and_the_last_known_good(repo):
    root, base, (two, _three) = repo
    ready(root, two)
    la.apply_ready(root, promote=lambda sha: ("needs_human_review", "a person"))
    st = la.status(root)
    assert st.ok and st.waiting == [(two, "kernel running")] and st.last_known_good == base
