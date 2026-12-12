"""
Root conftest — dynamic resolution of the legacy root-level ``test_*.py`` files.

The CI blind spot
-----------------
``pytest.ini`` pinned ``testpaths = tests``, so the 89 ``test_*.py`` files sitting
at the repository root were never collected. 65 of them define real test
functions; that coverage has been invisible to CI for the life of the repo.

Why this is a gate and not a plain glob
---------------------------------------
Those files are scripts as much as they are tests. A static AST census of all 89
(no imports executed) found:

  * 65 define test functions  -> real, collectible coverage
  * 24 define none            -> pure scripts; collecting them imports them for
                                 zero test yield
  * 78 carry module-level executable statements, which run at *collection* time

In the 65 test-bearing files the module-level code is benign — ``sys.path.insert``,
``logging.basicConfig``, ``Path``, ``os.getcwd``. The hazardous code lives almost
entirely in the 24 script-only files: ``test_pyautogui_direct.py`` (24 top-level
statements), ``test_direct_click.py``, ``test_tv_detection.py`` (30) drive the
mouse, synthesize clicks and probe displays on import. Enabling a blanket glob
would fire all of that during ``--collect-only``.

So collection is resolved dynamically: a file is collected only if it actually
declares tests. The rule is computed, not a hand-maintained denylist, so it stays
correct as files are added or gutted.

``_UNSAFE_AT_IMPORT`` is the one explicit carve-out — files that declare tests but
still cannot be safely imported.
"""

from __future__ import annotations

import ast
import logging
from pathlib import Path
from typing import Any, Optional

import pytest

logger = logging.getLogger(__name__)

_HERE = Path(__file__).parent

#: Test-bearing files that nevertheless cannot be safely imported.
#:
#: A static AST census cannot detect a *hang* — only executing the import does.
#: A per-file collection probe (45s ceiling, 64 admitted files) found four that
#: never return: they load speech/vision models or probe hardware at module
#: scope. A hang is strictly worse than a failure in CI, because it burns the
#: whole job's wall clock and reports nothing, so these are gated by name.
#:
#: Deliberately NOT listed here: the six modules whose collection *errors*
#: (missing ``pyautogui`` / ``pytesseract``, and one genuine stale import of
#: ``get_advanced_autonomous_engine``). Those are true findings — the first yield
#: of closing this blind spot — and hiding them would recreate the blind spot in
#: a new place. They should be fixed, not silenced.
_UNSAFE_AT_IMPORT = frozenset(
    {
        # asyncio.run(...) at module scope — starts a live handler on import.
        "test_live_handler.py",
    }
)


def _declares_tests(path: Path) -> bool:
    """True if ``path`` declares a pytest-visible test, judged without importing.

    Mirrors the ``python_functions``/``python_classes`` patterns in pytest.ini:
    a module-level ``test_*`` function, or a ``Test*`` class holding one.
    """
    try:
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
    except (SyntaxError, OSError):
        # Unparseable: let pytest surface the real error rather than hide it.
        return True

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            return True
        if isinstance(node, ast.ClassDef) and node.name.startswith("Test"):
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)) and member.name.startswith("test_"):
                    return True
    return False


def _resolve_root_ignores() -> list[str]:
    """Root-level ``test_*.py`` files that must not be collected."""
    ignored: list[str] = []
    for path in sorted(_HERE.glob("test_*.py")):
        if path.name in _UNSAFE_AT_IMPORT or not _declares_tests(path):
            ignored.append(path.name)
    return ignored


#: The root files withheld from collection (:func:`pytest_pycollect_makemodule`).
WITHHELD = frozenset(_resolve_root_ignores())


class Withheld(pytest.File):
    """A root file collected as nothing, and never imported."""

    def collect(self) -> list:
        return []


def pytest_pycollect_makemodule(module_path: Path, parent: Any) -> Optional[pytest.File]:
    """A withheld root file becomes a collector of nothing -- answered here,
    before anything imports it.

    It was ``collect_ignore``, which never took: ``testpaths = tests test_*.py``
    hands every root file to pytest as a STARTING argument, and pytest (9.2)
    applies neither ``collect_ignore`` nor ``pytest_ignore_collect`` to those.
    So every script this gate names was imported at collection -- 2026-11-30,
    ``test_connector.py`` ran ``sys.exit(1)`` at import, pytest died with an
    INTERNALERROR, and every root file after it in the alphabet went
    uncollected (the mouse-driving scripts above among those it would have
    run). Which module a file becomes is asked first, and only once, here."""
    if module_path.parent == _HERE and module_path.name in WITHHELD:
        return Withheld.from_parent(parent, path=module_path)
    return None

#: Every suite launched from this checkout is admitted and memory-contained
#: by the resource-aware execution lock (see the plugin's docstring).
pytest_plugins = ["tests.support.execution_lock_plugin"]

logger.debug(
    "[root-conftest] collecting %d root test modules, ignoring %d script-only/unsafe",
    len(list(_HERE.glob("test_*.py"))) - len(WITHHELD),
    len(WITHHELD),
)
