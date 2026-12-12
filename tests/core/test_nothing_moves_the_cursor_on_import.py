"""Nothing moves the user's cursor just by being loaded or by JARVIS starting.

Operator rule (2026-11-18): neither JARVIS nor a test may move, warp, hide or
borrow the user's cursor. Until 2026-11-20 the backend broke it on EVERY boot:
``backend/main.py`` exec'd ``diagnose_coordinate_doubling.py`` from its
lifespan, and that script's top level moved the pointer to (100, 100) and
(1236, 12). Five root one-offs did the same the moment they were imported.

This walks every tracked Python file (tests excepted) and fails on a pointer
call that runs at import: in the module body or in a top-level ``if``/``try``/
``with``, but not inside a function, class or ``if __name__ == "__main__"``.
"""
from __future__ import annotations

import ast
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

#: pyautogui's pointer functions and the Quartz calls that move or click the
#: real cursor. A call of one of these names at import time is a violation.
POINTER_CALLS = frozenset({
    "moveTo", "moveRel", "dragTo", "dragRel", "click", "doubleClick", "tripleClick", "rightClick",
    "middleClick", "mouseDown", "mouseUp", "scroll", "hscroll", "vscroll",
    "CGWarpMouseCursorPosition", "CGEventPost", "CGPostMouseEvent", "CGDisplayMoveCursorToPoint",
})


def _is_main_guard(node: ast.stmt) -> bool:
    if not (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)):
        return False
    sides = [node.test.left, *node.test.comparators]
    return any(isinstance(s, ast.Name) and s.id == "__name__" for s in sides)


def import_time_pointer_calls(tree: ast.Module) -> list:
    """(line, name) of each pointer call that runs when the module is imported."""
    found, stack = [], [st for st in tree.body if not _is_main_guard(st)]
    while stack:
        node = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            continue
        if isinstance(node, ast.Call):
            fn = node.func
            name = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
            if name in POINTER_CALLS:
                found.append((node.lineno, name))
        stack.extend(ast.iter_child_nodes(node))
    return sorted(found)


def _tracked_python():
    out = subprocess.run(["git", "ls-files", "-z", "*.py"], cwd=REPO_ROOT, check=True,
                         capture_output=True, text=True).stdout
    return [p for p in out.split("\0") if p and not p.startswith("tests/") and "/tests/" not in p]


def test_no_tracked_file_moves_the_pointer_when_imported() -> None:
    bad = []
    for rel in _tracked_python():
        try:
            tree = ast.parse((REPO_ROOT / rel).read_text(errors="ignore"))
        except SyntaxError:
            continue
        bad += [f"{rel}:{line} {name}()" for line, name in import_time_pointer_calls(tree)]
    assert not bad, "moves the user's cursor at import (never-take-the-cursor):\n  " + "\n  ".join(bad)


def test_the_backend_runs_no_script_at_boot() -> None:
    """The boot path exec'd a diagnostic script; nothing in main.py may exec a file."""
    tree = ast.parse((REPO_ROOT / "backend/main.py").read_text())
    execs = [n.lineno for n in ast.walk(tree)
             if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "exec"]
    assert not execs, f"backend/main.py exec()s at lines {execs}"
    for gone in ("diagnose_coordinate_doubling.py", "pyautogui_intercept.py"):
        assert not (REPO_ROOT / gone).exists(), gone


def test_the_detector_sees_each_import_time_shape() -> None:
    src = (
        "import pyautogui, Quartz\n"
        "pyautogui.moveTo(1, 2)\n"
        "for p in pts:\n    pyautogui.click(*p)\n"
        "try:\n    Quartz.CGWarpMouseCursorPosition(pt)\nexcept Exception:\n    pass\n"
        "def later():\n    pyautogui.click()\n"
        "class K:\n    def m(self):\n        pyautogui.moveTo(0, 0)\n"
        "if __name__ == '__main__':\n    pyautogui.click()\n"
        "handler = lambda: pyautogui.click()\n"
    )
    assert import_time_pointer_calls(ast.parse(src)) == [(2, "moveTo"), (4, "click"), (6, "CGWarpMouseCursorPosition")]
