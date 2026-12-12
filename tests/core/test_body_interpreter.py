"""Every entry point runs JARVIS code in the Body's interpreter (body_interpreter).

2026-12-02, live: `ov` was installed into a pyenv interpreter and booted an
O+V under it, with its own packages, beside a kernel running in
~/.jarvis/venv. The kernel had moved itself into the venv for years; `ov`
had no such step. One trampoline now serves both.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.core import body_interpreter as bi

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def clean(monkeypatch):
    for name in (bi.SKIP_ENV, bi.REEXEC_ENV, bi.BODY_VENV_ENV):
        monkeypatch.delenv(name, raising=False)
    handed = []
    monkeypatch.setattr(bi, "hand_terminal_to", lambda argv, env=None: handed.append(list(argv)) or 0)
    monkeypatch.setattr(bi.os, "_exit", lambda code: (_ for _ in ()).throw(SystemExit(code)))
    monkeypatch.setattr(bi, "sync_body_environment", lambda *a: None)
    return handed


def _venv(root: Path) -> Path:
    (root / "bin").mkdir(parents=True)
    python = root / "bin" / "python3"
    python.write_text("")
    return python


@pytest.mark.parametrize("name", [bi.SKIP_ENV, bi.REEXEC_ENV])
def test_a_process_told_to_stay_or_already_relaunched_stays(clean, monkeypatch, tmp_path, name):
    monkeypatch.setenv(name, "1")
    monkeypatch.setattr(bi, "venv_python_candidates", lambda d: pytest.fail("not even looked for"))
    bi.ensure(tmp_path, ["x.py"], label="T")
    assert clean == []


def test_inside_the_body_venv_already_it_stays(clean, monkeypatch, tmp_path):
    here = Path(sys.prefix) / "bin" / "python3"
    monkeypatch.setattr(bi, "venv_python_candidates", lambda d: [here])
    monkeypatch.setattr(bi.Path, "exists", lambda self: True)
    bi.ensure(tmp_path, ["x.py"], label="T")
    assert clean == []


def test_without_a_project_venv_the_interpreter_it_was_started_with_is_the_one(clean, monkeypatch, tmp_path):
    monkeypatch.setattr(bi, "venv_python_candidates", lambda d: [tmp_path / "absent" / "bin" / "python3"])
    monkeypatch.setattr(bi, "fittest_interpreter", lambda *a: pytest.fail("nothing to compare"))
    bi.ensure(tmp_path, ["x.py"], label="T")
    assert clean == []


def test_the_relaunch_carries_the_body_environment_and_never_loops(clean, monkeypatch, tmp_path, capsys):
    python = _venv(tmp_path / "venv")
    monkeypatch.setattr(bi, "venv_python_candidates", lambda d: [python])

    class Go:
        switch, reason = True, "fitter"
    monkeypatch.setattr(bi, "fittest_interpreter", lambda *a: Go())
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.delenv("PYTHONPATH", raising=False)
    with pytest.raises(SystemExit) as ended:
        bi.ensure(tmp_path, ["-m", "backend.core.ouroboros.cli.ov", "attach"], label="OV")
    assert ended.value.code == 0
    assert clean == [[str(python), "-m", "backend.core.ouroboros.cli.ov", "attach"]]
    assert os.environ[bi.REEXEC_ENV] == "1"
    assert os.environ["VIRTUAL_ENV"] == str((tmp_path / "venv").resolve())
    assert os.environ["PYTHONNOUSERSITE"] == "1"
    assert os.environ["PATH"].split(os.pathsep)[0] == str(python.parent)
    assert os.environ["PYTHONPATH"].split(os.pathsep)[:2] == [str(tmp_path.resolve()),
                                                             str(tmp_path.resolve() / "backend")]
    assert "[OV] Switching to:" in capsys.readouterr().out
    def looked(d):
        raise RuntimeError("looked again")
    monkeypatch.setattr(bi, "venv_python_candidates", looked)
    bi.ensure(tmp_path, ["x.py"], label="OV")                # the relaunched process does not relaunch again
    assert len(clean) == 1


def test_the_candidates_come_from_their_one_definition(monkeypatch, tmp_path):
    monkeypatch.delenv(bi.BODY_VENV_ENV, raising=False)
    monkeypatch.setenv("JARVIS_VENV_DIR", str(tmp_path / "hermetic"))
    roots = [c.parent.parent for c in bi.venv_python_candidates(REPO)]
    assert roots[0] == tmp_path / "hermetic" and REPO / "venv" in roots and REPO / ".venv" in roots


def test_the_fitness_question_is_the_kernels_declared_imports(monkeypatch, tmp_path):
    seen = {}

    class Fitness:
        @staticmethod
        def declared_imports(entry, root):
            seen["entry"] = entry
            return {}

        @staticmethod
        def choose(current, venv, declared):
            return "answer"
    monkeypatch.setattr(bi, "_load", lambda *a: Fitness)
    assert bi.fittest_interpreter(REPO, Path("/v/bin/python3"), "OV") == "answer"
    assert seen["entry"] == (REPO / bi.KERNEL_FILE).resolve()


def test_a_fitness_question_that_cannot_be_asked_leaves_the_venv_its_precedence(monkeypatch, capsys):
    def broken(*a):
        raise ImportError("gone")
    monkeypatch.setattr(bi, "_load", broken)
    assert bi.fittest_interpreter(REPO, Path("/v/bin/python3"), "OV") is None
    assert "[OV] interpreter fitness check unavailable" in capsys.readouterr().out


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX exec")
def test_a_real_relaunch_replaces_the_process_with_the_body_interpreter(tmp_path):
    """Driven for real: the first process execs the venv's interpreter, which
    runs the same program once more and stays."""
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "python3").symlink_to(sys.executable)
    program = tmp_path / "program.py"
    program.write_text(
        "import importlib.util, os, sys\n"
        f"spec = importlib.util.spec_from_file_location('bi', {str(REPO / 'backend/core/body_interpreter.py')!r})\n"
        "bi = importlib.util.module_from_spec(spec); sys.modules['bi'] = bi; spec.loader.exec_module(bi)\n"
        "print('ran', os.getpid(), os.environ.get(bi.REEXEC_ENV), sys.argv[1:], flush=True)\n"
        f"bi.ensure({str(tmp_path)!r}, [__file__] + sys.argv[1:], label='T')\n"
        "print('stayed', flush=True)\n")
    env = {k: v for k, v in os.environ.items() if k not in (bi.SKIP_ENV, bi.REEXEC_ENV)}
    env[bi.BODY_VENV_ENV] = str(venv)
    out = subprocess.run([sys.executable, str(program), "--flag"], env=env, capture_output=True,
                         text=True, timeout=60).stdout.splitlines()
    ran = [line for line in out if line.startswith("ran ")]
    assert len(ran) == 2 and ran[0].split()[1] == ran[1].split()[1]      # one process, replaced (same pid)
    assert ran[0].split()[2] == "None" and ran[1].split()[2] == "1"
    assert "['--flag']" in ran[1] and out[-1] == "stayed"


class _Stop(BaseException):
    pass


def test_ov_runs_in_the_body_interpreter_before_anything_else(monkeypatch):
    from backend.core.ouroboros.cli import ov
    asked = []

    def ensure(script_dir, relaunch, *, label):
        asked.append((Path(script_dir), list(relaunch), label))
        raise _Stop()
    monkeypatch.setattr(bi, "ensure", ensure)
    monkeypatch.setattr(sys, "argv", ["ov", "attach", "--no-sentinel"])
    with pytest.raises(_Stop):
        ov.main()
    assert asked == [(REPO, ["-m", "backend.core.ouroboros.cli.ov", "attach", "--no-sentinel"], "OV")]


def test_ov_called_with_its_arguments_has_chosen_its_interpreter(monkeypatch):
    from backend.core.ouroboros.cli import ov
    monkeypatch.setattr(bi, "ensure", lambda *a, **k: pytest.fail("not for a caller passing argv"))
    try:
        ov.main(["--help"])
    except SystemExit:
        pass


def test_a_trampoline_that_fails_never_stops_the_cockpit(monkeypatch):
    from backend.core.ouroboros.cli import ov

    def broken(*a, **k):
        raise OSError("no venv")
    seen = []
    monkeypatch.setattr(bi, "ensure", broken)
    monkeypatch.setattr(sys, "argv", ["ov", "--help"])
    import backend.core.ov_cockpit as cockpit
    monkeypatch.setattr(cockpit, "hold_window", lambda: seen.append("went on") or (_ for _ in ()).throw(_Stop()))
    with pytest.raises(_Stop):
        ov.main()
    assert seen == ["went on"]
