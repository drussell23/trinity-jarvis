"""What is used, from every entry point: the map deletions are judged by.

Roots are discovered, never listed:

* launcher -- a .py file or ``-m module`` started from a shell script,
  workflow, Makefile, Dockerfile, plist or Swift source (the kernel itself
  is found this way: ``scripts/run_supervisor.sh`` execs it);
* console  -- ``[project.scripts]`` in pyproject.toml;
* manual   -- a module with an ``if __name__ == "__main__":`` block.

The graph is generous on purpose: an edge is any import (lazy ones too),
any string literal naming a known module (importlib, registries that pass
classes by dotted name), and any string naming a repo .py path. Strongly
connected components (Tarjan) condense it to a DAG, and root kinds flow
down that DAG in one pass, so a mutually-importing island that no root
reaches stays unreached however tightly it references itself.

Classes, strongest first: R imported at runtime (``-X importtime`` logs or
the sitecustomize import audit), L reached from a launcher or console
script, M reached only from a hand-run ``__main__`` module, U nothing, T test.

    python3 -m tools.dead_code.reach map   --out map.tsv [--runtime LOG_OR_DIR ...]
    python3 -m tools.dead_code.reach guard --base origin/main

``guard`` classifies every .py file the working tree deleted relative to
``--base``, on the base tree, and fails if a launcher, console script or
runtime log still reaches one.
"""
from __future__ import annotations

import argparse
import ast
import configparser
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, Iterator, List, Optional, Set, Tuple

try:
    import tomllib
except ImportError:  # pragma: no cover - the venv is 3.11
    tomllib = None

REPO = Path(__file__).resolve().parents[2]
RANK = {"R": 0, "L": 1, "M": 2, "U": 3}
LAUNCHER_SUFFIXES = (".sh", ".bash", ".zsh", ".command", ".yml", ".yaml",
                     ".plist", ".swift")
LAUNCHER_NAMES = ("Makefile", "Dockerfile", "Procfile")
_COMMENT = ("#", "//", "/*", "*", "<!--")
_PY_WORD = re.compile(r"python[0-9.]*\b|\$\{?[A-Z_]*PY[A-Z_]*\b|\bexec\b", re.I)
_DASH_M = re.compile(r"-m['\"]?\s*,?\s*['\"]?\s*([A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)+)")
_PY_PATH = re.compile(r"(?<![\w.-])(/?(?:[\w.-]+/)*[\w.-]+\.py)\b")
_DOTTED = re.compile(r"^[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)+$")
_IMPORTTIME = re.compile(r"import time:\s+\d+\s+\|\s+\d+\s+\|\s+(\S+)\s*$")


def is_test(rel: str) -> bool:
    parts = rel.split("/")
    name = parts[-1]
    return ("tests" in parts[:-1] or name.startswith("test_")
            or name.endswith("_test.py") or name == "conftest.py")


def sys_path_roots(repo: Path) -> Tuple[str, ...]:
    """The import roots, as pytest.ini declares them ('.' -> '')."""
    cfg = configparser.ConfigParser()
    cfg.read(repo / "pytest.ini")
    raw = cfg.get("pytest", "pythonpath", fallback=".").split()
    return tuple("" if r in (".", "./") else r.strip("/") for r in raw) or ("",)


@dataclass
class Index:
    files: List[str]
    roots: Tuple[str, ...]
    mod2file: Dict[str, str] = field(default_factory=dict)
    file2mods: Dict[str, List[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for rel in self.files:
            mods = module_names(rel, self.roots)
            self.file2mods[rel] = mods
            for m in mods:
                self.mod2file.setdefault(m, rel)

    def resolve(self, name: str) -> List[str]:
        """The module's file plus every package __init__ on the way."""
        parts = name.split(".")
        hits = (self.mod2file.get(".".join(parts[:i]))
                for i in range(1, len(parts) + 1))
        return [h for h in hits if h]


def module_names(rel: str, roots: Iterable[str]) -> List[str]:
    out = []
    for root in roots:
        if root and not rel.startswith(root + "/"):
            continue
        parts = (rel[len(root) + 1:] if root else rel)[:-3].split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if parts and all(p.isidentifier() for p in parts):
            out.append(".".join(parts))
    return out


def _package(index: Index, rel: str) -> Optional[str]:
    mods = index.file2mods.get(rel)
    if not mods:
        return None
    return mods[0] if rel.endswith("__init__.py") else mods[0].rpartition(".")[0]


def _from_base(index: Index, rel: str, node: ast.ImportFrom) -> Optional[str]:
    if not node.level:
        return node.module or ""
    pkg = _package(index, rel)
    if pkg is None:
        return None
    up = pkg.split(".")
    up = up[: len(up) - (node.level - 1)] if node.level > 1 else up
    return ".".join([p for p in up if p] + ([node.module] if node.module else []))


def _string_edges(index: Index, s: str, fileset: Set[str]) -> Set[str]:
    out: Set[str] = set()
    if len(s) > 300:
        return out
    head = s.split(":")[0].strip()
    if _DOTTED.match(head):
        out.update(index.resolve(head))
    for p in _PY_PATH.findall(s):
        for tail in path_tails(p):
            out.update(c for r in index.roots
                       for c in [f"{r}/{tail}" if r else tail] if c in fileset)
    return out


def path_tails(p: str) -> List[str]:
    """The path as written, then (for an absolute or container path such as
    /app/scripts/x.py) every shorter tail that still names a directory."""
    parts = [q for q in p.lstrip("./").split("/") if q]
    if not p.startswith("/"):
        return ["/".join(parts)]
    return ["/".join(parts[i:]) for i in range(len(parts) - 1)]


def edges_of(index: Index, rel: str, src: bytes, fileset: Set[str]) -> Set[str]:
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return set()
    out: Set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                out.update(index.resolve(a.name))
        elif isinstance(node, ast.ImportFrom):
            base = _from_base(index, rel, node)
            if base is not None:  # resolve() of base.name holds base's own chain
                out.update(f for a in node.names
                           for f in index.resolve(f"{base}.{a.name}" if base else a.name))
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            out |= _string_edges(index, node.value, fileset)
    out.discard(rel)
    return out


def has_main_block(src: bytes) -> bool:
    try:
        tree = ast.parse(src)
    except (SyntaxError, ValueError):
        return False
    for node in tree.body:
        test = getattr(node, "test", None)
        if (isinstance(node, ast.If) and isinstance(test, ast.Compare)
                and isinstance(test.left, ast.Name) and test.left.id == "__name__"
                and any(isinstance(c, ast.Constant) and c.value == "__main__"
                        for c in test.comparators)):
            return True
    return False


def tarjan_scc(graph: Dict[str, Set[str]]) -> List[List[str]]:
    """Strongly connected components, iteratively (no recursion limit).

    Components come out in reverse topological order: every component
    appears before any component that has an edge into it."""
    index: Dict[str, int] = {}
    low: Dict[str, int] = {}
    on_stack: Set[str] = set()
    stack: List[str] = []
    sccs: List[List[str]] = []
    for start in graph:
        if start in index:
            continue
        work = [(start, iter(sorted(graph[start])))]
        _visit(start, index, low, stack, on_stack)
        while work:
            v, it = work[-1]
            w = next(it, None)
            if w is None:
                work.pop()
                _finish(v, work, low, index, stack, on_stack, sccs)
            elif w not in index:
                _visit(w, index, low, stack, on_stack)
                work.append((w, iter(sorted(graph.get(w, ())))))
            elif w in on_stack:
                low[v] = min(low[v], index[w])
    return sccs


def _visit(v, index, low, stack, on_stack) -> None:
    index[v] = low[v] = len(index)
    stack.append(v)
    on_stack.add(v)


def _finish(v, work, low, index, stack, on_stack, sccs) -> None:
    if work:
        parent = work[-1][0]
        low[parent] = min(low[parent], low[v])
    if low[v] != index[v]:
        return
    comp = []
    while True:
        w = stack.pop()
        on_stack.discard(w)
        comp.append(w)
        if w == v:
            break
    sccs.append(sorted(comp))


def propagate(graph: Dict[str, Set[str]], roots: Dict[str, Set[str]]) -> Dict[str, Set[str]]:
    """Root labels each node is reached by, flowed down the SCC DAG once."""
    sccs = tarjan_scc(graph)
    comp_of = {v: i for i, c in enumerate(sccs) for v in c}
    labels: List[Set[str]] = [set() for _ in sccs]
    for i in range(len(sccs) - 1, -1, -1):  # topological: sources first
        for v in sccs[i]:
            labels[i] |= roots.get(v, set())
        for v in sccs[i]:
            for w in graph.get(v, ()):
                if comp_of[w] != i:
                    labels[comp_of[w]] |= labels[i]
    return {v: labels[comp_of[v]] for v in graph}


def _code_lines(text: str) -> Iterator[str]:
    for line in text.splitlines():
        if not line.strip().startswith(_COMMENT):
            yield line


def launcher_files(files: Iterable[str]) -> List[str]:
    return [f for f in files
            if f.endswith(LAUNCHER_SUFFIXES) or Path(f).name in LAUNCHER_NAMES]


def launcher_roots(repo: Path, files: Iterable[str], index: Index,
                   fileset: Set[str]) -> Dict[str, Set[str]]:
    """file -> {"launcher:<source>"} for every .py a launcher starts."""
    roots: Dict[str, Set[str]] = defaultdict(set)
    for src in launcher_files(files):
        for line in _code_lines((repo / src).read_text(errors="ignore")):
            for m in _DASH_M.findall(line):
                for f in index.resolve(m)[-1:]:
                    roots[f].add(f"launcher:{src}")
            if not _PY_WORD.search(line) and not src.endswith((".plist", ".swift")):
                continue
            for f in _string_edges(index, line, fileset):
                roots[f].add(f"launcher:{src}")
    return roots


def console_roots(repo: Path, index: Index) -> Dict[str, Set[str]]:
    path = repo / "pyproject.toml"
    if tomllib is None or not path.exists():
        return {}
    scripts = tomllib.loads(path.read_text()).get("project", {}).get("scripts", {})
    roots: Dict[str, Set[str]] = defaultdict(set)
    for name, target in scripts.items():
        for f in index.resolve(target.split(":")[0])[-1:]:
            roots[f].add(f"console:{name}")
    return roots


def runtime_modules(sources: Iterable[Path]) -> Set[str]:
    """Modules seen imported: -X importtime logs, or an import-audit folder
    (``<pid>.imports`` files from tools/dead_code/import_audit.py)."""
    mods: Set[str] = set()
    for src in sources:
        for p in (sorted(src.glob("*.imports")) if src.is_dir() else [src]):
            mods |= _modules_in(p)
    return mods


def _modules_in(path: Path) -> Set[str]:
    lines = path.read_text(errors="ignore").splitlines()
    if path.suffix == ".imports":
        return {l.strip() for l in lines[1:] if l.strip()}  # line 1: JSON header
    return {m.group(1) for m in map(_IMPORTTIME.search, lines) if m}


@dataclass
class ReachMap:
    graph: Dict[str, Set[str]]
    labels: Dict[str, Set[str]]
    runtime: Set[str]
    _rev: Dict[str, Set[str]] = field(default_factory=dict, repr=False)

    def klass(self, rel: str) -> str:
        if is_test(rel):
            return "T"
        if rel in self.runtime:
            return "R"
        kinds = {lab.split(":")[0] for lab in self.labels.get(rel, ())}
        if kinds & {"launcher", "console"}:
            return "L"
        return "M" if "manual" in kinds else "U"

    def referrers(self, rel: str) -> List[str]:
        if not self._rev:
            for v, ws in self.graph.items():
                for w in ws:
                    self._rev.setdefault(w, set()).add(v)
        return sorted(self._rev.get(rel, ()))


def build(repo: Path, files: List[str], runtime_sources: Iterable[Path] = ()) -> ReachMap:
    py = [f for f in files if f.endswith(".py")]
    index = Index(py, sys_path_roots(repo))
    fileset = set(py)
    graph = {f: edges_of(index, f, (repo / f).read_bytes(), fileset) for f in py}
    roots: Dict[str, Set[str]] = defaultdict(set)
    for part in (launcher_roots(repo, files, index, fileset), console_roots(repo, index)):
        for f, labs in part.items():
            roots[f] |= labs
    for f in py:
        if not is_test(f) and has_main_block((repo / f).read_bytes()):
            roots[f].add("manual:__main__")
    runtime = {index.mod2file[m] for m in runtime_modules(runtime_sources)
               if m in index.mod2file}
    return ReachMap(graph, propagate(graph, roots), runtime)


def islands(rmap: ReachMap, members: Set[str]) -> List[List[str]]:
    """Weakly connected groups among members: one deletion unit each."""
    adj: Dict[str, Set[str]] = defaultdict(set)
    for v in members:
        for w in rmap.graph.get(v, ()):
            if w in members:
                adj[v].add(w)
                adj[w].add(v)
    seen: Set[str] = set()
    out = []
    for v in sorted(members):
        if v in seen:
            continue
        comp, todo = [], [v]
        seen.add(v)
        while todo:
            x = todo.pop()
            comp.append(x)
            fresh = adj[x] - seen
            seen |= fresh
            todo.extend(fresh)
        out.append(sorted(comp))
    return out


def tracked(repo: Path, ref: Optional[str] = None) -> List[str]:
    cmd = ["git", "-C", str(repo), "ls-files", "-z"]
    if ref:
        cmd = ["git", "-C", str(repo), "ls-tree", "-r", "-z", "--name-only", ref]
    out = subprocess.run(cmd, capture_output=True, check=True).stdout.decode()
    return [p for p in out.split("\0") if p]


def deleted_since(repo: Path, base: str) -> List[str]:
    out = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-only", "--diff-filter=D", "-z", base],
        capture_output=True, check=True).stdout.decode()
    return sorted(p for p in out.split("\0") if p.endswith(".py"))


def export_tree(repo: Path, ref: str, dest: Path) -> None:
    arch = subprocess.run(["git", "-C", str(repo), "archive", "--format=tar", ref],
                          capture_output=True, check=True).stdout
    with tempfile.TemporaryFile() as fh:
        fh.write(arch)
        fh.seek(0)
        with tarfile.open(fileobj=fh) as tar:
            tar.extractall(dest, filter="data")


def guard(repo: Path, base: str, runtime_sources: Iterable[Path]) -> int:
    gone = deleted_since(repo, base)
    if not gone:
        print("no .py file deleted since", base)
        return 0
    with tempfile.TemporaryDirectory() as tmp:
        export_tree(repo, base, Path(tmp))
        rmap = build(Path(tmp), tracked(repo, base), runtime_sources)
    bad = [f for f in gone if rmap.klass(f) in ("R", "L")]
    for f in gone:
        labs = ", ".join(sorted(rmap.labels.get(f, ()))[:3]) or "-"
        print(f"{rmap.klass(f)}  {f}  roots: {labs}")
    if bad:
        print(f"STOP: {len(bad)} deleted file(s) are still reached on {base}.")
    return 1 if bad else 0


def write_map(rmap: ReachMap, repo: Path, out: Path) -> Dict[str, int]:
    counts: Dict[str, int] = defaultdict(int)
    with out.open("w") as fh:
        fh.write("class\tlines\tpath\troots\treferrers\n")
        for f in sorted(rmap.graph, key=lambda f: (RANK.get(rmap.klass(f), 9), f)):
            k = rmap.klass(f)
            counts[k] += 1
            lines = (repo / f).read_bytes().count(b"\n")
            labs = ",".join(sorted(rmap.labels.get(f, ()))[:3])
            fh.write(f"{k}\t{lines}\t{f}\t{labs}\t{len(rmap.referrers(f))}\n")
    return dict(counts)


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    ap.add_argument("command", choices=("map", "guard"))
    ap.add_argument("--repo", type=Path, default=REPO)
    ap.add_argument("--runtime", type=Path, nargs="*", default=[],
                    help="-X importtime logs or import-audit directories")
    ap.add_argument("--out", type=Path, default=Path("reach_map.tsv"))
    ap.add_argument("--base", default="origin/main")
    args = ap.parse_args(argv)
    repo = args.repo.resolve()
    if args.command == "guard":
        return guard(repo, args.base, args.runtime)
    counts = write_map(build(repo, tracked(repo), args.runtime), repo, args.out)
    print(json.dumps(counts, sort_keys=True), "->", args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
