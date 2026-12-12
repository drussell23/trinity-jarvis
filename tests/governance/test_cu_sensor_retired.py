"""The computer-use execution sensor is retired, and nothing reaches for it.

``CUExecutionSensor`` was started from the boot path only, kept the user's
spoken goals in ``.jarvis/cu_failure_journal.jsonl`` and was replaced for the
hands by HandsSense (#71204), which keeps structure only. These tests fail if
any code -- not prose -- names the sensor, its signal source or its journal
again.

Read from the tree with ``git grep`` to find candidates, then parsed: a match
only in a comment or a docstring is history, not a reference.
"""
from __future__ import annotations

import ast
import importlib.util
import subprocess
from pathlib import Path
from typing import Iterator, List, Tuple

import pytest

ROOT = Path(__file__).resolve().parents[2]
NAMES = ("cu_execution_sensor", "CUExecutionSensor", "cu_execution", "CU_EXECUTION", "CUExecution",
         "cu_failure_journal")
# Code the product runs or tests; papers, docs and generated pages describe history.
CODE = (":(glob)backend/**/*.py", ":(glob)brainstem/**/*.py", "unified_supervisor.py", ":(glob)tests/**/*.py")


def _candidates() -> List[Path]:
    argv = ["git", "grep", "-l", "-I", "-F"]
    for n in NAMES:
        argv += ["-e", n]
    out = subprocess.run([*argv, "--", *CODE], cwd=ROOT, capture_output=True, text=True)
    assert out.returncode in (0, 1), out.stderr        # 1 = nothing matched
    return [ROOT / line for line in out.stdout.splitlines() if line]


def _docstrings(tree: ast.AST) -> set:
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                found.add(id(body[0].value))
    return found


def references(source: str) -> Iterator[Tuple[int, str]]:
    """Every place *source* names a retired thing in code: an import, a name,
    an attribute, or a string that is not a docstring."""
    tree = ast.parse(source)
    prose = _docstrings(tree)

    def named(text: str) -> bool:
        return any(n in text for n in NAMES)
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if named(a.name):
                    yield node.lineno, a.name
        elif isinstance(node, ast.ImportFrom):
            for text in (node.module or "", *(a.name for a in node.names)):
                if named(text):
                    yield node.lineno, text
        elif isinstance(node, ast.Name) and named(node.id):
            yield node.lineno, node.id
        elif isinstance(node, ast.Attribute) and named(node.attr):
            yield node.lineno, node.attr
        elif isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in prose \
                and named(node.value):
            yield node.lineno, node.value[:60]


def test_no_code_names_the_retired_sensor_its_source_or_its_journal():
    me = Path(__file__).resolve()
    found = [(str(p.relative_to(ROOT)), line, what)
             for p in _candidates() if p.resolve() != me
             for line, what in references(p.read_text(encoding="utf-8", errors="replace"))]
    assert found == []


def test_the_sensor_module_is_gone():
    assert importlib.util.find_spec("backend.core.ouroboros.governance.intake.sensors.cu_execution_sensor") is None


def test_the_signal_source_is_not_accepted():
    from backend.core.ouroboros.governance.intake import intent_envelope
    from backend.core.ouroboros.governance.intent.signals import SignalSource
    assert "cu_execution" not in {s.value for s in SignalSource}
    assert "cu_execution" not in intent_envelope._VALID_SOURCES


@pytest.mark.parametrize("source,expected", [
    ("import backend.core.ouroboros.governance.intake.sensors.cu_execution_sensor", 1),
    ("from x.sensors.cu_execution_sensor import CUExecutionSensor", 2),
    ("from x import CUExecutionSensor", 1),
    ("s = CUExecutionSensor()", 1),
    ("router.cu_execution", 1),
    ("p = '.jarvis/cu_failure_journal.jsonl'", 1),
    ("SOURCES = {'cu_execution': 5}", 1),
    ("SignalSource.CU_EXECUTION", 1),
    ('"""CUExecutionSensor was replaced."""', 0),                  # a module docstring is history
    ("def f():\n    '''cu_failure_journal is gone'''\n    return 1", 0),
    ("# CUExecutionSensor\nx = 1", 0),                              # a comment is history
    ("x = 'hands_sense'", 0),
])
def test_what_counts_as_a_reference(source, expected):
    assert len(list(references(source))) == expected
