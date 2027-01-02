"""What an instruction file (``CLAUDE.md``, ``AGENTS.md``) cites, and what is wrong with it.

An instruction file is read into every session, so a citation that no longer
holds misleads each one of them. On 2026-12-31 ``CLAUDE.md`` still linked its
design notes at the folder they had left, and named a line number that had
moved. This reads the citations out of the text and answers, for each, why it
does not hold:

* a repo-relative file or folder that git does not track;
* ``file.py::symbol`` where the file defines no such name (read from its AST);
* a design note under ``memory/``: they live in ``docs/memory_topics/``;
* a line number (``file.py:1234``): it is wrong after the next edit above it.

Not citations of this repository, and left alone: web addresses, absolute
paths (a container's or a VM's own), ``<placeholders>``, and files git is told
to ignore (what a running system writes). A bare data-file name
(``summary.json``) says what a file is called, not where one is. On a public
snapshot, a path its export policy left out is not judged: the source
repository has it, and judges it there.
"""
from __future__ import annotations

import ast
import re
import subprocess
from fnmatch import filter as named_like, fnmatchcase
from pathlib import Path, PurePosixPath
from typing import Dict, FrozenSet, Iterable, Iterator, List, NamedTuple, Set

from tests import derived_cache
from tests.support.ast_contract import parse_module

_CHARS = r"[\w./{},*<>&~$-]"
_FILE = re.compile(
    rf"(?P<path>{_CHARS}*\.(?:py|pyi|md|yaml|yml|sh|swift|toml|txt|ini|jsonl|json)\}}?)(?![\w/-])"
    r"(?:::(?P<symbol>[A-Za-z_][\w.]*)|:(?P<line>\d+))?"
)
#: A folder: after a backtick or first on its line, or with a slash inside ("w/ layered" is neither).
_FOLDER = re.compile(rf"(?:(?<=`)|^[ \t]*|(?<=[\s(])(?=[^\s/]+/[^\s/]))(?P<path>{_CHARS}*[\w}}]/)(?=[`\s),;:]|$)", re.M)
_BRACES = re.compile(r"\{([^{}]*)\}")
_DATA = (".json", ".jsonl")
_ELSEWHERE = ("/", "~", "$")
_NOTES = "memory/project_"
ABSENT = "no tracked file or folder has this path"


class Citation(NamedTuple):
    """One path the text names, with what it says about that path."""
    path: str
    symbol: str = ""
    line: str = ""


def expand(path: str) -> List[str]:
    """``a/{b,c}.py`` as ``a/b.py`` and ``a/c.py``."""
    found = _BRACES.search(path)
    if found is None:
        return [path]
    head, tail = path[:found.start()], path[found.end():]
    return [whole for part in found.group(1).split(",") for whole in expand(head + part + tail)]


def _is_ours(path: str) -> bool:
    placed = path.startswith(_ELSEWHERE) or "<" in path
    return not placed and ("/" in path or not path.endswith(_DATA))


def citations(text: str) -> Iterator[Citation]:
    """Every file and folder of this repository that *text* names."""
    for found in _FILE.finditer(text):
        for path in expand(found["path"]):
            if _is_ours(path):
                yield Citation(path, found["symbol"] or "", found["line"] or "")
    for found in _FOLDER.finditer(text):
        for path in expand(found["path"]):
            if _is_ours(path):
                yield Citation(path)


_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_BLOCKS = (ast.stmt, ast.excepthandler)


def _assigned(node: ast.AST) -> Iterator[str]:
    targets = node.targets if isinstance(node, ast.Assign) else [getattr(node, "target", None)]
    yield from (t.id for t in targets if isinstance(t, ast.Name))


def names(node: ast.AST, inside: str = "", local: bool = False) -> Iterator[str]:
    """Each function, class and constant under *node*, as ``Class.member``; never a function's locals."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (*_FUNCTIONS, ast.ClassDef)):
            yield inside + child.name
            yield from names(child, f"{inside}{child.name}.", isinstance(child, _FUNCTIONS))
        elif isinstance(child, _BLOCKS):
            if not local:
                yield from (inside + name for name in _assigned(child))
            yield from names(child, inside, local)


def symbols(path: Path) -> FrozenSet[str]:
    """:func:`names` of *path*, kept between sessions: the kernel's larger modules take 40 ms each to parse."""
    name = derived_cache.digest(__name__, str(path))
    key = [derived_cache.stamp(path), derived_cache.content(Path(__file__))]
    kept = derived_cache.load(name, key)
    if kept is None:
        kept = sorted(set(names(parse_module(path))))
        derived_cache.store(name, key, kept)
    return frozenset(kept)


def ignored(root: Path, paths: Iterable[str]) -> Set[str]:
    """Those of *paths* git is told to ignore: written by a running system, never tracked."""
    asked = "\0".join(sorted(set(paths)))
    if not asked:
        return set()
    out = subprocess.run(["git", "-C", str(root), "check-ignore", "--no-index", "-z", "--stdin"],
                         input=asked, capture_output=True, text=True)
    if out.returncode not in (0, 1):                   # 1: none of them is ignored
        raise RuntimeError(f"git check-ignore failed: {out.stderr.strip()}")
    return {p for p in out.stdout.split("\0") if p}


def _by_name(paths: Iterable[str]) -> Dict[str, List[str]]:
    named: Dict[str, List[str]] = {}
    for path in paths:
        named.setdefault(path.split("/")[-1], []).append(path)
    return named


class Tree:
    """The tracked files of one checkout, asked by the short names the text uses."""

    def __init__(self, root: Path, tracked: Iterable[str], held_back: Iterable[str] = ()) -> None:
        self.root = root
        self.held_back = tuple(held_back)
        self._files = _by_name(tracked)
        parents = {parent.as_posix() for held in {f.rsplit("/", 1)[0] for held in self._files.values()
                                                  for f in held if "/" in f}
                   for parent in (PurePosixPath(held), *PurePosixPath(held).parents)}
        self._folders = _by_name(parents)

    def matching(self, path: str) -> List[str]:
        """The tracked files, or folders, *path* names: whole, or by the end of their path."""
        named = self._folders if path.endswith("/") else self._files
        path = "/" + path.removesuffix("/")
        name = path.split("/")[-1]
        if "*" not in path:
            return [f for f in named.get(name, ()) if ("/" + f).endswith(path)]
        return [f for n in named_like(named, name) for f in named[n] if fnmatchcase("/" + f, "*" + path)]

    def defines(self, files: Iterable[str], symbol: str) -> bool:
        wanted = "." + symbol.removesuffix(".")
        return any(("." + name).endswith(wanted)
                   for f in files if f.endswith(".py") for name in symbols(self.root / f))

    def fault(self, cited: Citation) -> str:
        """Why *cited* does not hold; empty when it does."""
        if cited.line:
            return "a line number, wrong after the next edit above it: name the symbol"
        if cited.path.startswith(_NOTES):
            return "design notes live in docs/memory_topics/"
        files = self.matching(cited.path)
        if not files:
            if any(fnmatchcase(cited.path, glob) for glob in self.held_back):
                return ""
            return ABSENT
        if cited.symbol and not self.defines(files, cited.symbol):
            return "the file defines no such name"
        return ""


def _as_written(cited: Citation) -> str:
    return cited.path + (f"::{cited.symbol}" if cited.symbol else "") + (f":{cited.line}" if cited.line else "")


def faults(tree: Tree, text: str) -> List[str]:
    """Each citation in *text* that does not hold, and why."""
    found = {c: tree.fault(c) for c in dict.fromkeys(citations(text))}
    runtime = ignored(tree.root, [c.path for c, why in found.items() if why == ABSENT])
    return [f"{_as_written(c)} -- {why}" for c, why in found.items() if why and c.path not in runtime]
