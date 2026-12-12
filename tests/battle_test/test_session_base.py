"""The session boots from the operator's branch, as it is now.

Real git repositories in tmp_path: an "origin" the operator pushes to and the
execution clone the organism runs in. Pins 2026-10-19, when a pushed cockpit
fix stayed dark through a restart: the clone booted from the previous
session's branch, and nothing brought origin's commits into its main.
"""
from __future__ import annotations

import asyncio
import contextlib
import subprocess
from pathlib import Path

import pytest

from backend.core.ouroboros.battle_test import session_base
from backend.core.ouroboros.battle_test.session_base import settle
from backend.core.ouroboros.governance.worktree_manager import WorktreeManager


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _identity(repo: Path) -> None:
    _git(repo, "config", "user.name", "Test Operator")
    _git(repo, "config", "user.email", "operator@example.invalid")
    _git(repo, "config", "commit.gpgsign", "false")


def _commit(repo: Path, name: str, text: str, msg: str) -> str:
    (repo / name).write_text(text, encoding="utf-8")
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """``(operator, clone)``: the operator's repo pushes to a bare origin the
    clone was cloned from, and the clone sits on a finished session's branch."""
    monkeypatch.delenv("JARVIS_ACCUMULATION_PROMOTION_TARGET", raising=False)
    monkeypatch.delenv(session_base.ENV_SETTLED, raising=False)
    monkeypatch.delenv("JARVIS_SESSION_BASE_ENABLED", raising=False)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    operator = tmp_path / "operator"
    subprocess.run(["git", "clone", "-q", str(origin), str(operator)], check=True,
                   capture_output=True)
    _identity(operator)
    _git(operator, "checkout", "-q", "-b", "main")
    _commit(operator, "app.py", "x = 1\n", "base")
    _git(operator, "push", "-q", "origin", "main")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True,
                   capture_output=True)
    _identity(clone)
    _git(clone, "checkout", "-q", "-b", "ouroboros/battle-test/20261019-213445")
    return operator, clone


def _push(operator: Path, name: str, text: str, msg: str) -> str:
    sha = _commit(operator, name, text, msg)
    _git(operator, "push", "-q", "origin", "main")
    return sha


def _run(clone: Path):
    return asyncio.run(settle(clone))


def test_restart_runs_what_the_operator_pushed(world):
    operator, clone = world
    pushed = _push(operator, "fix.py", "fixed = True\n", "operator fix")
    out = _run(clone)
    assert out.state == "settled" and out.target == "main"
    assert _git(clone, "symbolic-ref", "--short", "HEAD") == "main"
    assert _git(clone, "rev-parse", "HEAD") == pushed == out.head_after
    assert out.integrated == 1 and out.merge_commit == ""
    assert (clone / "fix.py").exists()
    assert out.tree_changed
    assert any("left ouroboros/battle-test/20261019-213445" in n for n in out.notes)


def test_unpushed_landings_and_pushed_fixes_both_survive(world):
    operator, clone = world
    _git(clone, "checkout", "-q", "main")
    landing = _commit(clone, "test_new.py", "def test_x():\n    assert True\n", "O+V landing")
    _git(clone, "checkout", "-q", "-b", "ouroboros/battle-test/20261020-053004")
    pushed = _push(operator, "fix.py", "fixed = True\n", "operator fix")
    out = _run(clone)
    assert out.state == "settled" and out.integrated == 1 and out.merge_commit
    head = _git(clone, "rev-parse", "HEAD")
    assert head == out.merge_commit
    assert _git(clone, "rev-parse", "HEAD^1") == landing   # no landing SHA rewritten
    assert _git(clone, "rev-parse", "HEAD^2") == pushed
    assert (clone / "fix.py").exists() and (clone / "test_new.py").exists()
    assert _git(clone, "status", "--porcelain") == ""


def test_a_conflict_is_reported_never_resolved(world):
    operator, clone = world
    _git(clone, "checkout", "-q", "main")
    landing = _commit(clone, "app.py", "x = 2\n", "O+V edit")
    _git(clone, "checkout", "-q", "-b", "ouroboros/battle-test/s2")
    _push(operator, "app.py", "x = 3\n", "operator edit")
    out = _run(clone)
    assert _git(clone, "rev-parse", "main") == landing        # main untouched
    assert out.integrated == 0
    assert any("conflicts" in n and "app.py" in n and "NOT merged" in n for n in out.notes)
    assert _git(clone, "symbolic-ref", "--short", "HEAD") == "main"
    assert not (Path(_git(clone, "rev-parse", "--absolute-git-dir")) / "MERGE_HEAD").exists()


def test_already_on_main_moves_tree_with_ref(world):
    operator, clone = world
    _git(clone, "checkout", "-q", "main")
    _push(operator, "fix.py", "fixed = True\n", "operator fix")
    out = _run(clone)
    assert out.state == "settled" and (clone / "fix.py").exists()
    assert _git(clone, "status", "--porcelain") == ""


def test_nothing_new_is_unchanged(world):
    _, clone = world
    _git(clone, "checkout", "-q", "main")
    out = _run(clone)
    assert out.state == "unchanged" and not out.tree_changed and out.integrated == 0


def test_a_dirty_tree_is_never_moved(world):
    operator, clone = world
    _push(operator, "fix.py", "fixed = True\n", "operator fix")
    (clone / "app.py").write_text("x = 99\n", encoding="utf-8")
    before = _git(clone, "rev-parse", "HEAD")
    out = _run(clone)
    assert out.state == "refused" and "dirty" in out.notes[0]
    assert _git(clone, "rev-parse", "HEAD") == before
    assert (clone / "app.py").read_text(encoding="utf-8") == "x = 99\n"


def test_an_operation_in_progress_is_never_moved(world):
    _, clone = world
    git_dir = Path(_git(clone, "rev-parse", "--absolute-git-dir"))
    (git_dir / "MERGE_HEAD").write_text(_git(clone, "rev-parse", "HEAD") + "\n")
    out = _run(clone)
    assert out.state == "refused" and "MERGE_HEAD" in out.notes[0]


def test_an_unreachable_remote_still_boots_from_local_main(world):
    _, clone = world
    _git(clone, "remote", "set-url", "origin", str(clone.parent / "gone.git"))
    out = _run(clone)
    # The old session branch sits on main's commit: same files, no re-exec.
    assert out.state == "unchanged" and not out.tree_changed
    assert _git(clone, "symbolic-ref", "--short", "HEAD") == "main"
    assert any("unreachable" in n for n in out.notes)


def test_no_upstream_boots_from_local_branch(world):
    _, clone = world
    _git(clone, "branch", "--unset-upstream", "main")
    out = _run(clone)
    assert any("tracks no upstream" in n for n in out.notes)
    assert _git(clone, "symbolic-ref", "--short", "HEAD") == "main"


def test_a_linked_worktree_keeps_its_own_base(world, tmp_path):
    _, clone = world
    wt = tmp_path / "devtest"
    _git(clone, "worktree", "add", "-q", "-b", "devtest", str(wt), "main")
    out = _run(wt)
    assert out.state == "skipped" and "linked worktree" in out.notes[0]
    assert _git(wt, "symbolic-ref", "--short", "HEAD") == "devtest"


def test_target_checked_out_elsewhere_is_left_alone(world, tmp_path):
    _, clone = world
    _git(clone, "worktree", "add", "-q", str(tmp_path / "other"), "main")
    out = _run(clone)
    assert out.state == "refused" and "checked out at" in out.notes[0]


def test_target_override_is_the_promotion_target(world, monkeypatch):
    operator, clone = world
    _git(operator, "checkout", "-q", "-b", "release")
    _commit(operator, "rel.py", "r = 1\n", "release work")
    _git(operator, "push", "-q", "-u", "origin", "release")
    _git(clone, "fetch", "-q", "origin")
    _git(clone, "branch", "-q", "--track", "release", "origin/release")
    monkeypatch.setenv("JARVIS_ACCUMULATION_PROMOTION_TARGET", "release")
    out = _run(clone)
    assert out.target == "release"
    assert _git(clone, "symbolic-ref", "--short", "HEAD") == "release"


def test_kill_switch(world, monkeypatch):
    _, clone = world
    monkeypatch.setenv("JARVIS_SESSION_BASE_ENABLED", "false")
    before = _git(clone, "rev-parse", "--abbrev-ref", "HEAD")
    assert _run(clone).state == "skipped"
    assert _git(clone, "rev-parse", "--abbrev-ref", "HEAD") == before


def test_git_runner_kills_a_call_past_its_timeout(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    _git(tmp_path, "config", "alias.stall", "!sleep 5")
    mgr = WorktreeManager(repo_root=tmp_path)
    rc, _, err = asyncio.run(mgr._run_git_rc_ex(tmp_path, ["stall"], timeout_s=0.5))
    assert rc == 124 and "timed out" in err


# ---------------------------------------------------------------------------
# The boot seam
# ---------------------------------------------------------------------------


class _Exec(Exception):
    pass


def _boot_module():
    import scripts.ouroboros_battle_test as bt  # the seam's own import, as its tests do
    return bt


def test_boot_reexecs_when_the_tree_changed(monkeypatch, tmp_path):
    bt = _boot_module()
    monkeypatch.delenv(session_base.ENV_SETTLED, raising=False)

    async def _changed(root):
        return session_base.Settlement("settled", "main", "a" * 40, "b" * 40, 1)

    monkeypatch.setattr(session_base, "settle", _changed)
    seen = {}

    def _execv(exe, argv):
        seen["argv"] = argv
        raise _Exec

    monkeypatch.setattr(bt.os, "execv", _execv)
    closed = []
    stack = contextlib.ExitStack()
    stack.callback(lambda: closed.append(True))
    with pytest.raises(_Exec):
        bt._settle_session_base(tmp_path, stack)
    assert closed == [True]                                   # lock released first
    assert bt.os.environ[session_base.ENV_SETTLED] == "b" * 40
    monkeypatch.delenv(session_base.ENV_SETTLED, raising=False)


def test_boot_does_not_reexec_an_unchanged_tree(monkeypatch, tmp_path):
    bt = _boot_module()
    monkeypatch.delenv(session_base.ENV_SETTLED, raising=False)

    async def _same(root):
        return session_base.Settlement("unchanged", "main", "a" * 40, "a" * 40)

    monkeypatch.setattr(session_base, "settle", _same)
    monkeypatch.setattr(bt.os, "execv", lambda *a: (_ for _ in ()).throw(_Exec()))
    bt._settle_session_base(tmp_path, contextlib.ExitStack())


def test_the_reexecuted_image_never_settles_again(monkeypatch, tmp_path):
    bt = _boot_module()
    monkeypatch.setenv(session_base.ENV_SETTLED, "b" * 40)

    async def _never(root):
        raise AssertionError("settled twice")

    monkeypatch.setattr(session_base, "settle", _never)
    bt._settle_session_base(tmp_path, contextlib.ExitStack())
