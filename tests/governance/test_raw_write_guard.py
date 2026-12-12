from __future__ import annotations
from backend.core.ouroboros.governance import tool_executor as te

def test_raw_write_denied_in_primary_autonomous(monkeypatch):
    monkeypatch.setenv("JARVIS_DETERMINISTIC_ISOLATION_LOCK_ENABLED", "true")
    assert te._deny_primary_raw_write(is_primary=True, autonomous=True) is True

def test_raw_write_allowed_in_worktree(monkeypatch):
    monkeypatch.setenv("JARVIS_DETERMINISTIC_ISOLATION_LOCK_ENABLED", "true")
    assert te._deny_primary_raw_write(is_primary=False, autonomous=True) is False

def test_raw_write_allowed_for_operator(monkeypatch):
    monkeypatch.setenv("JARVIS_DETERMINISTIC_ISOLATION_LOCK_ENABLED", "true")
    assert te._deny_primary_raw_write(is_primary=True, autonomous=False) is False

def test_raw_write_guard_off_when_lock_disabled(monkeypatch):
    monkeypatch.setenv("JARVIS_DETERMINISTIC_ISOLATION_LOCK_ENABLED", "false")
    assert te._deny_primary_raw_write(is_primary=True, autonomous=True) is False


# The guard's reach is read from the manifests: any tool with a write
# capability on a ``path`` argument. delete_file was once missed by a
# hand-written pair, and web_cite (a ledger write, no path) must stay out.

import pytest
from pathlib import Path


def _evaluate(name, args, monkeypatch, tmp_path):
    from backend.core.ouroboros.governance import execution_context as ec
    monkeypatch.setenv("JARVIS_DETERMINISTIC_ISOLATION_LOCK_ENABLED", "true")
    monkeypatch.setattr(ec, "is_primary_checkout", lambda root: True)
    monkeypatch.setattr(ec, "is_autonomous", lambda root: True)
    ctx = te.PolicyContext(repo="jarvis", repo_root=tmp_path, op_id="op-0e",
                           call_id="op-0e:r0:t0", round_index=0, risk_tier=None,
                           is_read_only=False)
    return te.GoverningToolPolicy(repo_roots={"jarvis": tmp_path}).evaluate(
        te.ToolCall(name=name, arguments=args), ctx)


@pytest.mark.parametrize("name,args", [
    ("edit_file", {"path": "a.py", "old_text": "x", "new_text": "y"}),
    ("write_file", {"path": "a.py", "content": "x"}),
    ("delete_file", {"path": "a.py"}),
])
def test_every_file_writer_is_guarded(name, args, monkeypatch, tmp_path):
    got = _evaluate(name, args, monkeypatch, tmp_path)
    assert got.reason_code == "tool.denied.primary_checkout_raw_write", got


def test_a_ledger_writer_is_not_a_file_writer(monkeypatch, tmp_path):
    got = _evaluate("web_cite", {"url": "https://example.invalid", "fragment": "f"},
                    monkeypatch, tmp_path)
    assert got.reason_code != "tool.denied.primary_checkout_raw_write"


# git_diff's ref is model text: an option in disguise must never reach git.

def test_a_ref_cannot_smuggle_a_git_option(tmp_path):
    import subprocess
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "f").write_text("a\n")
    subprocess.run(["git", "add", "f"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "a"],
                   cwd=tmp_path, check=True)
    backend = te.ToolExecutor(repo_root=tmp_path)
    target = tmp_path / "pwned"
    out = backend._git_diff({"ref": f"--output={target}"})
    assert not target.exists(), out
    # A real ref still works: the working-tree change shows against HEAD.
    (tmp_path / "f").write_text("b\n")
    assert "+b" in backend._git_diff({"ref": "HEAD"})
