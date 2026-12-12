"""No code the supervisor runs after a ``del`` reaches a name that ``del`` removed.

unified_supervisor.py imports early modules under private names
(``_early_sys``, ``_os``, ...) and deletes them once the early checks are
done. A function that reads one of those names still works when it is
called before the ``del`` and raises NameError when it is called after.
2026-11-29, live: ``_hand_terminal_to`` (the terminal handover) read
``_early_sys``; the --restart viewer called it before ``del _early_sys``
and worked, the venv relaunch called it after and a bare
``python3 unified_supervisor.py`` died instead of relaunching.

The check follows execution order through the module's top-level statements
(into if/try/with/loop bodies, which run then; not into function bodies,
which run when called) and, for every name a statement reaches, through the
module's own functions it calls, transitively.
"""
from __future__ import annotations

import ast
import symtable
import textwrap
from pathlib import Path
from typing import Dict, Iterator, List, Set, Tuple

ROOT = Path(__file__).resolve().parents[2]
SUPERVISOR = ROOT / "unified_supervisor.py"

_BLOCKS = (ast.If, ast.Try, ast.With, ast.For, ast.While, ast.AsyncWith, ast.AsyncFor)
_DEFERRED = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _function_globals(source: str, name: str) -> Dict[str, Set[str]]:
    """Each module-level function's global reads, its nested functions' included."""
    reads: Dict[str, Set[str]] = {}

    def gather(table: symtable.SymbolTable) -> Set[str]:
        found = {s.get_name() for s in table.get_symbols() if s.is_global() and s.is_referenced()}
        for child in table.get_children():
            found |= gather(child)
        return found
    for child in symtable.symtable(source, name, "exec").get_children():
        if child.get_type() == "function":
            reads.setdefault(child.get_name(), set()).update(gather(child))
    return reads


def _statements(body: List[ast.stmt]) -> Iterator[ast.stmt]:
    """Top-level statements in the order they run, blocks opened."""
    for node in body:
        if isinstance(node, _BLOCKS):
            yield node                                   # its own header (test, items, iter)
            for field in ("body", "orelse", "finalbody"):
                yield from _statements(getattr(node, field, []) or [])
            for handler in getattr(node, "handlers", []) or []:
                yield from _statements(handler.body)
        else:
            yield node


def _loads_now(node: ast.AST) -> Set[str]:
    """Names a statement reads when it runs (not inside a def or lambda it makes)."""
    found: Set[str] = set()

    def visit(n: ast.AST, top: bool) -> None:
        if not top and isinstance(n, _DEFERRED):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for d in n.decorator_list + n.args.defaults + n.args.kw_defaults:
                    if d is not None:
                        visit(d, False)                  # decorators and defaults run now
            return
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load):
            found.add(n.id)
        for child in ast.iter_child_nodes(n):
            if isinstance(n, _BLOCKS) and child in sum((getattr(n, f, []) or [] for f in
                                                        ("body", "orelse", "finalbody", "handlers")), []):
                continue                                 # a block's body is its own statements
            visit(child, False)
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        for d in node.decorator_list:
            visit(d, False)
        if isinstance(node, ast.ClassDef):
            for b in node.bases:
                visit(b, False)
        else:
            for d in node.args.defaults + node.args.kw_defaults:
                if d is not None:
                    visit(d, False)
        return found
    visit(node, True)
    return found


def reached_after_delete(source: str, name: str = "<module>") -> List[Tuple[int, str, str]]:
    """(line, what it runs, the deleted name it reaches) for each such case."""
    reads = _function_globals(source, name)
    deleted: Dict[str, int] = {}
    problems: List[Tuple[int, str, str]] = []
    for stmt in _statements(ast.parse(source).body):
        if isinstance(stmt, ast.Delete):
            for target in stmt.targets:
                for e in (target.elts if isinstance(target, ast.Tuple) else [target]):
                    if isinstance(e, ast.Name):
                        deleted[e.id] = stmt.lineno
            continue
        bound = {t.id for t in ast.walk(stmt) if isinstance(t, ast.Name) and isinstance(t.ctx, ast.Store)}
        if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(stmt.name)
        if isinstance(stmt, (ast.Import, ast.ImportFrom)):
            bound |= {(a.asname or a.name).split(".")[0] for a in stmt.names}
        seen: Set[str] = set()
        todo = [(n, n) for n in _loads_now(stmt)]
        while todo:
            via, ref = todo.pop()
            if ref in seen:
                continue
            seen.add(ref)
            if ref in deleted:
                problems.append((stmt.lineno, via, ref))
            todo += [(ref, r) for r in reads.get(ref, ())]
        for b in bound:
            deleted.pop(b, None)                         # bound again: alive from here on
    return problems


# -- the checker itself ---------------------------------------------------------------------------------

def _case(code: str) -> List[Tuple[int, str, str]]:
    return reached_after_delete(textwrap.dedent(code))


def test_a_call_after_the_delete_that_reaches_the_name_is_found():
    assert _case("""
        import sys as _s
        def f():
            return _s.argv
        f()
        del _s
        f()
    """) == [(7, "f", "_s")]


def test_it_follows_calls_through_the_module_s_own_functions():
    assert _case("""
        import os as _o
        def inner():
            return _o.getpid()
        def outer():
            def nested():
                return inner()
            return nested()
        del _o
        if True:
            try:
                outer()
            except Exception:
                pass
    """) == [(12, "inner", "_o")]


def test_a_function_that_binds_its_own_module_is_fine_and_so_is_a_name_bound_again():
    assert _case("""
        import os as _o
        def f():
            import os as _mine
            return _mine.getpid()
        del _o
        f()
        _o = 1
        print(_o)
        del _o
        import os as _o
        print(_o)
    """) == []


def test_defining_a_function_runs_its_defaults_not_its_body():
    assert _case("""
        import os as _o
        X = 1
        del _o, X
        def later():
            return _o.getpid()
        def now(a=X):
            pass
    """) == [(7, "X", "X")]


# -- the supervisor -------------------------------------------------------------------------------------

def test_the_supervisor_reaches_no_name_it_deleted():
    source = SUPERVISOR.read_text(encoding="utf-8")
    assert reached_after_delete(source, str(SUPERVISOR)) == []


def test_the_check_sees_the_supervisor_s_deletes_and_the_relaunch_after_them():
    """Not vacuous: the deletes and the late call it guards are where it looks."""
    source = SUPERVISOR.read_text(encoding="utf-8")
    tree = ast.parse(source)
    deletes = [s for s in _statements(tree.body) if isinstance(s, ast.Delete)]
    names = {e.id for d in deletes for t in d.targets
             for e in (t.elts if isinstance(t, ast.Tuple) else [t]) if isinstance(e, ast.Name)}
    assert {"_early_sys", "_early_os", "_early_signal", "_sys", "_os"} <= names
    early = min(d.lineno for d in deletes if any(isinstance(e, ast.Name) and e.id == "_early_sys"
                                                 for t in d.targets
                                                 for e in (t.elts if isinstance(t, ast.Tuple) else [t])))
    reads = _function_globals(source, str(SUPERVISOR))
    assert "_body_interpreter" in reads["_ensure_venv_python"]
    assert any(s.lineno > early and "_ensure_venv_python" in _loads_now(s) for s in _statements(tree.body))
