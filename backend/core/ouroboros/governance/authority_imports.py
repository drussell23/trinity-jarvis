"""Two checks that keep the owner authority (Item 6) from being weakened by
code outside it. The ratchet test ``tests/governance/test_owner_authority_zone.py``
runs both over the repository before any commit, promotion or pull request.

1. :func:`closure_violations`: a module under a ``closed_imports`` glob of the
   protected-zones manifest may import only the standard library, installed
   packages and protected repository modules, and so may every repository
   module it reaches. A protected leaf that imported an open helper could be
   weakened by editing the helper, which no path-only zone would notice.
   Parent packages a module's import runs (``backend/__init__.py``) are not
   followed: every module of the repository runs them.
2. :func:`override_sites`: no open module rebinds, deletes, ``setattr()``\\ s or
   patches an attribute of a protected module. Inside one Python process any
   module can replace another's function at run time; a zone that only knows
   paths cannot see that. Tests are exempt (they patch to test).

Both read source with :mod:`ast`; nothing is imported or run. Python 3.9+.
"""
from __future__ import annotations

import ast
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

#: Calls that change an attribute of their first argument.
_SETTERS = frozenset({"setattr", "delattr"})
#: ``mock.patch`` and its kin: the first argument names the target as a string.
_PATCHERS = frozenset({"patch", "setattr", "delattr", "setitem"})


def module_name(rel_path: str) -> Optional[str]:
    """``backend/core/x.py`` -> ``backend.core.x``; a package's ``__init__.py``
    -> the package. None for anything that is not a ``.py`` file."""
    parts = Path(rel_path).parts
    if not parts or not parts[-1].endswith(".py"):
        return None
    names = list(parts[:-1]) if parts[-1] == "__init__.py" else [*parts[:-1], parts[-1][:-3]]
    return ".".join(names) or None


def local_file(name: str, root: Path) -> Optional[str]:
    """The repository file the dotted *name* is, if it is one (module or package)."""
    base = Path(*name.split("."))
    for candidate in (base.with_suffix(".py"), base / "__init__.py"):
        if (root / candidate).is_file():
            return candidate.as_posix()
    return None


def _from_base(node: ast.ImportFrom, package: str) -> str:
    if not node.level:
        return node.module or ""
    parts = package.split(".") if package else []
    parts = parts[: len(parts) - (node.level - 1)] if node.level > 1 else parts
    return ".".join([*parts, node.module] if node.module else parts)


def imported_names(tree: ast.AST, package: str) -> Set[str]:
    """Every dotted name an import in *tree* may load: ``import a.b`` gives
    ``a.b``; ``from a import b`` gives ``a`` and ``a.b`` (``b`` may be a module)."""
    out: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _from_base(node, package)
            out.add(base)
            out.update(f"{base}.{alias.name}" for alias in node.names if alias.name != "*")
    return {name for name in out if name}


def _package_of(rel_path: str) -> str:
    name = module_name(rel_path) or ""
    return name if rel_path.endswith("__init__.py") else name.rpartition(".")[0]


def _parse(root: Path, rel_path: str) -> Optional[ast.AST]:
    try:
        return ast.parse((root / rel_path).read_text(encoding="utf-8"), filename=rel_path)
    except (OSError, SyntaxError, ValueError):
        return None


def _ancestor_inits(rel_path: str) -> Set[str]:
    """The ``__init__.py`` of every package above *rel_path*: Python runs them
    before the module itself, so importing one of them adds nothing."""
    parents = Path(rel_path).parents
    return {(parent / "__init__.py").as_posix() for parent in parents if parent.parts}


def local_imports(root: Path, rel_path: str) -> Set[str]:
    """The repository files *rel_path* imports directly, less its own parent
    packages. A file that cannot be read or parsed imports itself, so the
    caller sees it as unknowable."""
    tree = _parse(root, rel_path)
    if tree is None:
        return {rel_path}
    found = (local_file(name, root) for name in imported_names(tree, _package_of(rel_path)))
    return {f for f in found if f and f != rel_path} - _ancestor_inits(rel_path)


def closure_violations(root: Path, closed: Iterable[str],
                       protected: Callable[[str], bool]) -> List[Tuple[str, str]]:
    """``(closed file, open file it reaches)`` for every open repository file
    a closed file reaches through imports. Empty when the closure holds."""
    out: List[Tuple[str, str]] = []
    for start in sorted(set(closed)):
        seen: Set[str] = set()
        todo = [start]
        while todo:
            current = todo.pop()
            if current in seen:
                continue
            seen.add(current)
            unreadable = _parse(root, current) is None
            if unreadable or not protected(current):
                out.append((start, current))
                continue
            todo.extend(local_imports(root, current) - seen)
    return out


def _looked_up(node: ast.AST, targets: Set[str]) -> str:
    """A protected module reached by name at run time:
    ``importlib.import_module("a.b")`` or ``sys.modules["a.b"]``."""
    key: Optional[ast.AST] = None
    if isinstance(node, ast.Call) and _dotted(node.func).rpartition(".")[2] == "import_module" and node.args:
        key = node.args[0]
    elif isinstance(node, ast.Subscript) and _dotted(node.value).endswith("modules"):
        key = node.slice
    if isinstance(key, ast.Constant) and isinstance(key.value, str) and key.value in targets:
        return key.value
    return ""


def _bound_modules(nodes: List[ast.AST], package: str, targets: Set[str]) -> Dict[str, str]:
    """Local names bound to a protected module by an import, or by a run-time
    lookup assigned to a name, among *nodes*."""
    names: Dict[str, str] = {}
    for node in nodes:
        if isinstance(node, ast.Assign) and _looked_up(node.value, targets):
            names.update({t.id: _looked_up(node.value, targets) for t in node.targets if isinstance(t, ast.Name)})
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name in targets:
                    names[alias.asname or alias.name] = alias.name
        elif isinstance(node, ast.ImportFrom):
            base = _from_base(node, package)
            for alias in node.names:
                full = f"{base}.{alias.name}"
                if full in targets:
                    names[alias.asname or alias.name] = full
    return names


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = _dotted(node.value)
        return f"{inner}.{node.attr}" if inner else ""
    return ""


def _owner(node: ast.AST, bound: Dict[str, str], targets: Set[str]) -> str:
    """The protected module an expression names, through a bound name or in full."""
    dotted = _dotted(node)
    if dotted in bound:
        return bound[dotted]
    return dotted if dotted in targets else _looked_up(node, targets)


def _changed_targets(node: ast.AST) -> List[ast.AST]:
    if isinstance(node, ast.Assign):
        return list(node.targets)
    if isinstance(node, (ast.AugAssign, ast.AnnAssign)):
        return [node.target]
    if isinstance(node, ast.Delete):
        return list(node.targets)
    return []


def _string_target(call: ast.Call, targets: Set[str]) -> str:
    """A protected module a ``patch("a.b.c.attr")``-style call names as text."""
    if not call.args or not isinstance(call.args[0], ast.Constant) or not isinstance(call.args[0].value, str):
        return ""
    text = call.args[0].value
    hits = [t for t in targets if text.startswith(t + ".")]
    return max(hits, key=len) if hits else ""


def _call_site(call: ast.Call, bound: Dict[str, str], targets: Set[str]) -> str:
    func = call.func
    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
    if name in _SETTERS and call.args:
        hit = _owner(call.args[0], bound, targets)
        if hit:
            return f"{name}() on {hit}"
    if name in _PATCHERS or name == "object":
        hit = _string_target(call, targets) or (_owner(call.args[0], bound, targets) if call.args else "")
        if hit:
            return f"{name}() of {hit}"
    return ""


def overrides_in(tree: ast.AST, package: str, targets: Set[str]) -> List[Tuple[int, str]]:
    """``(line, what)`` for each change *tree* makes to a protected module's attributes."""
    nodes = list(ast.walk(tree))
    bound = _bound_modules(nodes, package, targets)
    out: List[Tuple[int, str]] = []
    for node in nodes:
        for target in _changed_targets(node):
            if isinstance(target, ast.Attribute):
                hit = _owner(target.value, bound, targets)
                if hit:
                    out.append((node.lineno, f"{target.attr} of {hit} changed"))
        if isinstance(node, ast.Call):
            what = _call_site(node, bound, targets)
            if what:
                out.append((node.lineno, what))
    return out


def _may_name(root: Path, rel_path: str, targets: Set[str]) -> bool:
    """Whether *rel_path* could bind or name a protected module. Binding one
    takes its dotted name, or its own name with its package's dotted name
    (``from pkg import mod``) or with a relative import from inside that
    package; a patch takes its dotted
    name as text. A file with none of these need not be parsed. A file that
    cannot be read is checked (and reported)."""
    try:
        text = (root / rel_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True
    own = _package_of(rel_path)
    for target in targets:
        parent, _, leaf = target.rpartition(".")
        if target in text:
            return True
        if leaf not in text:
            continue
        if parent and (parent in text or ((own == parent or own.startswith(parent + ".")) and "from ." in text)):
            return True
    return False


def override_sites(root: Path, files: Iterable[str], targets: Set[str]) -> List[Tuple[str, int, str]]:
    """``(file, line, what)`` for every change an open file makes to a protected
    module's attributes. *files* are the open, non-test files to read; a file
    that cannot be parsed is reported, never skipped."""
    out: List[Tuple[str, int, str]] = []
    for rel_path in sorted(set(files)):
        if not _may_name(root, rel_path, targets):
            continue
        tree = _parse(root, rel_path)
        if tree is None:
            out.append((rel_path, 0, "cannot be parsed, so cannot be checked"))
            continue
        out.extend((rel_path, line, what) for line, what in overrides_in(tree, _package_of(rel_path), targets))
    return out
