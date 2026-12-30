"""Suspending and resuming O+V never reads or changes the operator's uncommitted edits.

O+V runs with the operator's checkout as its working folder and works in a worktree of
its own. Suspend used to snapshot the working folder -- the operator's edits -- and
resume applied that snapshot there again, bringing back what they had undone since.
Real git throughout: what is proven here is git's own answer about a folder.
"""
from __future__ import annotations

import asyncio
import os
import shutil
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.governance import execution_context
from backend.core.ouroboros.governance import fsm_checkpoint as CK
from backend.core.ouroboros.governance import in_flight_registry as R
from backend.core.ouroboros.governance import workspace_checkpoint as WC
from backend.core.ouroboros.governance.execution_context import owned_worktree
from backend.core.ouroboros.governance.intake.unified_intake_router import UnifiedIntakeRouter
from tests.governance.owned_worktrees import add_worktree, git, make_checkout, make_owned

MINE, THEIRS = "x = 'O+V was here'\n", "x = 'the operator was here'\n"
WORKSPACE = "JARVIS_AUTO_COMMIT_WORKSPACE"


@pytest.fixture()
def trees(tmp_path, monkeypatch):
    """The process stands in the checkout, as the engine does; its workspace is armed."""
    checkout, worktree = make_owned(tmp_path)
    for name in ("JARVIS_FSM_WORKSPACE_ROOT", "JARVIS_WORKTREE_BASE", "GIT_DIR", "GIT_WORK_TREE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_FSM_WORKSPACE_STASH_ENABLED", "true")
    monkeypatch.setenv(WORKSPACE, str(worktree))
    monkeypatch.setenv("JARVIS_CHECKPOINT_DIR", str(tmp_path / "booted"))
    monkeypatch.setenv("JARVIS_CHECKPOINT_HMAC_SECRET", "a test's own")
    monkeypatch.chdir(checkout)
    R.reset_default_registry()
    yield SimpleNamespace(checkout=checkout, worktree=worktree, base=str(tmp_path / "ck"))
    R.reset_default_registry()


def _register(op_id):
    ctx = SimpleNamespace(op_id=op_id, description="d", target_files=["code.py"], phase="GENERATE")
    R.register_op_safely(op_id, ctx_ref=ctx, last_phase_name="GENERATE")


def _suspend(trees, op_id="op-1"):
    _register(op_id)
    assert CK.capture_inflight(base_dir=trees.base, reason="SIGTERM") >= 1
    return CK.list_pending(base_dir=trees.base)


def _next_boot():
    """The router's own resume pass; the operations it put back to work."""
    resumed = []

    async def ingest(envelope):
        resumed.append(envelope)
        return "enqueued"

    async def nothing_refused(_checkpoint):
        return ""
    router = SimpleNamespace(ingest=ingest, _resume_refusal=nothing_refused)
    asyncio.run(UnifiedIntakeRouter._hydrate_fsm_checkpoints(router))
    return resumed


def _snapshot(root, text):
    (root / "code.py").write_text(text)
    return git(root, "stash", "create")


# -- the operator's checkout ------------------------------------------------------------


def test_edits_the_operator_undid_stay_undone(trees, monkeypatch):
    """The defect itself, through the doors a real stop and a real boot use."""
    monkeypatch.delenv(WORKSPACE)                             # the working folder is all there is
    (trees.checkout / "code.py").write_text(THEIRS)
    _register("op-1")
    assert CK.capture_inflight(reason="SIGTERM") == 1
    git(trees.checkout, "checkout", "--", "code.py")          # the operator changes their mind
    assert len(_next_boot()) == 1                             # the operation does resume
    assert (trees.checkout / "code.py").read_text() == "def foo():\n    return 1\n"


def test_a_boot_brings_its_own_edits_back_to_its_own_worktree(trees):
    (trees.worktree / "code.py").write_text(MINE)
    _register("op-1")
    assert CK.capture_inflight(reason="SIGTERM") == 1
    git(trees.worktree, "checkout", "--", "code.py")
    assert len(_next_boot()) == 1
    assert (trees.worktree / "code.py").read_text() == MINE
    assert git(trees.checkout, "diff") == ""


def test_a_checkpoint_from_before_the_fix_is_applied_nowhere(trees):
    """Its snapshot holds the operator's edits: not for their checkout, nor for O+V's tree."""
    ref = _snapshot(trees.checkout, THEIRS)
    git(trees.checkout, "checkout", "--", "code.py")
    assert CK.write_checkpoint(CK.FSMCheckpoint(op_id="old", phase="APPLY", workspace_stash_ref=ref),
                               base_dir=trees.base)
    assert CK.restore_workspace_stashes(CK.list_pending(base_dir=trees.base)) == 0
    assert git(trees.checkout, "diff") == "" and git(trees.worktree, "diff") == ""


@pytest.mark.parametrize("spelling", ["plain", "symlink"])
def test_the_checkout_is_refused_however_it_is_spelled(trees, tmp_path, monkeypatch, spelling):
    where = trees.checkout
    if spelling == "symlink":
        where = trees.checkout / ".worktrees" / "looks_owned"      # reads like a worktree's path
        where.symlink_to(trees.checkout, target_is_directory=True)
    ref = _snapshot(trees.checkout, THEIRS)
    git(trees.checkout, "checkout", "--", "code.py")
    monkeypatch.setenv(WORKSPACE, str(where))
    assert owned_worktree(where) is None and CK.own_workspace() is None
    assert WC.apply_stash_ref(where, ref) is False
    assert git(trees.checkout, "diff") == ""


def test_the_checkout_is_not_ovs_even_inside_the_folder_it_makes_worktrees_in(trees, monkeypatch):
    monkeypatch.setenv("JARVIS_WORKTREE_BASE", str(trees.checkout.parent))
    assert owned_worktree(trees.worktree) is not None and owned_worktree(trees.checkout) is None


# -- O+V's own worktree -----------------------------------------------------------------


def test_its_own_edits_survive_and_the_operators_are_left_alone(trees):
    (trees.checkout / "code.py").write_text(THEIRS)
    (trees.worktree / "code.py").write_text(MINE)
    pending = _suspend(trees)
    assert pending[0].workspace_tree == os.path.realpath(trees.worktree)
    git(trees.worktree, "checkout", "--", "code.py")
    assert CK.restore_workspace_stashes(pending) == 1
    assert (trees.worktree / "code.py").read_text() == MINE
    assert (trees.checkout / "code.py").read_text() == THEIRS


def test_a_worktree_reached_through_a_symlink_is_still_its_own(trees, tmp_path):
    link = tmp_path / "link"
    link.symlink_to(trees.worktree, target_is_directory=True)
    assert str(owned_worktree(link)) == os.path.realpath(trees.worktree)


def test_a_worktree_whose_link_to_the_repository_is_a_symlink_is_still_its_own(trees, tmp_path):
    alias = tmp_path / "alias"
    alias.symlink_to(trees.checkout, target_is_directory=True)
    link = trees.worktree / ".git"
    link.write_text("gitdir: %s\n" % (alias / ".git" / "worktrees" / trees.worktree.name))
    assert str(owned_worktree(trees.worktree)) == os.path.realpath(trees.worktree)


def test_a_git_that_answers_with_unresolved_paths_is_understood(trees, tmp_path, monkeypatch):
    """Git resolves links on macOS and Linux; the proof does not lean on that."""
    alias = tmp_path / "alias"
    alias.symlink_to(trees.checkout, target_is_directory=True)
    top = alias / ".worktrees" / trees.worktree.name
    said = [alias / ".git" / "worktrees" / trees.worktree.name, alias / ".git", top]
    monkeypatch.setattr(execution_context, "_run_git", lambda *_a: "\n".join(map(str, said)))
    assert str(owned_worktree(top)) == os.path.realpath(trees.worktree)


def test_switched_off_a_snapshot_already_taken_is_not_applied(trees, monkeypatch):
    (trees.worktree / "code.py").write_text(MINE)
    pending = _suspend(trees)
    git(trees.worktree, "checkout", "--", "code.py")
    monkeypatch.setenv("JARVIS_FSM_WORKSPACE_STASH_ENABLED", "false")
    assert CK.restore_workspace_stashes(pending) == 0
    assert git(trees.worktree, "diff") == ""


def test_operations_suspended_together_share_one_restore(trees, monkeypatch):
    (trees.worktree / "code.py").write_text(MINE)
    _suspend(trees, "op-1")
    pending = _suspend(trees, "op-2")
    refs = {cp.workspace_stash_ref for cp in pending}
    asked = []
    monkeypatch.setattr(CK, "restore_workspace_stash", lambda cp: asked.append(cp.workspace_stash_ref) or True)
    assert len(pending) == 2 and CK.restore_workspace_stashes(pending) == len(refs)
    assert sorted(asked) == sorted(refs)


def test_a_snapshot_is_not_merged_onto_another_commit(trees):
    """Drift: applying it would leave stale edits, or conflict markers, in the worktree."""
    ref = _snapshot(trees.worktree, MINE)
    git(trees.worktree, "checkout", "--", "code.py")
    (trees.worktree / "other.py").write_text("y = 1\n")
    git(trees.worktree, "add", "other.py")
    git(trees.worktree, "commit", "-qm", "moved on")
    assert WC.apply_stash_ref(trees.worktree, ref) is False
    assert git(trees.worktree, "status", "--porcelain") == ""


# -- worktrees that are not there, or not O+V's -----------------------------------------


@pytest.mark.parametrize("left", ["nothing", "husk"])
def test_a_worktree_removed_during_standby_resumes_without_its_snapshot(trees, left):
    (trees.worktree / "code.py").write_text(MINE)
    pending = _suspend(trees)
    shutil.rmtree(trees.worktree)
    if left == "husk":                     # git answers for the checkout around such a folder
        (trees.worktree / ".jarvis").mkdir(parents=True)
    assert owned_worktree(trees.worktree) is None
    assert CK.restore_workspace_stashes(pending) == 0
    assert CK.build_resume_envelope(pending[0])["op_id"] == "op-1"
    assert git(trees.checkout, "diff") == ""


def test_the_operators_own_worktree_is_not_ovs(trees, tmp_path, monkeypatch):
    theirs = add_worktree(trees.checkout, tmp_path / "their-worktrees" / "feature", "feature")
    ref = _snapshot(theirs, THEIRS)
    git(theirs, "checkout", "--", "code.py")
    assert owned_worktree(theirs) is None
    assert WC.apply_stash_ref(theirs, ref) is False
    monkeypatch.setenv("JARVIS_WORKTREE_BASE", str(tmp_path / "their-worktrees"))
    assert owned_worktree(theirs) is not None      # the folder is what made the difference


def test_only_the_top_of_a_worktree_is_the_worktree(trees):
    inside = trees.worktree / "pkg"
    inside.mkdir()
    assert owned_worktree(inside) is None


def test_a_separate_repository_in_ovs_folder_is_not_its_worktree(trees):
    assert owned_worktree(make_checkout(trees.checkout / ".worktrees" / "clone")) is None


def test_a_worktree_of_a_repository_with_no_checkout_is_not_ovs(trees, tmp_path):
    """O+V works beside the operator's checkout; a bare repository has none."""
    bare, where = tmp_path / "bare.git", tmp_path / ".worktrees" / "wt"
    git(tmp_path, "clone", "-q", "--bare", str(trees.checkout), str(bare))
    where.parent.mkdir()
    git(bare, "worktree", "add", "-q", "-b", "ouroboros/auto/b", str(where))
    assert owned_worktree(where) is None
