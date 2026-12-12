"""The live checkout guard: git does not move the code under a running kernel.

Real repositories, the real installed hooks (``scripts/hooks``), real git
commands. The "kernel" is a ``sleep`` process recorded as one
(``kernel_runtime_identity``), so its pid and start time are a live
process's and nothing here is patched between git and the decision.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Dict, Iterator, List

import pytest

from backend.core import git_head, kernel_runtime_identity as kri, live_checkout_guard as guard
from backend.core import process_identity
from backend.core.git_mutex_hook import ALLOW, BLOCK, decide as hook_decide

REPO_ROOT = Path(__file__).resolve().parents[2]
HOOK_SRC = REPO_ROOT / "scripts" / "hooks"


def git(repo: Path, *args: str, env: Dict[str, str] = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=check, env=env)


def sha(repo: Path, rev: str = "HEAD") -> str:
    return git(repo, "rev-parse", rev).stdout.strip()


def commit(repo: Path, name: str, env: Dict[str, str] = None) -> str:
    (repo / name).write_text(name + "\n")
    git(repo, "add", name, env=env)
    git(repo, "commit", "-q", "-m", name, env=env)
    return sha(repo)


def install_hooks(repo: Path) -> None:
    hooks = Path(git(repo, "rev-parse", "--git-common-dir").stdout.strip())
    hooks = (hooks if hooks.is_absolute() else repo / hooks) / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    for name in ("_git_mutex_bridge.sh", "reference-transaction"):
        shutil.copy2(HOOK_SRC / name, hooks / name)
        (hooks / name).chmod(0o755)
    git(repo, "config", "core.hooksPath", str(hooks))


@pytest.fixture
def home() -> Path:
    """This test's runtime folder (tests/conftest.py gives each test its own,
    by JARVIS_RUNTIME_DIR, which the hook's process inherits)."""
    h = kri.path().parent
    h.mkdir(parents=True, exist_ok=True)
    return h


@pytest.fixture
def world(tmp_path: Path, home: Path) -> Iterator[Dict[str, Path]]:
    """upstream <- live (main, two commits, hooks installed), a branch
    'side' two commits apart, and a linked worktree on 'other'."""
    upstream = tmp_path / "upstream"
    upstream.mkdir()
    git(upstream, "init", "-q", "-b", "main")
    for repo in (upstream,):
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "T")
        git(repo, "config", "commit.gpgsign", "false")
    commit(upstream, "a")
    commit(upstream, "b")
    live = tmp_path / "live"
    git(tmp_path, "clone", "-q", str(upstream), str(live))
    git(live, "config", "user.email", "t@example.com")
    git(live, "config", "user.name", "T")
    git(live, "config", "commit.gpgsign", "false")
    git(live, "branch", "side", "HEAD~1")
    git(live, "branch", "other", "HEAD")
    git(live, "branch", "twin", "HEAD")
    install_hooks(live)
    wt = tmp_path / "wt"
    git(live, "worktree", "add", "-q", str(wt), "other")
    yield {"upstream": upstream, "live": live, "wt": wt, "home": home}


@pytest.fixture
def kernel() -> Iterator[subprocess.Popen]:
    proc = subprocess.Popen(["sleep", "300"])
    try:
        yield proc
    finally:
        proc.kill()
        proc.wait()


def record(home: Path, live: Path, proc_pid: int, *, started: float = None, **over) -> kri.Identity:
    git_dir = git_head.git_dir_of(live)
    at = git_head.head(git_dir)
    identity = kri.Identity(
        run="r1", pid=proc_pid,
        started=process_identity.process_started_at(proc_pid) if started is None else started,
        boot=kri._boot_time() or 0.0, exe="/bin/sleep", checkout_root=os.path.realpath(live),
        git_dir=str(git_dir), boot_sha=at.sha, boot_branch_ref=at.ref, boot_dirty=False,
        preparation_hash="p1", written_at=0.0)
    if over:
        identity = kri.Identity(**{**identity.__dict__, **over})
    kri.write(identity, home / kri.NAME)
    return identity


def hook_env(home: Path, **extra: str) -> Dict[str, str]:
    env = dict(os.environ)
    for name in ("JARVIS_GIT_TXN_TOKEN", "JARVIS_ALLOW_LIVE_CHECKOUT_MOVE", "JARVIS_GIT_HOOK_STRICT", "GIT_DIR"):
        env.pop(name, None)
    env.update(JARVIS_GIT_MUTEX_HOOK_ROOT=str(REPO_ROOT), JARVIS_GIT_HOOK_ENABLED="true")
    env.update(extra)
    return env


def refused(done: subprocess.CompletedProcess) -> bool:
    return done.returncode != 0 and "LIVE CHECKOUT -- operation refused" in done.stderr


# -- what is refused: every way of moving the live checkout ---------------------------------------------

@pytest.mark.parametrize("how", ["pull", "switch", "checkout_detach", "reset", "merge", "rebase", "commit"])
def test_moving_the_live_checkout_is_refused(world, kernel, how):
    live, home = world["live"], world["home"]
    env = hook_env(home)
    commit(world["upstream"], "c")
    if how in ("merge", "rebase"):
        git(live, "fetch", "-q", env=env)
    record(home, live, kernel.pid)
    before = sha(live)
    if how == "commit":
        (live / "n").write_text("n\n")
        git(live, "add", "n", env=env)
    argv = {"pull": ["pull", "-q", "--ff-only"], "switch": ["switch", "-q", "side"],
            "checkout_detach": ["checkout", "-q", "--detach", "HEAD~1"], "reset": ["reset", "-q", "--hard", "HEAD~1"],
            "merge": ["merge", "-q", "--ff-only", "origin/main"], "rebase": ["rebase", "-q", "side"],
            "commit": ["commit", "-q", "-m", "n"]}[how]
    if how == "rebase":
        commit(live, "local", env=hook_env(home, JARVIS_ALLOW_LIVE_CHECKOUT_MOVE="1"))
        record(home, live, kernel.pid)
        before = sha(live)
        argv = ["rebase", "-q", "origin/main"]
    done = git(live, *argv, env=env, check=False)
    assert refused(done), done.stderr
    assert sha(live) == before
    assert git_head.head(git_head.git_dir_of(live)).ref == "refs/heads/main"
    git(live, "rebase", "--abort", env=env, check=False)


def test_the_live_branch_cannot_be_moved_from_another_worktree(world, kernel):
    live, wt, home = world["live"], world["wt"], world["home"]
    record(home, live, kernel.pid)
    before = sha(live)
    done = git(wt, "update-ref", "refs/heads/main", sha(live, "side"), env=hook_env(home), check=False)
    assert refused(done), done.stderr
    assert sha(live, "refs/heads/main") == before
    done = git(wt, "branch", "-D", "main", env=hook_env(home), check=False)
    assert done.returncode != 0 and sha(live, "refs/heads/main") == before


def test_the_refusal_names_the_kernel_and_the_way_out(world, kernel):
    live, home = world["live"], world["home"]
    record(home, live, kernel.pid)
    done = git(live, "reset", "-q", "--hard", "HEAD~1", env=hook_env(home), check=False)
    assert f"PID {kernel.pid}" in done.stderr
    assert "Stop JARVIS first" in done.stderr
    assert "JARVIS_ALLOW_LIVE_CHECKOUT_MOVE=1" in done.stderr


# -- what is allowed ------------------------------------------------------------------------------------

def test_fetch_tags_stash_and_other_branches_pass(world, kernel):
    live, home = world["live"], world["home"]
    env = hook_env(home)
    record(home, live, kernel.pid)
    before = sha(live)
    commit(world["upstream"], "c")
    assert git(live, "fetch", "-q", env=env, check=False).returncode == 0
    assert sha(live, "origin/main") == sha(world["upstream"])
    assert git(live, "tag", "t1", env=env, check=False).returncode == 0
    assert git(live, "branch", "-f", "side", "HEAD", env=env, check=False).returncode == 0
    (live / "a").write_text("edited\n")
    assert git(live, "stash", "-q", env=env, check=False).returncode == 0
    assert git(live, "stash", "pop", "-q", env=env, check=False).returncode == 0
    assert sha(live) == before


def test_switching_to_a_branch_at_the_same_commit_passes(world, kernel):
    live, home = world["live"], world["home"]
    record(home, live, kernel.pid)
    before = sha(live)
    assert git(live, "switch", "-q", "twin", env=hook_env(home), check=False).returncode == 0
    assert sha(live) == before


def test_a_linked_worktree_moves_freely(world, kernel):
    live, wt, home = world["live"], world["wt"], world["home"]
    env = hook_env(home)
    record(home, live, kernel.pid)
    commit(wt, "in_worktree", env=env)
    assert git(wt, "reset", "-q", "--hard", "HEAD~1", env=env, check=False).returncode == 0
    assert git(wt, "switch", "-q", "--detach", "side", env=env, check=False).returncode == 0


def test_no_live_kernel_nothing_refused(world, kernel):
    """The landing path's case (landing_apply / main_promoter): they move the
    checkout only when no kernel runs from it, and nothing refuses them."""
    live, home = world["live"], world["home"]
    env = hook_env(home)
    commit(world["upstream"], "c")
    assert git(live, "pull", "-q", "--ff-only", env=env, check=False).returncode == 0
    assert sha(live) == sha(world["upstream"])


def test_a_dead_kernel_refuses_nothing(world):
    live, home = world["live"], world["home"]
    gone = subprocess.Popen(["true"])
    gone.wait()
    record(home, live, gone.pid, started=1.0)
    assert git(live, "reset", "-q", "--hard", "HEAD~1", env=hook_env(home), check=False).returncode == 0


def test_a_recycled_pid_is_not_the_kernel(world, kernel):
    """The pid is alive, but it started at another time: another program."""
    live, home = world["live"], world["home"]
    record(home, live, kernel.pid, started=process_identity.process_started_at(kernel.pid) - 3600)
    assert git(live, "reset", "-q", "--hard", "HEAD~1", env=hook_env(home), check=False).returncode == 0


def test_a_kernel_from_before_a_reboot_is_not_live(world, kernel):
    live, home = world["live"], world["home"]
    record(home, live, kernel.pid, boot=(kri._boot_time() or 0.0) - 86400)
    assert git(live, "reset", "-q", "--hard", "HEAD~1", env=hook_env(home), check=False).returncode == 0


def test_the_override_lets_one_command_through_and_is_audited(world, kernel):
    live, home = world["live"], world["home"]
    record(home, live, kernel.pid)
    target = sha(live, "HEAD~1")
    done = git(live, "reset", "-q", "--hard", "HEAD~1",
               env=hook_env(home, JARVIS_ALLOW_LIVE_CHECKOUT_MOVE="1"), check=False)
    assert done.returncode == 0, done.stderr
    assert sha(live) == target
    assert "JARVIS_ALLOW_LIVE_CHECKOUT_MOVE set: allowing" in done.stderr
    audit = home / guard.AUDIT_NAME
    assert stat.S_IMODE(audit.stat().st_mode) == 0o600
    rows = [json.loads(line) for line in audit.read_text().splitlines()]
    assert rows and rows[-1]["kernel_pid"] == kernel.pid and "refs/heads/main" in rows[-1]["refs"]


# -- the hook never bricks git ------------------------------------------------------------------------

def test_an_unreadable_record_fails_open_and_says_so(world, kernel):
    live, home = world["live"], world["home"]
    (home / kri.NAME).write_text("{not json")
    done = git(live, "reset", "-q", "--hard", "HEAD~1", env=hook_env(home), check=False)
    assert done.returncode == 0
    assert "[live-checkout] could not tell" in done.stderr


def test_strict_mode_refuses_when_the_check_cannot_be_made(world, kernel):
    live, home = world["live"], world["home"]
    (home / kri.NAME).write_text("{not json")
    before = sha(live)
    done = git(live, "reset", "-q", "--hard", "HEAD~1", env=hook_env(home, JARVIS_GIT_HOOK_STRICT="true"),
               check=False)
    assert done.returncode != 0 and sha(live) == before


def test_no_live_kernel_never_reads_the_transaction(home):

    def untouchable() -> Iterator[str]:
        raise AssertionError("stdin was read with no live kernel")
        yield ""  # pragma: no cover
    assert guard.decide(untouchable(), identity_target=home / kri.NAME) == guard.Verdict(False)
    assert hook_decide("reference-transaction", ["prepared"], stdin=untouchable()) == ALLOW


def test_the_kernel_itself_is_never_refused(world, home):
    live = world["live"]
    identity = record(home, live, os.getpid())
    assert identity.pid == os.getpid()
    lines = [f"{sha(live)} {sha(live, 'side')} refs/heads/main"]
    verdict = guard.decide(lines, cwd=live, env={}, identity_target=home / kri.NAME)
    assert verdict == guard.Verdict(False)


def test_hook_blocks_with_the_sentinel(world, kernel, monkeypatch):
    live, home = world["live"], world["home"]
    record(home, live, kernel.pid)
    monkeypatch.setattr(kri, "path", lambda: home / kri.NAME)
    monkeypatch.chdir(live)
    for name in ("GIT_DIR", "JARVIS_ALLOW_LIVE_CHECKOUT_MOVE", "JARVIS_GIT_TXN_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_GIT_HOOK_ENABLED", "true")
    lines = [f"{sha(live)} {sha(live, 'side')} refs/heads/main"]
    assert hook_decide("reference-transaction", ["prepared"], stdin=lines) == BLOCK
    assert hook_decide("reference-transaction", ["committed"], stdin=lines) == ALLOW


# -- the rule itself ----------------------------------------------------------------------------------

def test_rule_ignores_the_old_value_git_reports(world, kernel, home):
    """git reports a zero OLD value when the caller did not check it; the
    current value is read, so a no-op update is never taken for a move."""
    live = world["live"]
    identity = record(home, live, kernel.pid)
    zero = "0" * 40
    here = git_head.git_dir_of(live)
    assert guard.refusal([guard.Update(zero, sha(live), "refs/heads/main")], here, identity) is None
    assert guard.refusal([guard.Update(zero, "ref:refs/heads/twin", "HEAD")], here, identity) is None
    assert guard.refusal([guard.Update(zero, "ref:refs/heads/side", "HEAD")], here, identity)
    assert guard.refusal([guard.Update(sha(live), zero, "refs/heads/main")], here, identity)
    assert guard.refusal([guard.Update(zero, sha(live, "side"), "ORIG_HEAD")], here, identity) is None


def test_rule_guards_the_branch_the_kernel_started_on_too(world, kernel, home):
    live, wt = world["live"], world["wt"]
    identity = record(home, live, kernel.pid, boot_branch_ref="refs/heads/other")
    update = [guard.Update("0" * 40, sha(live, "side"), "refs/heads/other")]
    assert guard.refusal(update, git_head.git_dir_of(wt), identity)


def test_parse_reads_only_whole_lines():
    assert guard.parse(["a b refs/heads/x\n", "junk\n", "", "c d HEAD"]) == [
        guard.Update("a", "b", "refs/heads/x"), guard.Update("c", "d", "HEAD")]


def test_git_dir_here_follows_git_dir_then_the_working_directory(world):
    live, wt = world["live"], world["wt"]
    assert guard.git_dir_here({}, live) == git_head.git_dir_of(live)
    named = git_head.git_dir_of(wt)
    assert guard.git_dir_here({"GIT_DIR": str(named)}, live) == named
    assert guard.git_dir_here({"GIT_DIR": ".git"}, live) == Path(os.path.realpath(live / ".git"))


def test_a_degraded_mutex_still_guards_the_live_checkout(world, kernel, monkeypatch):
    """The mutex probe failing (non-strict) is no reason to skip the second rule."""
    from backend.core import git_transaction_lock
    live, home = world["live"], world["home"]
    record(home, live, kernel.pid)
    monkeypatch.chdir(live)
    monkeypatch.delenv("JARVIS_GIT_HOOK_STRICT", raising=False)
    monkeypatch.setenv("JARVIS_GIT_HOOK_ENABLED", "true")

    def broken():
        raise OSError("lock dir gone")
    monkeypatch.setattr(git_transaction_lock, "probe_lock", broken)
    lines = [f"{sha(live)} {sha(live, 'side')} refs/heads/main"]
    assert hook_decide("reference-transaction", ["prepared"], stdin=lines) == BLOCK
    assert hook_decide("reference-transaction", ["prepared"], stdin=[f"{sha(live)} {sha(live)} refs/heads/main"]) == ALLOW
