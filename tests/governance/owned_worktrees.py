"""A real operator checkout with a real worktree of O+V's own in it, for tests."""
from __future__ import annotations

import subprocess
from pathlib import Path


def git(root, *args) -> str:
    done = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, (args, done.stderr)
    return done.stdout.strip()


def make_checkout(path: Path) -> Path:
    path.mkdir(parents=True)
    git(path, "init", "-q")
    git(path, "config", "user.email", "t@t")
    git(path, "config", "user.name", "t")
    (path / "code.py").write_text("def foo():\n    return 1\n")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "base")
    return path


def add_worktree(checkout: Path, where: Path, branch: str = "ouroboros/auto/t") -> Path:
    where.parent.mkdir(parents=True, exist_ok=True)
    git(checkout, "worktree", "add", "-q", "-b", branch, str(where))
    return where


def make_owned(tmp_path: Path) -> "tuple[Path, Path]":
    """``(the operator's checkout, O+V's own worktree in it)``."""
    checkout = make_checkout(tmp_path / "checkout")
    return checkout, add_worktree(checkout, checkout / ".worktrees" / "ouroboros__auto__t")
