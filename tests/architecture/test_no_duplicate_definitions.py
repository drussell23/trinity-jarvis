"""A second definition silently replaces the first.

The 2026-11-01 merge pasted older copies of functions below their current
versions. Python let the older copy win, so the code looked complete, imported
cleanly, and raised TypeError when the newer caller reached it.
"""
from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterator, List, Tuple

_REPO = Path(__file__).resolve().parents[2]
_SCANNED = _REPO / "backend" / "core" / "ouroboros"
_VARIANT_DECORATORS = ("overload", ".setter", ".getter", ".deleter", "register")
_DEFINITION = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _is_variant(node: ast.AST) -> bool:
    return any(
        marker in ast.unparse(decorator)
        for decorator in getattr(node, "decorator_list", ())
        for marker in _VARIANT_DECORATORS
    )


def _duplicates(tree: ast.Module) -> Iterator[Tuple[str, List[int]]]:
    """Names defined twice directly in one module or class body. Definitions
    under if/try are alternatives rather than overwrites, so they don't count."""
    def walk(body: List[ast.stmt], scope: str) -> Iterator[Tuple[str, List[int]]]:
        seen: Dict[str, List[int]] = defaultdict(list)
        for node in body:
            if isinstance(node, _DEFINITION):
                if not _is_variant(node):
                    seen[node.name].append(node.lineno)
                if isinstance(node, ast.ClassDef):
                    yield from walk(node.body, f"{scope}{node.name}.")
        for name, lines in seen.items():
            if len(lines) > 1:
                yield f"{scope}{name}", lines

    return walk(tree.body, "")


def test_the_scan_catches_a_pasted_definition():
    source = "def a(): ...\nclass C:\n    def m(self): ...\n    def m(self): ...\ndef a(): ...\n"
    assert sorted(_duplicates(ast.parse(source))) == [("C.m", [3, 4]), ("a", [1, 5])]


def test_the_scan_allows_alternatives_and_variants():
    source = (
        "try:\n    def a(): ...\nexcept Exception:\n    def a(): ...\n"
        "class C:\n    @property\n    def p(self): ...\n"
        "    @p.setter\n    def p(self, v): ...\n"
    )
    assert list(_duplicates(ast.parse(source))) == []


def test_no_definition_overwrites_another():
    found = {}
    for path in _SCANNED.rglob("*.py"):
        hits = dict(_duplicates(ast.parse(path.read_text(encoding="utf-8"))))
        if hits:
            found[str(path.relative_to(_REPO))] = hits
    assert not found, f"duplicate definitions: {found}"
