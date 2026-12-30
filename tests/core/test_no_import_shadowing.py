"""A function-local ``import x`` makes ``x`` local to the WHOLE function, so a
use of ``x`` above it -- meant for the module's own ``import x`` -- raises
UnboundLocalError on every path that reaches the use first.

Found live 2026-11-16: ``workspace_pattern_learner._detect_workflow_patterns``
crashed each time a known workflow repeated (``time``). The same shape was in
``unified_command_processor._execute_command_internal`` (``os``, the
surveillance timeout), ``wav2vec_engine._bytes_to_audio_array`` (``io``, the
librosa path) and the since-deleted ``jarvis_agent_voice._get_unix_timezone`` (``os``) -- and ``sys`` in the
first, read before an ``import sys`` 300 lines below it, on the very path the
surveillance router took.

The guard: no first-party function reads a name before a local import of it,
unless the function already bound it (a parameter, an assignment) -- the
``if sd is None: import sounddevice as sd`` idiom is a binding, not a shadow.
"""
from __future__ import annotations

import ast
import os
import subprocess
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Dict, Iterator, List

REPO = Path(__file__).resolve().parents[2]
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)


_Function = (ast.FunctionDef, ast.AsyncFunctionDef)


def _own_nodes(fn: "ast.FunctionDef | ast.AsyncFunctionDef") -> Iterator[ast.AST]:
    """The nodes of *fn*'s BODY scope: its signature (annotations, defaults)
    and decorators are evaluated in the enclosing scope, and nested functions
    and classes are scopes of their own."""
    stack: List[ast.AST] = list(fn.body)
    while stack:
        node = stack.pop()
        if isinstance(node, _SCOPES):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _bindings(fn: "ast.FunctionDef | ast.AsyncFunctionDef", nodes: List[ast.AST]) -> Dict[str, int]:
    """Earliest line each name is bound in *fn* other than by import."""
    first: Dict[str, int] = {}
    args = fn.args
    for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
        if a is not None:
            first[a.arg] = fn.lineno
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            first[node.id] = min(first.get(node.id, node.lineno), node.lineno)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            first[node.name] = min(first.get(node.name, node.lineno), node.lineno)
    return first


def shadowed_uses(source: str, path: str = "<src>") -> List[str]:
    """``path:line: name`` for each read of a name before its local import."""
    found: List[str] = []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, _Function):
            continue
        nodes = list(_own_nodes(fn))
        if any(isinstance(n, (ast.Global, ast.Nonlocal)) for n in nodes):
            continue
        imported: Dict[str, int] = {}
        for n in nodes:
            if isinstance(n, (ast.Import, ast.ImportFrom)):
                for alias in n.names:
                    name = (alias.asname or alias.name).split(".")[0]
                    imported[name] = min(imported.get(name, n.lineno), n.lineno)
        if not imported:
            continue
        bound = _bindings(fn, nodes)
        for n in nodes:
            if (isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and n.id in imported
                    and n.lineno < imported[n.id] and bound.get(n.id, n.lineno + 1) > n.lineno):
                found.append(f"{path}:{n.lineno}: '{n.id}' read before its local import "
                             f"(line {imported[n.id]}) in {fn.name}()")
                imported.pop(n.id)                      # each name once, every name reported
    return found


def _first_party_sources() -> List[Path]:
    """Tracked backend modules and the top-level entry points (the supervisor)."""
    out = subprocess.run(["git", "ls-files", "-z", "--", "backend/*.py", ":(glob)*.py"], cwd=REPO,
                         capture_output=True, check=True).stdout.decode()
    return sorted({REPO / p for p in out.split("\0") if p})


def test_the_detector_finds_the_shadow_and_spares_the_idioms():
    shadow = "import time\ndef f(x):\n    if x:\n        return time.time()\n    import time\n    return time.time()\n"
    assert shadow_hits(shadow) == 1
    idioms = (
        "def f(sd=None):\n    if sd is None:\n        import sounddevice as sd\n    return sd\n",
        "def f():\n    sd = None\n    if sd is None:\n        import sounddevice as sd\n    return sd\n",
        "def f():\n    import os\n    return os.sep\n",
        "def f():\n    global os\n    os.sep\n    import os\n",
        "def f():\n    def g():\n        return os.sep\n    import os\n    return g\n",
    )
    assert [shadow_hits(s) for s in idioms] == [0] * len(idioms)


def shadow_hits(source: str) -> int:
    return len(shadowed_uses(source))


def _scan(path: Path) -> List[str]:
    try:
        return shadowed_uses(path.read_text(errors="replace"), str(path.relative_to(REPO)))
    except (OSError, SyntaxError, ValueError):
        return []


def test_no_first_party_function_reads_a_name_before_importing_it_locally():
    # Parsing every module is the cost; the files are independent, so they
    # are spread over the cores the machine has (os.cpu_count()).
    with ProcessPoolExecutor(max_workers=os.cpu_count() or 1) as pool:
        hits = [hit for found in pool.map(_scan, _first_party_sources(), chunksize=16) for hit in found]
    assert not hits, "UnboundLocalError waiting to happen:\n" + "\n".join(hits)
