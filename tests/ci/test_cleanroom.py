"""The environment every test file starts in is the one the policy declares, and nothing else.

On 2026-12-12 a shell profile exporting JARVIS_REPO_PATH reached every test process the
comparison engine started on the Mac (it passed its whole environment on), and 13 battle_test
files wrote into an old checkout and passed; GitHub's machines, without that variable, failed
them. scripts/ci/cleanroom.py builds the environment from ``ci.runtime_env`` alone.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

from scripts.ci import cleanroom

REPO = Path(__file__).resolve().parents[2]


def _policy(**runtime_env: Any) -> Dict[str, Any]:
    section = {"pass_through": ["PATH", "DEVELOPER_DIR"], "set": {"TZ": "UTC", "PYTHONHASHSEED": "0"},
               "per_file_dirs": ["HOME", "TMPDIR"], **runtime_env}
    return {"ci": {"runtime_env": section}, "comparison": {"thread_caps": {"OMP_NUM_THREADS": 1}}}


def test_only_declared_names_reach_the_test(tmp_path: Path) -> None:
    caller = {"PATH": "/bin", "DEVELOPER_DIR": "/X.app", "JARVIS_REPO_PATH": "/old/checkout",
              "HOME": "/Users/someone", "ANTHROPIC_API_KEY": "not-for-tests"}
    env = cleanroom.build(_policy(), caller, tmp_path)
    assert set(env) == {"PATH", "DEVELOPER_DIR", "TZ", "PYTHONHASHSEED", "OMP_NUM_THREADS", "HOME", "TMPDIR"}
    assert env["PATH"] == "/bin" and env["DEVELOPER_DIR"] == "/X.app"
    assert (env["TZ"], env["PYTHONHASHSEED"], env["OMP_NUM_THREADS"]) == ("UTC", "0", "1")


def test_a_pass_through_name_the_caller_lacks_is_left_out(tmp_path: Path) -> None:
    assert "DEVELOPER_DIR" not in cleanroom.build(_policy(), {"PATH": "/bin"}, tmp_path)


def test_the_caller_may_set_its_own_thread_cap(tmp_path: Path) -> None:
    env = cleanroom.build(_policy(), {"PATH": "/bin", "OMP_NUM_THREADS": "4"}, tmp_path)
    assert env["OMP_NUM_THREADS"] == "4"


def test_each_file_gets_its_own_empty_home_and_tmpdir_inside_the_scratch(tmp_path: Path) -> None:
    first = cleanroom.build(_policy(), {"PATH": "/bin"}, tmp_path / "scratch")
    second = cleanroom.build(_policy(), {"PATH": "/bin"}, tmp_path / "scratch")
    for env in (first, second):
        for name in ("HOME", "TMPDIR"):
            folder = Path(env[name])
            assert folder.parent == tmp_path / "scratch" and folder.is_dir() and not any(folder.iterdir())
    assert first["HOME"] != second["HOME"] and first["HOME"] != first["TMPDIR"]


@pytest.mark.parametrize("missing", ["pass_through", "set", "per_file_dirs"])
def test_a_policy_that_does_not_declare_the_environment_is_refused(tmp_path: Path, missing: str) -> None:
    policy = _policy()
    del policy["ci"]["runtime_env"][missing]
    with pytest.raises(cleanroom.Undeclared, match=missing):
        cleanroom.build(policy, {"PATH": "/bin"}, tmp_path)
    with pytest.raises(cleanroom.Undeclared):
        cleanroom.build({}, {"PATH": "/bin"}, tmp_path)


def test_the_repository_policy_declares_it(tmp_path: Path) -> None:
    env = cleanroom.build(cleanroom.load_policy(cleanroom.POLICY), {"PATH": "/bin", "DEVELOPER_DIR": "/X"}, tmp_path)
    assert {"PATH", "DEVELOPER_DIR", "TZ", "LC_ALL", "PYTHONHASHSEED", "HOME", "TMPDIR"} <= set(env)


def _launch(tmp_path: Path, policy: Path, extra: Dict[str, str]) -> subprocess.CompletedProcess:
    command = [sys.executable, "-m", "scripts.ci.cleanroom", "--scratch", str(tmp_path / "scratch"),
               "--policy", str(policy), "--", sys.executable, "-c", "import json, os; print(json.dumps(dict(os.environ)))"]
    return subprocess.run(command, cwd=str(REPO), capture_output=True, text=True, timeout=60,
                          env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **extra})


def test_the_launched_command_sees_only_the_declared_environment(tmp_path: Path) -> None:
    done = _launch(tmp_path, cleanroom.POLICY, {"JARVIS_REPO_PATH": "/old/checkout", "SOMETHING": "else"})
    assert done.returncode == 0, done.stderr
    seen = json.loads(done.stdout)
    assert "JARVIS_REPO_PATH" not in seen and "SOMETHING" not in seen
    assert seen["TZ"] == "UTC" and Path(seen["HOME"]).parent == tmp_path / "scratch"


def test_the_launcher_refuses_a_policy_without_the_section(tmp_path: Path) -> None:
    bare = tmp_path / "policy.yaml"
    bare.write_text("comparison: {}\n")
    done = _launch(tmp_path, bare, {})
    assert done.returncode == cleanroom.EX_CONFIG and "ci.runtime_env" in done.stderr
    assert done.stdout == ""


def test_the_command_starts_in_the_folder_named(tmp_path: Path) -> None:
    side = tmp_path / "branch-tree"
    side.mkdir()
    command = [sys.executable, "-m", "scripts.ci.cleanroom", "--scratch", str(tmp_path / "scratch"),
               "--cwd", str(side), "--", sys.executable, "-c", "import os; print(os.getcwd())"]
    done = subprocess.run(command, cwd=str(REPO), capture_output=True, text=True, timeout=60,
                          env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
    assert done.returncode == 0, done.stderr
    assert Path(done.stdout.strip()).resolve() == side.resolve()


def test_a_folder_that_is_not_there_is_refused(tmp_path: Path) -> None:
    command = [sys.executable, "-m", "scripts.ci.cleanroom", "--scratch", str(tmp_path / "scratch"),
               "--cwd", str(tmp_path / "nowhere"), "--", "/usr/bin/true"]
    done = subprocess.run(command, cwd=str(REPO), capture_output=True, text=True, timeout=60,
                          env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")})
    assert done.returncode == cleanroom.EX_CONFIG and "nowhere" in done.stderr


def test_a_file_that_tests_threads_starts_uncapped(tmp_path: Path) -> None:
    env = cleanroom.build(_policy(), {"PATH": "/bin", "OMP_NUM_THREADS": "4"}, tmp_path, capped=False)
    assert "OMP_NUM_THREADS" not in env
