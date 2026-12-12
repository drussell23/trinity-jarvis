"""The kernel's recurring loops and how each handles a failed tick (kernel audit K6).

A recurring loop is a ``while`` that sleeps (``sleep``/``wait_for``) in a
function's own body. Its tick handler is a broad ``except`` (``Exception``,
``BaseException`` or bare) on a ``try`` that sits directly in the loop body.
The handler is QUIET when it says nothing a default log shows and does not
go through ``recurring_failure``. A loop with no such ``try`` is listed too:
its first error ends it.
"""
import ast
from typing import Iterator, List, Tuple

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
SAID = {"warning", "error", "exception", "critical", "info", "warn", "print", "after", "note"}


def _own(node: ast.AST) -> Iterator[ast.AST]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, FUNCTIONS + (ast.ClassDef, ast.Lambda)):
            continue
        yield child
        yield from _own(child)


def _functions(node: ast.AST, prefix: str = "") -> Iterator[Tuple[ast.AST, str]]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, FUNCTIONS):
            yield child, prefix + child.name
            yield from _functions(child, f"{prefix}{child.name}.")
        elif isinstance(child, ast.ClassDef):
            yield from _functions(child, f"{prefix}{child.name}.")
        else:
            yield from _functions(child, prefix)


def _sleeps(node: ast.AST) -> bool:
    return any(isinstance(n, ast.Call) and getattr(n.func, "attr", "") in ("sleep", "wait_for") for n in _own(node))


def _broad(handler: ast.ExceptHandler) -> bool:
    kinds = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]
    return handler.type is None or any(getattr(k, "id", getattr(k, "attr", "")) in ("Exception", "BaseException")
                                       for k in kinds)


def _said_by(call: ast.Call) -> str:
    """The call's name; for the kernel's ``_rate_limited_log(logger, level, ...)``, its level."""
    name = getattr(call.func, "attr", getattr(call.func, "id", ""))
    if name == "_rate_limited_log" and len(call.args) > 1 and isinstance(call.args[1], ast.Constant):
        return str(call.args[1].value)
    return name


def _quiet(handler: ast.ExceptHandler) -> bool:
    return not {_said_by(c) for c in ast.walk(handler) if isinstance(c, ast.Call)} & SAID


def quiet_ticks(source: str) -> List[str]:
    """``Qualified.name#n`` of every quiet tick handler (n counts them within a
    function) and ``Qualified.name#untried`` of every loop without one."""
    found: List[str] = []
    for fn, name in _functions(ast.parse(source)):
        n = 0
        for loop in (w for w in _own(fn) if isinstance(w, ast.While) and _sleeps(w)):
            handlers = [h for t in loop.body if isinstance(t, ast.Try) for h in t.handlers if _broad(h)]
            if not handlers:
                found.append(f"{name}#untried")
            for handler in filter(_quiet, handlers):
                n += 1
                found.append(f"{name}#{n}")
    return sorted(found)
