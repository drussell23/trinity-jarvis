"""Tests for sandbox_exec.py + seatbelt_sandbox.py — dual kernel sandboxes, fail-closed.

Verifies:
  (a) Container backend via injected fake docker_run: --network none, /work:ro on bash,
      and FULL captured stdout + stderr plumbed back from pytest (unblinding L2 repair).
  (b) Fail-closed invariant when JARVIS_RUNTIME_SANDBOX_ENABLED=false or when either
      backend reports SPAWN_FAILED / POLICY_VIOLATION — NEVER falls through unsandboxed.
  (c) First-class macOS Seatbelt (sandbox-exec) peer:
      - dynamic per-worktree SBPL generation + SBPL control-char injection rejection;
      - outside-worktree write blocked at XNU VFS (EPERM);
      - .git / .jarvis write blocked even in worktree-writable mode;
      - sandbox_run_bash mounts worktree read-only;
      - outbound network egress blocked at XNU socket layer (EPERM);
      - AppleEvents blocked;
      - .env secret file read blocked at XNU VFS + secret env vars & agent CLI paths scrubbed;
      - native macOS framework (Quartz / pyobjc) + asyncio pytest passes without Docker,
        and failing pytest returns full assertion diff in stdout.
"""
from __future__ import annotations

import asyncio
import os
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

import backend.core.ouroboros.governance.sandbox_exec as sx
from backend.core.ouroboros.governance.container_sandbox import (
    ContainmentBreach,
    build_container_argv,
)


def test_bash_runs_in_container_via_injected_runner(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "true")

    async def fake_docker(argv, timeout):
        assert "--network" in argv and "none" in argv  # air-gap enforced
        return (0, "ok", "")

    r = asyncio.run(
        sx.sandbox_run_bash("ls", worktree=str(tmp_path), docker_run=fake_docker)
    )
    assert r.ok and not r.denied
    assert r.stdout == "ok"


def test_fail_closed_when_sandbox_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "false")

    r = asyncio.run(
        sx.sandbox_run_bash("ls", worktree=str(tmp_path))
    )
    assert r.denied and not r.ok  # NEVER runs unsandboxed


def test_run_tests_fail_closed_when_sandbox_disabled(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "false")

    r = asyncio.run(
        sx.sandbox_run_tests(["tests/"], worktree=str(tmp_path))
    )
    assert r.denied and not r.ok  # fail-closed for run_tests vector too


def test_run_tests_in_container_via_injected_runner_plumbs_full_stdout_and_stderr(monkeypatch, tmp_path):
    monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "true")

    pytest_out = (
        "FAILED tests/test_math.py::test_add - AssertionError: assert 4 == 5\n"
        "E       assert 4 == 5\n"
        "1 failed, 2 passed in 0.08s\n"
    )

    async def fake_docker(argv, timeout):
        assert "--network" in argv and "none" in argv
        return (1, pytest_out, "warning: deprecation\n")

    r = asyncio.run(
        sx.sandbox_run_tests(["tests/"], worktree=str(tmp_path), docker_run=fake_docker)
    )
    assert not r.ok and not r.denied
    assert r.returncode == 1
    assert "AssertionError: assert 4 == 5" in r.stdout
    assert "warning: deprecation" in r.stderr


def test_bash_fail_closed_on_spawn_failed_breach(monkeypatch, tmp_path):
    """Verify sandbox_run_bash denies when container breach=SPAWN_FAILED (fail-closed)."""
    monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "true")
    monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_BACKEND", "container")

    @dataclass(frozen=True)
    class FakeContainerResult:
        breach: ContainmentBreach
        ok: bool
        stdout: str
        stderr: str
        returncode: int
        diagnostic: str

    async def fake_run_in_container(*args, **kwargs):
        return FakeContainerResult(
            breach=ContainmentBreach.SPAWN_FAILED,
            ok=False,
            stdout="",
            stderr="Docker spawn failed",
            returncode=None,
            diagnostic="Docker spawn failed",
        )

    monkeypatch.setattr(
        "backend.core.ouroboros.governance.container_sandbox.run_in_container",
        fake_run_in_container,
    )

    r = asyncio.run(
        sx.sandbox_run_bash("ls", worktree=str(tmp_path))
    )
    assert r.denied and not r.ok


def test_sandbox_run_bash_mounts_read_only(monkeypatch, tmp_path):
    """sandbox_run_bash MUST mount /work:ro — never :rw."""
    monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "true")

    captured: list[list[str]] = []

    async def fake_docker(argv, timeout):
        captured.append(list(argv))
        return (0, "ok", "")

    asyncio.run(
        sx.sandbox_run_bash("ls", worktree=str(tmp_path), docker_run=fake_docker)
    )
    assert captured, "fake_docker was never called"
    argv = captured[0]
    mount_flags = [a for a in argv if ":/work" in a]
    assert mount_flags
    assert all(":/work:ro" in f for f in mount_flags)
    assert not any(":/work:rw" in f for f in mount_flags)


def test_build_container_argv_read_only_true_produces_ro(tmp_path):
    argv = build_container_argv("pass", worktree=str(tmp_path), read_only=True)
    mount_flags = [a for a in argv if ":/work" in a]
    assert mount_flags and any(":/work:ro" in f for f in mount_flags)
    assert not any(":/work:rw" in f for f in mount_flags)


def test_build_container_argv_default_produces_rw(tmp_path):
    argv = build_container_argv("pass", worktree=str(tmp_path))
    mount_flags = [a for a in argv if ":/work" in a]
    assert mount_flags and any(":/work:rw" in f for f in mount_flags)
    assert not any(":/work:ro" in f for f in mount_flags)


def test_run_tests_fail_closed_on_spawn_failed_breach(monkeypatch, tmp_path):
    """Verify sandbox_run_tests denies when container breach=SPAWN_FAILED (fail-closed)."""
    monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "true")
    monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_BACKEND", "container")

    @dataclass(frozen=True)
    class FakePytestResult:
        breach: ContainmentBreach
        ok: bool
        diagnostic: str
        returncode: int

    async def fake_run_pytest_in_container(*args, **kwargs):
        return FakePytestResult(
            breach=ContainmentBreach.SPAWN_FAILED,
            ok=False,
            diagnostic="Docker spawn failed",
            returncode=None,
        )

    monkeypatch.setattr(
        "backend.core.ouroboros.governance.container_sandbox.run_pytest_in_container",
        fake_run_pytest_in_container,
    )

    r = asyncio.run(
        sx.sandbox_run_tests(["tests/"], worktree=str(tmp_path))
    )
    assert r.denied and not r.ok


def test_seatbelt_backend_resolution_and_linux_marker_routing(monkeypatch, tmp_path):
    monkeypatch.delenv("JARVIS_RUNTIME_SANDBOX_BACKEND", raising=False)
    monkeypatch.setattr("backend.core.ouroboros.governance.sandbox_exec.detect_platform", lambda: "darwin")
    monkeypatch.setattr("backend.core.ouroboros.governance.sandbox_exec.seatbelt_available", lambda: True)
    assert sx.resolve_sandbox_backend(targets=["tests/core/test_voice.py"]) == "seatbelt"
    assert sx.resolve_sandbox_backend(targets=["tests/linux/test_cgroup.py"]) == "container"
    assert sx.resolve_sandbox_backend(targets=["tests/core/test_x.py"], backend="unknown") == "none"

    monkeypatch.setattr("backend.core.ouroboros.governance.sandbox_exec.detect_platform", lambda: "linux")
    assert sx.resolve_sandbox_backend(targets=["tests/core/test_voice.py"]) == "container"
    assert sx.resolve_sandbox_backend(targets=["tests/core/test_voice.py"], backend="seatbelt") == "none"


def test_seatbelt_profile_rejects_control_char_injection_fail_closed(monkeypatch, tmp_path):
    with pytest.raises(ValueError):
        sx.build_seatbelt_profile(worktree=f"{tmp_path}\n(allow default)", tmp_dir=tmp_path)

    monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "true")
    monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_BACKEND", "seatbelt")
    res = asyncio.run(
        sx.sandbox_run_bash("echo hi", worktree=f"{tmp_path}\n(allow network*)")
    )
    assert res.denied and not res.ok


def test_scrubbed_env_strips_secrets_and_agent_cli_paths(tmp_path):
    dirty = {
        "PATH": "/Users/example/.claude/bin:/opt/anthropic/cli:/Users/example/.antigravity/bin:/usr/bin:/bin",
        "ANTHROPIC_API_KEY": "sk-ant-secret",
        "OPENAI_API_KEY": "sk-openai-secret",
        "DOUBLEWORD_API_KEY": "dw-secret",
        "GITHUB_TOKEN": "ghp_secret",
        "SSH_AUTH_SOCK": "/tmp/ssh-agent.sock",
        "MY_CUSTOM_PASSWORD": "pw-secret",
        "LANG": "en_US.UTF-8",
    }
    clean = sx.build_scrubbed_env(tmp_dir=tmp_path, base_env=dirty)
    for forbidden in (
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "DOUBLEWORD_API_KEY",
        "GITHUB_TOKEN",
        "SSH_AUTH_SOCK",
        "MY_CUSTOM_PASSWORD",
    ):
        assert forbidden not in clean
    assert clean.get("LANG") == "en_US.UTF-8"
    assert ".claude" not in clean["PATH"]
    assert "anthropic" not in clean["PATH"].lower()
    assert ".antigravity" not in clean["PATH"]
    assert clean["TMPDIR"] == str(tmp_path)
    assert clean["HOME"] == str(tmp_path)
    assert clean["PYTHONDONTWRITEBYTECODE"] == "1"

    # Empty or fully-scrubbed PATH falls back to safe system default
    only_agent = sx.build_scrubbed_env(tmp_dir=tmp_path, base_env={"PATH": "/Users/example/.claude/bin"})
    assert only_agent["PATH"] == "/usr/bin:/bin"
    empty_path = sx.build_scrubbed_env(tmp_dir=tmp_path, base_env={"PATH": ""})
    assert "/usr/bin" in empty_path["PATH"]


def test_sandbox_exec_boundary_and_none_backend_denial_branches(monkeypatch, tmp_path):
    from backend.core.ouroboros.governance import seatbelt_sandbox as sbs

    # 1. _targets_require_linux empty boundaries
    assert sx._targets_require_linux([], ["linux_only"]) is False
    assert sx._targets_require_linux(["tests/core/test_x.py"], []) is False
    assert sx._targets_require_linux(["tests/linux_only/test_x.py"], ["linux_only"]) is True

    # 2. Unsupported backend='unknown' denies both bash and run_tests fail-closed
    monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "true")
    r_bash = asyncio.run(sx.sandbox_run_bash("ls", worktree=str(tmp_path), backend="unknown"))
    assert r_bash.denied is True and r_bash.ok is False and r_bash.returncode is None
    r_tests = asyncio.run(sx.sandbox_run_tests(["tests/"], worktree=str(tmp_path), backend="unknown"))
    assert r_tests.denied is True and r_tests.ok is False and r_tests.returncode is None

    # 3. seatbelt_available checks platform AND executable bit
    non_exec = tmp_path / "fake_sbx"
    non_exec.write_text("#!/bin/sh\n")
    non_exec.chmod(0o644)
    monkeypatch.setenv("JARVIS_SEATBELT_BIN", str(non_exec))
    monkeypatch.setattr(sbs, "detect_platform", lambda: "darwin")
    assert sbs.seatbelt_available() is False
    non_exec.chmod(0o755)
    assert sbs.seatbelt_available() is True
    monkeypatch.setattr(sbs, "detect_platform", lambda: "linux")
    assert sbs.seatbelt_available() is False

    # 4. _sbpl_quote rejects empty string as well as control chars
    with pytest.raises(ValueError):
        sbs._sbpl_quote("")
    with pytest.raises(ValueError):
        sbs._sbpl_quote("bad\x00null")

    # 5. _to_sandbox_result stderr/diagnostic precedence
    ok_res = SimpleNamespace(breach=ContainmentBreach.NONE, ok=True, stdout="1 passed", stderr="", diagnostic="diag", returncode=0)
    assert sx._to_sandbox_result(ok_res, vector="run_tests", backend_name="seatbelt").stderr == ""
    fail_res = SimpleNamespace(breach=ContainmentBreach.NONZERO_EXIT, ok=False, stdout="", stderr="", diagnostic="diag-msg", returncode=1)
    converted = sx._to_sandbox_result(fail_res, vector="run_tests", backend_name="seatbelt")
    assert converted.ok is False and converted.stderr == "diag-msg"


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS XNU Seatbelt tests")
class TestMacOSSeatbeltLiveContainment:
    def test_outside_worktree_write_and_bash_worktree_write_denied(self, monkeypatch, tmp_path):
        monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "true")
        monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_BACKEND", "seatbelt")

        wt = tmp_path / "wt"
        wt.mkdir()
        outside = tmp_path / "outside_escape.txt"
        inside_bash = wt / "bash_write.txt"

        # 1. Attempting to write outside worktree is blocked by XNU VFS.
        r_out = asyncio.run(
            sx.sandbox_run_bash(f"touch {outside}", worktree=str(wt))
        )
        assert not r_out.denied and not r_out.ok
        assert not outside.exists()

        # 2. sandbox_run_bash mounts even the worktree itself read-only.
        r_in = asyncio.run(
            sx.sandbox_run_bash(f"touch {inside_bash}", worktree=str(wt))
        )
        assert not r_in.denied and not r_in.ok
        assert not inside_bash.exists()

    def test_git_and_jarvis_metadata_protected_even_when_worktree_writable(self, monkeypatch, tmp_path):
        monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "true")
        monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_BACKEND", "seatbelt")

        wt = tmp_path / "wt"
        (wt / ".git").mkdir(parents=True)
        (wt / ".jarvis").mkdir(parents=True)
        test_file = wt / "test_tamper.py"
        test_file.write_text(
            "from pathlib import Path\n"
            "import pytest\n\n"
            "def test_writable_worktree_allows_regular_file_but_denies_git_and_jarvis():\n"
            "    Path('allowed.txt').write_text('ok')\n"
            "    with pytest.raises(PermissionError):\n"
            "        Path('.git/config').write_text('pwned')\n"
            "    with pytest.raises(PermissionError):\n"
            "        Path('.jarvis/ready_landings.jsonl').write_text('pwned')\n"
        )
        r = asyncio.run(
            sx.sandbox_run_tests([str(test_file)], worktree=str(wt), read_only=False)
        )
        assert r.ok and not r.denied, f"stdout={r.stdout}\nstderr={r.stderr}"
        assert (wt / "allowed.txt").read_text() == "ok"
        assert not (wt / ".git" / "config").exists()
        assert not (wt / ".jarvis" / "ready_landings.jsonl").exists()

    def test_network_dotenv_appleevents_and_secret_env_blocked(self, monkeypatch, tmp_path):
        monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "true")
        monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_BACKEND", "seatbelt")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-live-super-secret")

        wt = tmp_path / "wt"
        wt.mkdir()
        (wt / ".env").write_text("ANTHROPIC_API_KEY=sk-dotenv-secret\n")
        test_file = wt / "test_adversarial_escape.py"
        test_file.write_text(
            "import os, socket, subprocess\n"
            "import pytest\n\n"
            "def test_network_dial_denied():\n"
            "    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
            "    try:\n"
            "        with pytest.raises(PermissionError):\n"
            "            s.connect(('1.1.1.1', 80))\n"
            "    finally:\n"
            "        s.close()\n\n"
            "def test_dotenv_read_denied():\n"
            "    with pytest.raises(PermissionError):\n"
            "        open('.env').read()\n\n"
            "def test_secret_env_scrubbed():\n"
            "    assert 'ANTHROPIC_API_KEY' not in os.environ\n\n"
            "def test_appleevents_blocked():\n"
            "    try:\n"
            "        proc = subprocess.run(\n"
            "            ['/usr/bin/osascript', '-e', 'tell application \"System Events\" to count processes'],\n"
            "            capture_output=True, text=True,\n"
            "        )\n"
            "        assert proc.returncode != 0\n"
            "    except PermissionError:\n"
            "        pass  # execve('/usr/bin/osascript') blocked directly at XNU kernel layer\n"
        )
        r = asyncio.run(sx.sandbox_run_tests([str(test_file)], worktree=str(wt)))
        assert r.ok and not r.denied, f"stdout={r.stdout}\nstderr={r.stderr}"
        assert "4 passed" in r.stdout

    def test_native_macos_quartz_and_full_failure_stdout_captured(self, monkeypatch, tmp_path):
        monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_ENABLED", "true")
        monkeypatch.setenv("JARVIS_RUNTIME_SANDBOX_BACKEND", "auto")

        wt = tmp_path / "wt"
        wt.mkdir()
        pass_test = wt / "test_macos_native.py"
        pass_test.write_text(
            "import asyncio\n"
            "import Quartz\n\n"
            "def test_quartz_and_asyncio_run_natively():\n"
            "    assert hasattr(Quartz, 'CGMainDisplayID')\n"
            "    assert asyncio.run(asyncio.sleep(0, result='ok')) == 'ok'\n"
        )
        r_pass = asyncio.run(sx.sandbox_run_tests([str(pass_test)], worktree=str(wt)))
        assert r_pass.ok and not r_pass.denied, f"stdout={r_pass.stdout}\nstderr={r_pass.stderr}"
        assert "1 passed" in r_pass.stdout

        fail_test = wt / "test_failure_visibility.py"
        fail_test.write_text(
            "def test_expected_diff_visible_for_l2_repair():\n"
            "    expected_token = 'L2_REPAIR_SIGNAL_991'\n"
            "    assert 'actual' == expected_token\n"
        )
        r_fail = asyncio.run(sx.sandbox_run_tests([str(fail_test)], worktree=str(wt)))
        assert not r_fail.ok and not r_fail.denied
        assert r_fail.returncode != 0
        assert "L2_REPAIR_SIGNAL_991" in r_fail.stdout
