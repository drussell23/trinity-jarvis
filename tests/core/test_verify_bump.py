"""scripts/deps/verify_bump.py -- a bump is judged without touching the venv.

2026-11-27: a ``pip install --target`` overlay was taken as hermetic. It was
not: the newer pytest it carried wrote 307 assertion-rewrite caches into the
venv's own ``__pycache__`` folders. Here every child runs with no bytecode, and
a changed venv file fails the verdict. Nothing here runs pip or pytest:
``subprocess.run`` is replaced.
"""
from __future__ import annotations

import importlib.util
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Sequence

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "deps" / "verify_bump.py"


def load() -> Any:
    """The script as a module (loaded here, not at collection: a broken script
    fails these tests rather than the collection)."""
    spec = importlib.util.spec_from_file_location("verify_bump", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def vb_module(monkeypatch: pytest.MonkeyPatch) -> Any:
    module = load()
    monkeypatch.setitem(globals(), "vb", module)
    return module


def junit(path: Path, failing: Sequence[str], passing: Sequence[str] = ()) -> None:
    cases = "".join(f'<testcase classname="{c.split("::")[0]}" name="{c.split("::")[1]}"><failure/></testcase>'
                    for c in failing)
    cases += "".join(f'<testcase classname="{c.split("::")[0]}" name="{c.split("::")[1]}"/>' for c in passing)
    path.write_text(f'<testsuites><testsuite>{cases}</testsuite></testsuites>')


# ------------------------------------------------------------------ the pieces
def test_every_child_writes_no_bytecode_and_the_overlay_comes_first() -> None:
    base = {"PATH": "/bin", "PYTHONPATH": "/repo"}
    without = vb.child_env(base, None)
    assert without["PYTHONDONTWRITEBYTECODE"] == "1" and "PYTHONPATH" not in without and without["PATH"] == "/bin"
    with_ = vb.child_env(base, Path("/o"))
    assert with_["PYTHONDONTWRITEBYTECODE"] == "1" and with_["PYTHONPATH"] == os.pathsep.join(["/o", "/repo"])
    assert vb.child_env({}, Path("/o"))["PYTHONPATH"] == "/o"
    assert base == {"PATH": "/bin", "PYTHONPATH": "/repo"}                      # the caller's own is untouched


def test_the_install_never_resolves_beyond_what_was_named_and_obeys_the_constraints() -> None:
    cmd = vb.install_command("/v/bin/python", Path("/o"), ["pydantic==2.14.1", "pydantic-core==2.50.1"])
    assert cmd[:4] == ["/v/bin/python", "-B", "-m", "pip"] and "--no-deps" in cmd and "--no-compile" in cmd
    assert cmd[cmd.index("--target") + 1] == "/o" and cmd[cmd.index("-c") + 1] == str(vb.CONSTRAINTS)
    assert cmd[-2:] == ["pydantic==2.14.1", "pydantic-core==2.50.1"]


def test_the_tests_run_without_caches_and_report_to_junit() -> None:
    cmd = vb.pytest_command("/v/bin/python", Path("/r/with.xml"), ["tests/a.py"])
    assert cmd[:4] == ["/v/bin/python", "-B", "-m", "pytest"] and ["-p", "no:cacheprovider"] == cmd[5:7]
    assert "--timeout-method=signal" in cmd and "--junitxml=/r/with.xml" in cmd and cmd[-1] == "tests/a.py"


def test_the_stack_check_asks_the_one_checker() -> None:
    cmd = vb.stack_check_command("/v/bin/python")
    assert cmd[:3] == ["/v/bin/python", "-B", "-c"] and "dependency_stacks" in cmd[3]
    assert "d.breaks(d.load_constraints(), d.dependabot_stacks())" in cmd[3]


def test_failures_and_errors_are_read_from_junit(tmp_path: Path) -> None:
    (tmp_path / "r.xml").write_text(
        '<testsuites><testsuite><testcase classname="t" name="a"><failure/></testcase>'
        '<testcase classname="t" name="b"><error/></testcase><testcase classname="t" name="c"/>'
        '<testcase classname="t" name="d"><skipped/></testcase></testsuite></testsuites>')
    assert vb.failures(tmp_path / "r.xml") == {"t::a", "t::b"}
    assert vb.failures(tmp_path / "missing.xml") == set()


def test_a_venv_file_changed_after_the_start_is_found(tmp_path: Path) -> None:
    old, new = tmp_path / "lib" / "old.py", tmp_path / "lib" / "__pycache__" / "x-pytest-9.2.0.pyc"
    new.parent.mkdir(parents=True)
    old.write_text("")
    os.utime(old, (1000.0, 1000.0))
    since = time.time()
    new.write_text("")
    os.utime(new, (since, since))                                   # exactly at the start counts
    assert vb.venv_changes(tmp_path, since) == [new]


# ------------------------------------------------------------------ the verdict
@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    state: Dict[str, Any] = {"calls": [], "install_rc": 0, "stacks_rc": 0, "without": [], "with": [],
                             "touch": False, "venv": venv, "scratch": tmp_path / "not-yet" / "s"}

    def run(cmd, cwd=None, env=None, check=None):
        assert check is False, "a side that fails must still be judged, not raise"
        state["calls"].append((cmd, env))
        if "pip" in cmd:
            return SimpleNamespace(returncode=state["install_rc"])
        if "pytest" in cmd:
            xml = Path(next(a for a in cmd if a.startswith("--junitxml=")).split("=", 1)[1])
            junit(xml, state["with" if xml.name == "with.xml" else "without"])
            if state["touch"] and xml.name == "with.xml":
                (venv / "lib").mkdir(exist_ok=True)
                (venv / "lib" / "leaked.pyc").write_text("")
            return SimpleNamespace(returncode=1 if state["with" if xml.name == "with.xml" else "without"] else 0)
        return SimpleNamespace(returncode=state["stacks_rc"])
    monkeypatch.setattr(vb.subprocess, "run", run)
    return state


def verdict(world: Dict[str, Any]) -> int:
    return vb.main(["--scratch", str(world["scratch"]), "--python", str(world["venv"] / "bin" / "python"),
                    "--package", "pydantic==2.14.1", "tests/a.py"])


def test_a_clean_bump_passes_and_every_child_was_hermetic(world: Dict[str, Any], capsys) -> None:
    assert verdict(world) == 0
    kinds = [("pip" if "pip" in c else "pytest" if "pytest" in c else "stacks") for c, _ in world["calls"]]
    assert kinds == ["pip", "pytest", "pytest", "stacks"]
    assert all(env["PYTHONDONTWRITEBYTECODE"] == "1" for _, env in world["calls"])
    overlay = str(world["scratch"] / "overlay")
    assert [env.get("PYTHONPATH", "").split(os.pathsep)[0] == overlay for _, env in world["calls"]] == [
        False, False, True, True]
    out = capsys.readouterr().out
    assert "failing only with the bump: 0" in out and "stacks: hold" in out and "venv files changed: 0" in out


def test_a_failure_only_with_the_bump_fails_it(world: Dict[str, Any], capsys) -> None:
    world["without"], world["with"] = ["t::old"], ["t::old", "t::new"]
    assert verdict(world) == 1
    out = capsys.readouterr().out
    assert "failing only with the bump: 1" in out and "  t::new" in out and "t::old" not in out


def test_a_failure_on_both_sides_is_not_the_bumps(world: Dict[str, Any]) -> None:
    world["without"] = world["with"] = ["t::flaky"]
    assert verdict(world) == 0


def test_a_broken_stack_fails_it(world: Dict[str, Any], capsys) -> None:
    world["stacks_rc"] = 1
    assert verdict(world) == 1 and "stacks: BROKEN" in capsys.readouterr().out


def test_a_changed_venv_fails_it(world: Dict[str, Any], capsys) -> None:
    world["touch"] = True
    assert verdict(world) == 1
    out = capsys.readouterr().out
    assert "venv files changed: 1" in out and "leaked.pyc" in out


def test_a_failed_install_judges_nothing(world: Dict[str, Any], capsys) -> None:
    world["install_rc"] = 1
    assert verdict(world) == 1
    assert [c for c, _ in world["calls"] if "pytest" in c] == []
    assert "install failed" in capsys.readouterr().out


def test_the_scratch_folder_and_at_least_one_package_are_required(world: Dict[str, Any]) -> None:
    for argv in (["--package", "x==1", "tests/a.py"], ["--scratch", str(world["scratch"]), "tests/a.py"]):
        with pytest.raises(SystemExit) as raised:
            vb.main(argv)
        assert raised.value.code == 2


def test_run_as_a_script_its_verdict_is_the_exit_code(tmp_path: Path) -> None:
    import subprocess
    import sys
    refusing = tmp_path / "python"
    refusing.write_text("#!/bin/sh\nexit 1\n")                       # an interpreter whose pip refuses
    refusing.chmod(0o755)
    done = subprocess.run([sys.executable, "-B", str(SCRIPT), "--scratch", str(tmp_path / "s"), "--python",
                           str(refusing), "--package", "x==1", "tests/a.py"],
                          capture_output=True, text=True, timeout=120, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
    assert done.returncode == 1 and "install failed" in done.stdout


def test_importing_the_script_runs_nothing() -> None:
    assert callable(load().main)                                       # no argv parsed, no exit on import


def test_a_second_run_into_the_same_scratch_folder_works(world: Dict[str, Any]) -> None:
    assert verdict(world) == 0 and verdict(world) == 0
