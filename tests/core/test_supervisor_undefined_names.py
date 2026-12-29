"""Names the kernel uses must exist.

``unified_supervisor.py`` cannot be imported by a test (importing it starts
the venv bootstrap), so nothing ever executed the branches that said
``logger.…`` with no module ``logger``, ``math.log`` / ``fnmatch.fnmatch`` /
``gc.get_objects`` with no import, ``memory.percent`` for a variable that was
never bound, ``_os.environ`` after ``del _os``, or ``kernel`` before
``async_main`` binds it. Each was a NameError (or UnboundLocalError) waiting
for its branch: the service registry could not be constructed, the adaptive
timeout never applied under load, four governance commands could not answer.
This reads the module the way the interpreter resolves names -- its symbol
tables -- and fails on a global that nothing defines."""
from __future__ import annotations

import ast
import builtins
import symtable
from pathlib import Path
from typing import Iterator, Set, Tuple

SUPERVISOR = Path(__file__).resolve().parents[2] / "unified_supervisor.py"
SOURCE = SUPERVISOR.read_text(encoding="utf-8")

#: Undefined names knowingly left in the file: none. (``_c_persist_dir`` was
#: one; the awareness engines it was handed to are now built, with the right
#: name, by a deferred start.)
KNOWN: Set[str] = set()


def _walk(table: symtable.SymbolTable) -> Iterator[symtable.SymbolTable]:
    yield table
    for child in table.get_children():
        yield from _walk(child)


def _module_names(top: symtable.SymbolTable) -> Set[str]:
    return {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}


def undefined_globals() -> Set[Tuple[str, str]]:
    top = symtable.symtable(SOURCE, str(SUPERVISOR), "exec")
    defined = _module_names(top) | set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__spec__"}
    # Globals a function declares and assigns (``global x``) are module names too.
    for table in _walk(top):
        for s in table.get_symbols():
            if s.is_declared_global() and s.is_assigned():
                defined.add(s.get_name())
    missing = set()
    for table in _walk(top):
        if table is top:
            continue
        for s in table.get_symbols():
            if s.is_global() and s.is_referenced() and s.get_name() not in defined:
                missing.add((s.get_name(), table.get_name()))
    return missing


def test_every_global_the_kernel_reads_is_defined() -> None:
    # Names deleted after the venv bootstrap are bound when its functions run.
    bootstrap = {"_os", "_sys", "_Path", "_venv_python_candidates", "_ensure_venv_python", "_early_sys",
                 "_early_os", "_early_signal"}
    missing = {(n, where) for n, where in undefined_globals() if n not in KNOWN and n not in bootstrap}
    assert not missing, f"undefined in unified_supervisor.py: {sorted(missing)}"


def test_the_names_that_were_missing() -> None:
    top = symtable.symtable(SOURCE, str(SUPERVISOR), "exec")
    names = _module_names(top)
    assert {"logger", "math", "fnmatch", "gc"} <= names
    assert ("memory", "_get_adaptive_timeout") not in undefined_globals()
    # The bootstrap's `_os` alias is deleted once it has run: service mode sets its flag through `os`.
    assert '_os.environ["JARVIS_SUPERVISOR_LOADING"]' not in SOURCE
    assert 'os.environ["JARVIS_SUPERVISOR_LOADING"] = "0"' in SOURCE
    # The governance commands answer and exit before `async_main` has a kernel, so none may read one.
    main = next(n for n in ast.walk(ast.parse(SOURCE)) if isinstance(n, ast.AsyncFunctionDef) and n.name == "async_main")
    seen = sorted((n.lineno, isinstance(n.ctx, ast.Store)) for n in ast.walk(main)
                  if isinstance(n, ast.Name) and n.id == "kernel")
    assert seen and seen[0][1], "`kernel` is read before it is bound"
