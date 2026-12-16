"""Shell scripts ask backend/core/state_dirs.py for JARVIS's folders.

``state_dirs.py --shell`` prints them as quoted ``export`` lines;
``scripts/lib/state_dirs.sh`` evaluates only those lines and checks that each
folder a script needs came back absolute. Without Python 3 the only folders it
knows are the ones a user named, and it guesses nothing.

Every test runs the helper in a child bash over folders under ``tmp_path`` (the
session's conftest already points every JARVIS folder variable there); none
touches this machine's own folders.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, Optional

import pytest

from backend.core import state_dirs as sd

ROOT = Path(__file__).resolve().parents[2]
HELPER = ROOT / "scripts" / "lib" / "state_dirs.sh"
RESOLVER = ROOT / "backend" / "core" / "state_dirs.py"
BASH = shutil.which("bash") or "bash"

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


def odd(tmp_path: Path) -> Path:
    """A folder name with a space, a quote and a dollar sign in it."""
    return tmp_path / "it's $HOME and more"


def env_with(**over: Optional[str]) -> Dict[str, str]:
    env = dict(os.environ)
    env["JARVIS_PYTHON"] = sys.executable
    for k, v in over.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = v
    return env


def run_helper(body: str, env: Dict[str, str], cwd: Optional[Path] = None,
               source: Path = HELPER) -> subprocess.CompletedProcess:
    script = f"set -euo pipefail\n. {shlex.quote(str(source))}\n{body}\n"
    return subprocess.run([BASH, "-c", script], env=env, cwd=str(cwd or ROOT),
                          capture_output=True, text=True, timeout=60)


# -- the resolver's export mode -------------------------------------------------


def test_shell_exports_name_every_role_and_the_layout(tmp_path) -> None:
    folders = {f"{r}_dir": odd(tmp_path) / r for r in sd.ROLES}
    dirs = sd.StateDirs(layout=sd.EXPLICIT, root=None, why="named in the test", **folders)
    lines = sd.shell_exports(dirs).splitlines()
    assert [ln.split("=", 1)[0] for ln in lines] == \
        [f"export {sd.ROLE_ENV[r]}" for r in sd.ROLES] + [f"export {sd.LAYOUT_EXPORT}"]
    # What bash reads back is exactly the path, odd characters and all.
    out = subprocess.run([BASH, "-c", sd.shell_exports(dirs) + 'printf "%s" "$JARVIS_DATA_DIR"'],
                         capture_output=True, text=True, check=True).stdout
    assert out == str(odd(tmp_path) / "data")


def test_the_command_line_answers_as_the_module_does(tmp_path) -> None:
    env = env_with(JARVIS_DATA_DIR=str(odd(tmp_path)))
    def cli(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-I", str(RESOLVER), *args], env=env,
                              capture_output=True, text=True, timeout=60)
    assert cli("--role", "data").stdout.strip() == str(odd(tmp_path))
    answer = json.loads(cli("--json").stdout)
    assert answer["data"] == str(odd(tmp_path)) and set(answer) == set(sd.ROLES) | {"layout"}
    assert cli().returncode == 2 and cli("--role", "nope").returncode == 2


def test_ensure_creates_the_folders_private(tmp_path) -> None:
    target = odd(tmp_path) / "new"
    r = subprocess.run([sys.executable, "-I", str(RESOLVER), "--role", "data", "--ensure"],
                       env=env_with(JARVIS_DATA_DIR=str(target)), capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert target.is_dir() and (target.stat().st_mode & 0o777) == 0o700


# -- the shell helper ----------------------------------------------------------


def test_the_helper_exports_what_the_resolver_decides(tmp_path) -> None:
    r = run_helper('jarvis_state_dirs --ensure JARVIS_DATA_DIR; printf "%s|%s" "$JARVIS_DATA_DIR" "$JARVIS_STATE_LAYOUT"',
                   env_with(JARVIS_DATA_DIR=str(odd(tmp_path))))
    assert r.returncode == 0, r.stderr
    path, layout = r.stdout.split("|")
    assert path == str(odd(tmp_path)) and Path(path).is_dir()
    assert layout in (sd.EXPLICIT, sd.ADOPTED, sd.STANDARD)


def test_the_helper_works_from_any_folder_and_through_a_symlink(tmp_path) -> None:
    link = tmp_path / "linked state_dirs.sh"
    link.symlink_to(HELPER)
    r = run_helper('jarvis_state_dirs JARVIS_CACHE_DIR; printf "%s" "$JARVIS_CACHE_DIR"',
                   env_with(JARVIS_CACHE_DIR=str(odd(tmp_path))), cwd=tmp_path, source=link)
    assert r.returncode == 0, r.stderr
    assert r.stdout == str(odd(tmp_path))


def test_only_the_resolvers_own_lines_are_evaluated(tmp_path) -> None:
    """A Python that answers with anything else is refused before any of it runs."""
    marker = tmp_path / "ran"
    fake = tmp_path / "fake-python"
    fake.write_text(f"#!/bin/sh\necho 'export JARVIS_DATA_DIR=/x'\necho 'touch {marker}'\n")
    fake.chmod(0o755)
    r = run_helper("jarvis_state_dirs JARVIS_DATA_DIR; echo reached", env_with(JARVIS_PYTHON=str(fake)))
    assert r.returncode != 0 and "unexpected line" in r.stderr and "reached" not in r.stdout
    assert not marker.exists()


def test_a_named_python_that_cannot_run_is_reported_not_worked_around(tmp_path) -> None:
    r = run_helper("jarvis_state_dirs JARVIS_DATA_DIR; echo reached",
                   env_with(JARVIS_PYTHON=str(tmp_path / "missing"), JARVIS_DATA_DIR=str(tmp_path)))
    assert r.returncode != 0 and "JARVIS_PYTHON" in r.stderr and "reached" not in r.stdout


def no_python_env(**over: Optional[str]) -> Dict[str, str]:
    """No Python anywhere the helper looks: an empty PATH folder, no JARVIS_PYTHON."""
    env = env_with(JARVIS_PYTHON=None, **over)
    env["PATH"] = os.pathsep.join(p for p in ("/bin", "/usr/sbin", "/sbin") if Path(p).is_dir())
    if any((Path(p) / "python3").exists() for p in env["PATH"].split(os.pathsep)):
        pytest.skip("python3 lives in /bin on this host")
    return env


def test_without_python_a_named_folder_is_used_and_nothing_is_guessed(tmp_path) -> None:
    named = odd(tmp_path) / "bootstrap"
    ok = run_helper('jarvis_state_dirs --ensure JARVIS_DATA_DIR; printf "%s|%s" "$JARVIS_DATA_DIR" "$JARVIS_STATE_LAYOUT"',
                    no_python_env(JARVIS_DATA_DIR=str(named)))
    assert ok.returncode == 0, ok.stderr
    assert ok.stdout == f"{named}|{sd.EXPLICIT}" and named.is_dir()
    assert (named.stat().st_mode & 0o777) == 0o700

    unset = run_helper("jarvis_state_dirs JARVIS_DATA_DIR; echo reached", no_python_env(JARVIS_DATA_DIR=None))
    assert unset.returncode != 0 and "JARVIS_DATA_DIR" in unset.stderr and "reached" not in unset.stdout

    relative = run_helper("jarvis_state_dirs JARVIS_DATA_DIR; echo reached", no_python_env(JARVIS_DATA_DIR="rel"))
    assert relative.returncode != 0 and "reached" not in relative.stdout


@pytest.mark.parametrize("name", ["DATA_DIR", "JARVIS_", "JARVIS_X;touch here", "JARVIS_a"])
def test_only_jarvis_variable_names_are_accepted(tmp_path, name: str) -> None:
    r = run_helper(f"jarvis_state_dirs {shlex.quote(name)}; echo reached", env_with(), cwd=tmp_path)
    assert r.returncode == 2 and "reached" not in r.stdout
    assert not (tmp_path / "here").exists()


# -- the scripts use it --------------------------------------------------------


def test_every_script_that_asks_sources_a_helper_that_exists() -> None:
    """Each tracked shell script calling jarvis_state_dirs sources the helper,
    and names no home-anchored folder of its own."""
    listed = subprocess.run(["git", "-C", str(ROOT), "grep", "-l", "jarvis_state_dirs", "--", "*.sh"],
                            capture_output=True, text=True, check=True).stdout.split()
    users = [ROOT / f for f in listed if f != "scripts/lib/state_dirs.sh"]
    assert users, "no script uses the helper"
    for script in users:
        text = script.read_text()
        assert "lib/state_dirs.sh" in text, script
        assert "$HOME/.jarvis" not in text and "~/.jarvis" not in text, script


# -- the environment-file form (a CI step's $GITHUB_ENV) -----------------------


def test_env_lines_are_plain_assignments_a_runner_reads_verbatim(tmp_path) -> None:
    folders = {f"{r}_dir": odd(tmp_path) / r for r in sd.ROLES}
    dirs = sd.StateDirs(layout=sd.EXPLICIT, root=None, why="named in the test", **folders)
    pairs = dict(line.split("=", 1) for line in sd.env_lines(dirs).splitlines())
    assert pairs == {**{sd.ROLE_ENV[r]: str(odd(tmp_path) / r) for r in sd.ROLES}, sd.LAYOUT_EXPORT: sd.EXPLICIT}


def test_a_path_with_a_line_break_is_refused_not_split(tmp_path) -> None:
    folders = {f"{r}_dir": tmp_path / r for r in sd.ROLES}
    folders["data_dir"] = tmp_path / "two\nlines"
    dirs = sd.StateDirs(layout=sd.EXPLICIT, root=None, why="named in the test", **folders)
    with pytest.raises(ValueError, match="JARVIS_DATA_DIR"):
        sd.env_lines(dirs)
    r = subprocess.run([sys.executable, "-I", str(RESOLVER), "--env"],
                       env=env_with(JARVIS_DATA_DIR=str(tmp_path / "two\nlines")),
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and r.stdout == "" and "line break" in r.stderr


def test_the_cost_workflow_resolves_its_folders_before_using_them() -> None:
    """Each job of setup-cost-monitoring.yml that names a JARVIS folder first
    writes the resolver's answer to its environment."""
    yaml = pytest.importorskip("yaml")
    wf = yaml.safe_load((ROOT / ".github/workflows/setup-cost-monitoring.yml").read_text())
    for name, job in wf["jobs"].items():
        runs = [str(step.get("run", "")) for step in job.get("steps", [])]
        uses = [i for i, run in enumerate(runs) if "$JARVIS_DATA_DIR" in run]
        if not uses:
            continue
        resolves = [i for i, run in enumerate(runs) if "state_dirs.py --env" in run and "$GITHUB_ENV" in run]
        assert resolves and resolves[0] < uses[0], name


# -- the checkout and the venv, for launchers run by wsl.exe, systemd or cron ---------------------


def test_the_venv_is_one_rule_in_python(tmp_path, monkeypatch) -> None:
    from backend.core.ouroboros.cli import trinity_env
    monkeypatch.delenv("JARVIS_VENV_DIR", raising=False)
    assert sd.venv_dir() == sd.get().data_dir / "venv" == trinity_env.venv_dir()
    monkeypatch.setenv("JARVIS_VENV_DIR", "~/.venvs/ov")
    assert sd.venv_dir() == Path.home() / ".venvs" / "ov" == trinity_env.venv_dir()
    r = subprocess.run([sys.executable, "-I", str(RESOLVER), "--venv"], capture_output=True, text=True,
                       env=env_with(JARVIS_VENV_DIR=str(tmp_path / "v")), timeout=60)
    assert r.returncode == 0 and r.stdout.strip() == str(tmp_path / "v")


def fake_venv(root: Path) -> Path:
    (root / "bin").mkdir(parents=True)
    py = root / "bin" / "python3"
    py.symlink_to(sys.executable)
    return py


def test_a_launcher_finds_its_checkout_and_venv_without_home_or_cwd(tmp_path) -> None:
    """Started the way wsl.exe, systemd or cron start it: another working
    folder, a HOME that is not the user's, only the venv declared."""
    py = fake_venv(tmp_path / "venv here")
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "not-home"), "JARVIS_PYTHON": sys.executable,
           "JARVIS_VENV_DIR": str(tmp_path / "venv here")}
    r = run_helper('printf "%s|%s" "$(jarvis_checkout)" "$(jarvis_venv_python)"', env, cwd=tmp_path)
    assert r.returncode == 0, r.stderr
    assert r.stdout == f"{ROOT.resolve()}|{py}"


def test_ov_python_wins_and_a_broken_one_is_refused(tmp_path) -> None:
    py = fake_venv(tmp_path / "ov")
    assert run_helper("jarvis_venv_python", env_with(OV_PYTHON=str(py))).stdout.strip() == str(py)
    r = run_helper("jarvis_venv_python; echo reached", env_with(OV_PYTHON=str(tmp_path / "missing")))
    assert r.returncode != 0 and "OV_PYTHON" in r.stderr and "reached" not in r.stdout


def test_a_venv_without_an_interpreter_is_reported(tmp_path) -> None:
    (tmp_path / "empty").mkdir()
    r = run_helper("jarvis_venv_python; echo reached", env_with(JARVIS_VENV_DIR=str(tmp_path / "empty")))
    assert r.returncode != 0 and "no interpreter" in r.stderr and "reached" not in r.stdout


def test_the_main_checkout_is_found_from_a_linked_worktree(tmp_path) -> None:
    """A devtest worktree's scripts name the repository's MAIN tree, and know
    they are not it (devtest_baseline refuses to run in the main checkout)."""
    repo = tmp_path / "main repo"
    repo.mkdir()
    git = lambda *a, cwd=repo: subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True)
    git("init", "-q")
    (repo / "scripts" / "lib").mkdir(parents=True)
    (repo / "scripts" / "lib" / "state_dirs.sh").write_text(HELPER.read_text())
    git("add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x")
    linked = tmp_path / "main repo-devtest"
    git("worktree", "add", "-q", "--detach", str(linked))
    probe = 'printf "%s|%s|" "$(jarvis_checkout)" "$(jarvis_main_checkout)"; jarvis_in_linked_worktree && echo linked || echo main'
    for tree, kind in ((repo, "main"), (linked, "linked")):
        r = run_helper(probe, env_with(), cwd=tmp_path, source=tree / "scripts" / "lib" / "state_dirs.sh")
        assert r.returncode == 0, r.stderr
        assert r.stdout.strip() == f"{tree.resolve()}|{repo.resolve()}|{kind}"


def test_no_launcher_names_a_home_folder() -> None:
    """The soak, training and Windows launchers carry no account's home: no
    /home/<user>/ and no /mnt/c/Users/<user>/."""
    import re
    listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "scripts/soaks", "scripts/soak", "scripts/train",
                             "scripts/windows"], capture_output=True, text=True, check=True).stdout.split()
    leaks = [f for f in listed if re.search(r"/(?:home|Users)/[A-Za-z0-9._-]+/", (ROOT / f).read_text(errors="ignore"))]
    assert leaks == []


# -- the workspace: one answer for the shell and for Python ----------------------

def test_the_shell_names_the_workspace_python_names(tmp_path: Path) -> None:
    """jarvis_workspace_dir asks backend/core/state_dirs.py: a checkout whose state
    is kept elsewhere is kept there for a script too (the cron installer's logs)."""
    from backend.core.state_dirs import workspace_dir

    checkout, kept = odd(tmp_path) / "checkout", odd(tmp_path) / "kept"
    checkout.mkdir(parents=True)
    redirect = f"{checkout}{os.pathsep}{kept}"
    env = env_with(JARVIS_OV_WORKSPACE_REDIRECT=redirect, JARVIS_OV_STATE_DIR=None)
    done = run_helper(f"jarvis_workspace_dir {shlex.quote(str(checkout))}", env)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(kept / ".jarvis")
    assert done.stdout.strip() == str(workspace_dir(checkout, env))


def test_with_no_checkout_named_the_helper_names_its_own(tmp_path: Path) -> None:
    env = env_with(JARVIS_OV_WORKSPACE_REDIRECT=None, JARVIS_OV_STATE_DIR=None)
    done = run_helper("jarvis_workspace_dir", env, cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == str(ROOT.resolve() / ".jarvis")


def test_with_no_python_to_ask_the_helper_fails_and_says_why(tmp_path: Path) -> None:
    env = env_with(JARVIS_PYTHON=None, PATH=str(tmp_path))
    done = run_helper("jarvis_workspace_dir || echo refused", env)
    assert done.stdout.strip() == "refused"
    assert "no Python 3" in done.stderr
