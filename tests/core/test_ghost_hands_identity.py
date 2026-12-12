"""Ghost Hands is one package, under whichever name it is imported
(backend/ghost_hands; ``core.module_identity``).

2026-11-17 08:14: with backend/ on sys.path, ``ghost_hands.orchestrator`` and
``backend.ghost_hands.orchestrator`` were two modules -- two orchestrators,
two narration engines, each with a voice of its own. Every import now names
the package canonically, and every module is the same object under both
names whatever loads it first.
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
MODULES = ["__init__", "ax_windows", "background_actuator", "pid_click", "installed_apps", "n_optic_nerve",
           "narration_engine", "orchestrator", "running_apps", "silent_actuator", "worker_process",
           "yabai_aware_actuator"]

_CHILD = """
import importlib, sys
sys.path[:0] = [{repo!r}, {backend!r}]
first, second = sys.argv[1], sys.argv[2]
a = importlib.import_module(first)
b = importlib.import_module(second)
names = [n for n in sys.modules if n.endswith("ghost_hands.narration_engine")]
engines = {{id(sys.modules[n]) for n in names}}
print(a is b, len(engines))
"""


@pytest.mark.parametrize("first, second", [
    ("backend.ghost_hands.orchestrator", "ghost_hands.orchestrator"),
    ("ghost_hands.orchestrator", "backend.ghost_hands.orchestrator"),
    ("ghost_hands.narration_engine", "backend.ghost_hands.narration_engine"),
    ("ghost_hands", "backend.ghost_hands"),
])
def test_either_name_loads_the_one_module(first, second, tmp_path):
    """In a fresh interpreter, with backend/ on sys.path as the kernel runs."""
    script = tmp_path / "load.py"
    script.write_text(_CHILD.format(repo=str(REPO), backend=str(REPO / "backend")))
    done = subprocess.run([sys.executable, str(script), first, second], capture_output=True, text=True,
                          timeout=120, cwd=str(tmp_path))
    assert done.returncode == 0, done.stderr[-2000:]
    same, engines = done.stdout.strip().splitlines()[-1].split()
    assert same == "True" and engines == "1"


@pytest.mark.parametrize("module", MODULES)
def test_every_module_of_the_package_unifies_its_names(module):
    source = (REPO / "backend" / "ghost_hands" / f"{module}.py").read_text()
    assert "_unify_module_identity(__name__)" in source


def test_nothing_imports_the_package_by_its_drifted_name():
    """``ghost_hands.x`` resolves only because backend/ is on sys.path; the
    package's name is ``backend.ghost_hands`` (inside it: relative imports)."""
    drifted = []
    for path in (REPO / "backend").rglob("*.py"):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            drifted += [f"{path.relative_to(REPO)}:{node.lineno}" for n in names
                        if n == "ghost_hands" or n.startswith("ghost_hands.")]
    assert drifted == []


def test_a_script_run_directly_registers_no_second_name():
    from backend.core.module_identity import unify

    before = set(sys.modules)
    unify("__main__")
    assert set(sys.modules) == before
