"""The legacy launchers are gone, and nothing brings them back.

``start_system.py`` and ``_deprecated_start_system.py`` were 23,000-line copies
of the startup that ``unified_supervisor.py`` replaced. Importing one ran its
startup (it deleted every ``__pycache__`` under ``backend/``, evicted backend
modules from ``sys.modules`` and could re-exec or exit), and launchers,
Dockerfiles and CI each ran or copied it. Both are deleted
(2026-11-20); ``unified_supervisor.py`` is the one entry point.

So this holds three things over every tracked file:

- neither file exists again;
- no Python imports either (AST: ``import``, ``from ... import``,
  ``importlib.import_module``), so a comment is not an import;
- nothing runs, copies or packages either: a shell, Dockerfile, workflow,
  batch or Python string that invokes ``python start_system.py``,
  ``./start_system.py``, ``exec ... start_system.py`` or
  ``COPY ... start_system.py``. Naming the old process (a cleanup that
  recognises a stale ``start_system.py`` in a command line) is not an
  invocation and is allowed; prose under ``docs/`` and Markdown is history.
"""
from __future__ import annotations

import ast
import re
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
LEGACY = {"start_system", "_deprecated_start_system"}
LEGACY_FILES = tuple(f"{name}.py" for name in sorted(LEGACY))

#: An invocation: an interpreter, a ./ path, exec/nohup, or a copy into an
#: image or package, immediately followed (after options) by a legacy file.
#: Within one line only ([ \t], never \s): a `cp` or `python` on one line
#: says nothing about a name on another.
_INVOKES = re.compile(
    r"(?:\bpython[0-9.]*\b(?:[ \t]+-{1,2}[A-Za-z][\w-]*)*[ \t]+|\./|\bexec[ \t]+|\bnohup[ \t]+"
    r"|^[ \t]*COPY[ \t]+(?:[^\s]+[ \t]+)*|\bcp[ \t]+(?:[^\s]+[ \t]+)*)"
    r"(?:[^\s]*/)?_?(?:deprecated_)?start_system\.py\b",
    re.MULTILINE)
#: ["python", "start_system.py"] -- an argv list that runs it.
_ARGV = re.compile(r"""["']python[0-9.]*["'][ \t]*,[ \t]*["'](?:[^\s]*/)?_?(?:deprecated_)?start_system\.py["']""")


def _tracked() -> list:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=REPO, capture_output=True, check=True).stdout
    return [p for p in out.decode("utf-8", "replace").split("\0") if p]


def _in_history(rel: str) -> bool:
    return rel.startswith(("docs/", "wiki/")) or rel.endswith(".md")


def _imports_legacy(path: Path) -> list:
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (SyntaxError, UnicodeDecodeError):
        return []
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] in LEGACY:
            found.append(node.lineno)
        elif isinstance(node, ast.Import) and any(a.name.split(".")[0] in LEGACY for a in node.names):
            found.append(node.lineno)
        elif (isinstance(node, ast.Call) and getattr(node.func, "attr", getattr(node.func, "id", "")) == "import_module"
              and node.args and isinstance(node.args[0], ast.Constant) and node.args[0].value in LEGACY):
            found.append(node.lineno)
    return found


def invocations(text: str) -> list:
    """Line numbers where *text* runs, copies or packages a legacy launcher."""
    lines = {text.count("\n", 0, m.start()) + 1 for m in _INVOKES.finditer(text)}
    lines |= {text.count("\n", 0, m.start()) + 1 for m in _ARGV.finditer(text)}
    return sorted(lines)


def _mentioning() -> list:
    """Tracked files outside history that mention a legacy launcher at all."""
    out = []
    for rel in _tracked():
        if _in_history(rel) or rel == "tests/core/test_no_legacy_launcher_import.py":
            continue
        try:
            text = (REPO / rel).read_text(encoding="utf-8", errors="ignore")
        except (OSError, IsADirectoryError):
            continue
        if "start_system" in text:
            out.append((rel, text))
    return out


def test_the_legacy_launchers_do_not_exist() -> None:
    tracked = set(_tracked())
    assert not [f for f in tracked if Path(f).name in LEGACY_FILES]
    assert not [f for f in LEGACY_FILES if (REPO / f).exists()]


def test_nothing_imports_a_legacy_launcher() -> None:
    offenders = {rel: lines for rel, _ in _mentioning() if rel.endswith(".py")
                 for lines in [_imports_legacy(REPO / rel)] if lines}
    assert not offenders, f"imports of a deleted legacy launcher: {offenders}"


def test_nothing_runs_copies_or_packages_a_legacy_launcher() -> None:
    offenders = {rel: lines for rel, text in _mentioning() for lines in [invocations(text)] if lines}
    assert not offenders, f"invocations of a deleted legacy launcher (run unified_supervisor.py): {offenders}"


def test_the_scan_sees_every_form_of_import(tmp_path: Path) -> None:
    src = tmp_path / "m.py"
    src.write_text("import start_system\nfrom start_system import x\nimport importlib\n"
                   "importlib.import_module('_deprecated_start_system')\n# from start_system import y\n")
    assert _imports_legacy(src) == [1, 2, 4]


def test_the_scan_sees_every_form_of_invocation_and_allows_a_process_name() -> None:
    caught = ("python start_system.py", "python3 -B -u start_system.py --x", "exec python3 ./start_system.py",
              "./start_system.py", "nohup start_system.py &", "COPY run.py start_system.py /app/",
              "cp start_system.py deploy/", 'subprocess.Popen(["python", "start_system.py"])',
              "timeout 60s python3 backend/start_system.py --minimal", "python _deprecated_start_system.py")
    for line in caught:
        assert invocations(line) == [1], line
    allowed = ('if "start_system.py" in cmdline:', 'LEGACY_NAMES = ["start_system.py", "main.py"]',
               "# start_system.py used to do this", "pkill_pattern = 'start_system'",
               # a cp or a python on one line, the name on a later one
               "cp -a src dst\n# start_system.py was here", "for cp in checkpoints:\n    x = 'start_system.py'",
               "python3 -m tool\nLEGACY = 'start_system.py'")
    for line in allowed:
        assert invocations(line) == [], line
