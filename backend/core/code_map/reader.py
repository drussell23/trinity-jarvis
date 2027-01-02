"""Reads one Python file into names: what it defines, and what each part of it uses.

Every definition has its full name (``backend.core.x.Thing.run``), and so has
what a call points at, worked out from the file's own imports and scopes. Two
files are linked when the names are equal, so a file can be read, replaced or
dropped alone and nothing has to be linked again.

What cannot be known from the file is not guessed: a call on a value whose type
is unknown points at ``?.run``. Python 3.9+, standard library only.
"""
from __future__ import annotations

import ast
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Union

#: Bump when the same source would be read differently: what is stored is read again.
VERSION = 1
UNKNOWN = "?"

CALLS, IMPORTS, INHERITS = "calls", "imports", "inherits"
_Function = (ast.FunctionDef, ast.AsyncFunctionDef)
_Def = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


@dataclass(frozen=True)
class Symbol:
    name: str
    kind: str                   # module, class, function, method, variable
    line: int
    end_line: int
    doc: str = ""               # the first line of its docstring


@dataclass(frozen=True)
class Reference:
    source: str
    target: str
    kind: str
    line: int


@dataclass
class Module:
    name: str
    symbols: List[Symbol] = field(default_factory=list)
    references: List[Reference] = field(default_factory=list)
    #: Names it only passes on (``from x import y``): its own name for it -> where it comes from.
    aliases: Dict[str, str] = field(default_factory=dict)


@dataclass
class _Scope:
    name: str
    kind: str
    names: Dict[str, Optional[str]]
    outer: Optional["_Scope"] = None
    bases: List[str] = field(default_factory=list)

    def find(self, name: str) -> Optional[str]:
        """What *name* stands for here. A class's own names are not seen from inside its methods."""
        scope: Optional[_Scope] = self
        while scope is not None:
            if name in scope.names and (scope is self or scope.kind != "class"):
                return scope.names[name]
            scope = scope.outer
        return None

    def owner(self) -> Optional["_Scope"]:
        """The class this is a method of, or is nested in a method of."""
        scope = self.outer
        while scope is not None and scope.kind != "class":
            scope = scope.outer
        return scope


def module_name(path: str) -> str:
    """``backend/core/x.py`` -> ``backend.core.x``; a package is named by its folder."""
    parts = path.replace("\\", "/")[:-len(".py")].split("/")
    return ".".join(parts[:-1] if parts[-1] == "__init__" and len(parts) > 1 else parts)


def read(source: str, path: str) -> Module:
    """*source*, the text of the file at *path* (from the repository's top). SyntaxError as Python raises it."""
    tree = ast.parse(source)
    return _Reader(module_name(path), path.endswith("__init__.py")).module(tree, source.count("\n") + 1)


def _own_nodes(body: List[ast.stmt]) -> Iterator[ast.AST]:
    """Every node of *body* that runs in its scope: what a nested definition or lambda holds is its own."""
    todo: List[ast.AST] = list(reversed(body))
    while todo:
        node = todo.pop()
        yield node
        if not isinstance(node, (*_Def, ast.Lambda)):
            todo.extend(reversed(list(ast.iter_child_nodes(node))))


def _outside(node: Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda]) -> Iterator[ast.AST]:
    """What of a definition runs where it stands: decorators, defaults, annotations, bases."""
    inside = node.body if isinstance(node.body, list) else [node.body]
    for child in ast.iter_child_nodes(node):
        if not any(child is part for part in inside):
            yield from ast.walk(child)


class _Reader:
    def __init__(self, name: str, package: bool) -> None:
        self._out = Module(name)
        self._package = package

    def module(self, tree: ast.Module, lines: int) -> Module:
        out, scope = self._out, _Scope(self._out.name, "module", {})
        out.symbols.append(Symbol(out.name, "module", 1, lines, _doc(tree)))
        self._bind(scope, tree.body)
        self._body(scope, tree.body)
        return out

    # -- which names stand for what ------------------------------------------

    def _bind(self, scope: _Scope, body: List[ast.stmt]) -> None:
        """Fill *scope*'s names. An import or definition wins over ``name = None`` beside it
        (``except ImportError``); any other value is not known."""
        for node in _own_nodes(body):
            if isinstance(node, _Def):
                scope.names[node.name] = f"{scope.name}.{node.name}"
            elif isinstance(node, (ast.Import, ast.ImportFrom)):
                self._imports(scope, node)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store) and node.id not in scope.names:
                scope.names[node.id] = None if scope.kind == "function" else f"{scope.name}.{node.id}"
                if scope.kind != "function":
                    self._out.symbols.append(Symbol(f"{scope.name}.{node.id}", "variable", node.lineno, node.lineno))

    def _imports(self, scope: _Scope, node: Union[ast.Import, ast.ImportFrom]) -> None:
        origin = self._origin(node) if isinstance(node, ast.ImportFrom) else ""
        for alias in node.names:
            target = f"{origin}.{alias.name}" if origin else alias.name
            self._refer(scope, origin if alias.name == "*" else target, IMPORTS, node)
            if alias.name == "*":
                continue
            bound = alias.asname or (alias.name if origin else alias.name.split(".")[0])
            scope.names[bound] = target if origin or alias.asname else bound
            if scope.kind == "module" and origin:
                self._out.aliases[f"{scope.name}.{bound}"] = target

    def _origin(self, node: ast.ImportFrom) -> str:
        """The module a ``from`` names, dots worked out from this file's own place."""
        if not node.level:
            return node.module or ""
        up = node.level - (1 if self._package else 0)
        parts = self._out.name.split(".")
        return ".".join([*parts[:len(parts) - up], *([node.module] if node.module else [])])

    # -- what is used --------------------------------------------------------

    def _body(self, scope: _Scope, body: List[ast.stmt]) -> None:
        for node in _own_nodes(body):
            if isinstance(node, (*_Def, ast.Lambda)):
                for part in _outside(node):
                    self._call(scope, part)
            if isinstance(node, ast.ClassDef):
                self._class(scope, node)
            elif isinstance(node, _Function):
                self._function(scope, node)
            elif isinstance(node, ast.Lambda):
                for part in ast.walk(node.body):
                    self._call(_Scope(scope.name, "function", dict.fromkeys(_arguments(node)), scope), part)
            else:
                self._call(scope, node)

    def _call(self, scope: _Scope, node: ast.AST) -> None:
        if isinstance(node, ast.Call):
            target = self._name(scope, node.func)
            if target is not None:
                self._refer(scope, target, CALLS, node)

    def _class(self, outer: _Scope, node: ast.ClassDef) -> None:
        scope = _Scope(f"{outer.name}.{node.name}", "class", {}, outer)
        self._out.symbols.append(Symbol(scope.name, "class", node.lineno, node.end_lineno or node.lineno, _doc(node)))
        for base in node.bases:
            plain = base.value if isinstance(base, ast.Subscript) else base     # Base[T] is Base
            target = self._name(outer, plain)
            if target is not None:
                scope.bases.append(target)
                self._refer(scope, target, INHERITS, node)
        self._bind(scope, node.body)
        self._body(scope, node.body)

    def _function(self, outer: _Scope, node: Union[ast.FunctionDef, ast.AsyncFunctionDef]) -> None:
        kind = "method" if outer.kind == "class" else "function"
        scope = _Scope(f"{outer.name}.{node.name}", "function", dict.fromkeys(_arguments(node)), outer)
        self._out.symbols.append(Symbol(scope.name, kind, node.lineno, node.end_lineno or node.lineno, _doc(node)))
        static = any(isinstance(d, ast.Name) and d.id == "staticmethod" for d in node.decorator_list)
        first = [a.arg for a in (*node.args.posonlyargs, *node.args.args)][:1]
        if kind == "method" and first and not static:
            scope.names[first[0]] = outer.name          # self, or cls
        self._bind(scope, node.body)
        self._body(scope, node.body)

    def _name(self, scope: _Scope, node: ast.AST) -> Optional[str]:
        """The full name *node* stands for; ``?.x`` for x of something unknown; None for a bare unknown."""
        if isinstance(node, ast.Name):
            return scope.find(node.id)
        if not isinstance(node, ast.Attribute):
            return None
        value = node.value
        if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "super":
            owner = scope.owner()
            known = owner.bases[0] if owner is not None and owner.bases else None
        else:
            known = self._name(scope, value)
        return f"{UNKNOWN if known is None or known.startswith(UNKNOWN) else known}.{node.attr}"

    def _refer(self, scope: _Scope, target: str, kind: str, node: Union[ast.expr, ast.stmt]) -> None:
        self._out.references.append(Reference(scope.name, target, kind, node.lineno))


def _arguments(node: Union[ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda]) -> List[str]:
    a = node.args
    return [x.arg for x in (*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg) if x is not None]


def _doc(node: Union[ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef]) -> str:
    return (ast.get_docstring(node) or "").split("\n", 1)[0].strip()
