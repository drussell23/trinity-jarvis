"""What tests/core/test_one_boot_memory_rule.py reads out of a source file (K1).

Two readings from one parse and one walk:

* the retired machine-size switch ("under 20 GiB of RAM: a small machine"),
  looked for as a VALUE: every constant expression is worked out the way the
  compiler would (arithmetic and shifts over literals, and over names the file
  assigns once to such an expression), so no spelling of it passes;
* a quantity of this machine's memory compared with a number written in the
  file (``total_gb < 20``).

It errs toward finding: a name is taken for its number wherever it is used. A
constant imported from another module is not followed.

Standard library only: a cold read of the whole backend runs it in worker
processes, which import nothing else.
"""
from __future__ import annotations

import ast
import collections
import operator
import re
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence, Tuple, Union

RETIRED_SWITCH = 20 << 30
_FOLDS = {ast.Mult: operator.mul, ast.Pow: operator.pow, ast.LShift: operator.lshift,
          ast.Add: operator.add, ast.Sub: operator.sub, ast.FloorDiv: operator.floordiv,
          ast.RShift: operator.rshift}
_GROWS = (ast.Pow, ast.LShift)
_MOST_BITS = 80                                     # a shift or power past this is no size of RAM
_BINDS = (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.NamedExpr, ast.For)
_VALUED = (ast.Constant, ast.BinOp, ast.Name)
Number = Union[int, float]
Names = Dict[str, Number]

# A quantity of this machine's memory, by what the code calls it or by where it reads it. Nothing
# else is looked at: ``timeout_s < 20`` is not a bound on memory.
_MEMORY_NAME = re.compile(r"^_*(?:\w+_)?(?:ram|mem|memory)_gb$|^_*(?:total|available)_gb$", re.IGNORECASE)
_MEMORY_FIELDS = ("total", "available")


def _applied(op: type, left: Number, right: Number) -> Optional[Number]:
    if op in _GROWS and not 0 <= right <= _MOST_BITS:
        return None                                 # never worked out: 1 << 10 ** 9 would not come back
    try:
        value = _FOLDS[op](left, right)
    except (TypeError, ValueError, OverflowError, ZeroDivisionError):
        return None
    return value if abs(value) < (1 << _MOST_BITS) else None


def folded(node: ast.AST, names: Names) -> Optional[Number]:
    """What a constant expression comes to; None when it is not one."""
    if isinstance(node, ast.Constant):
        return node.value if type(node.value) in (int, float) else None
    if isinstance(node, ast.Name):
        return names.get(node.id)
    if not isinstance(node, ast.BinOp) or type(node.op) not in _FOLDS:
        return None
    left, right = folded(node.left, names), folded(node.right, names)
    if left is None or right is None:
        return None
    return _applied(type(node.op), left, right)


def _bindings(nodes: Sequence[ast.AST]) -> Iterator[Tuple[str, Optional[ast.AST]]]:
    """Each time the file binds a plain name, and the expression it is given (None: not one value)."""
    for node in nodes:
        if not isinstance(node, _BINDS):
            continue
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        value = None if isinstance(node, (ast.AugAssign, ast.For)) else node.value
        for target in targets:
            if isinstance(target, ast.Name):
                yield target.id, value


def _constants(nodes: Sequence[ast.AST]) -> Names:
    """Names that stand for one number (``GB = 1024 ** 3``, ``SMALL = 20 * GB``), however chained."""
    bindings = list(_bindings(nodes))
    times = collections.Counter(name for name, _ in bindings)
    once = {name: value for name, value in bindings if times[name] == 1 and value is not None}
    names: Names = {}
    while True:
        more = {name: folded(value, names) for name, value in once.items() if name not in names}
        more = {name: value for name, value in more.items() if value is not None}
        if not more:
            return names
        names.update(more)


def called(node: ast.AST) -> str:
    """The plain name of what a call calls: ``f(...)`` and ``x.f(...)`` are both ``f``."""
    func = node.func if isinstance(node, ast.Call) else None
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _names_memory(node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute) and node.attr in _MEMORY_FIELDS and called(node.value) == "virtual_memory":
        return True                                     # psutil.virtual_memory().total, however it is scaled
    name = node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")
    return bool(_MEMORY_NAME.match(name or ""))


def _is_bound(node: ast.Compare, names: Names) -> bool:
    """One side is a number written in the file (not zero), another a quantity of memory."""
    sides = [node.left, *node.comparators]
    written = [side for side in sides if folded(side, names) not in (None, 0)]
    asked = [side for side in sides if all(side is not one for one in written)]
    return bool(written) and any(_names_memory(part) for side in asked for part in ast.walk(side))


def _read(source: str) -> Tuple[List[ast.AST], Names]:
    nodes = list(ast.walk(ast.parse(source)))           # one parse, one walk, for both readings
    return nodes, _constants(nodes)


def _switch_lines(nodes: Sequence[ast.AST], names: Names) -> List[int]:
    return sorted({node.lineno for node in nodes
                   if isinstance(node, _VALUED) and folded(node, names) == RETIRED_SWITCH})


def _bound_lines(nodes: Sequence[ast.AST], names: Names) -> List[int]:
    return sorted(node.lineno for node in nodes if isinstance(node, ast.Compare) and _is_bound(node, names))


def ram_literals(source: str) -> List[int]:
    """The lines of *source* where a constant expression comes to the retired switch."""
    return _switch_lines(*_read(source))


def memory_bounds(source: str) -> List[int]:
    """A line of *source* for each comparison of a quantity of memory with a number written there."""
    return _bound_lines(*_read(source))


def findings(source: str) -> List[List[int]]:
    """Both readings of one file: the retired switch's lines, the written bounds' lines."""
    nodes, names = _read(source)
    return [_switch_lines(nodes, names), _bound_lines(nodes, names)]


def read_path(job: Tuple[str, str]) -> Optional[List[List[int]]]:
    """The findings of the file *job* names (root, path); None when it cannot be read. Runs in a worker."""
    root, path = job
    try:
        return findings((Path(root) / path).read_text(encoding="utf-8", errors="replace"))
    except (OSError, SyntaxError, ValueError):
        return None
