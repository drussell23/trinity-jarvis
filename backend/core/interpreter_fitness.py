"""
interpreter_fitness - which Python can actually run the kernel.

``unified_supervisor._ensure_venv_python`` used to answer that with a
directory listing: a repo-local ``venv`` / ``.venv`` exists, therefore it is
the environment, therefore leave whatever interpreter was asked for and
re-exec into it. A venv left in the repo in March (Python 3.9, a handful of
packages) won that argument against a complete interpreter twice:

    2026-08-15  ``trinity up`` chose the hermetic 3.11 interpreter, the
                kernel re-exec'd out of it into the stale venv and died in
                1.9 s on ``ModuleNotFoundError: uuid6``. Papered over in the
                launcher (``JARVIS_SKIP_VENV_CHECK``).
    2026-11-09  ``python unified_supervisor.py`` under the same 3.11
                interpreter: the same re-exec, the same death, in 0.5 s. A
                second launcher had been carrying ``JARVIS_BODY_VENV`` to
                avoid it.

A probe that could not look, reporting presence as fitness. The kernel
already says what it cannot run without: every import it guards is declared
with a severity (``_record_import_failure(flag, module, exc, severity)``).
Those declarations are the evidence asked for here -- read from the
supervisor's own source, so the list is never typed twice:

* ``declared_imports``  the third-party modules the kernel guards, each
                        with its strongest severity (first-party modules --
                        anything that resolves inside the repo -- are the
                        same in every interpreter and say nothing);
* ``missing_here`` / ``missing_in``  which of them an interpreter cannot
                        find (``importlib.util.find_spec``: nothing is
                        imported; another interpreter is asked in a
                        subprocess, and one that cannot answer is missing
                        all of them);
* ``choose``            the venv keeps its precedence -- it is the project's
                        declared environment -- unless the interpreter the
                        kernel was started with is strictly fitter: fewer
                        missing at the first severity where they differ.

Standard library only, loaded by path: it runs before anything is importable.
``JARVIS_VENV_PROBE_TIMEOUT_S`` bounds the question put to another
interpreter. An explicit ``JARVIS_BODY_VENV`` is the operator's word and is
not second-guessed (the caller never asks about it).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

#: Strongest first -- the words the kernel's import audit classifies with.
SEVERITIES: Tuple[str, ...] = ("CRITICAL", "HIGH", "MODERATE", "LOW")

_DECLARATION = re.compile(
    r"""_record_import_failure\(\s*["'][A-Z0-9_]+["']\s*,\s*["']([\w.]+)["']\s*,\s*\w+\s*,\s*["']([A-Z]+)["']""")

_PROBE = ("import importlib.util, json, sys\n"
          "def gone(m):\n"
          "    try:\n"
          "        return importlib.util.find_spec(m) is None\n"
          "    except Exception:\n"
          "        return True\n"
          "print(json.dumps([m for m in sys.argv[1:] if gone(m)]))\n")


def probe_timeout_s() -> float:
    """``JARVIS_VENV_PROBE_TIMEOUT_S``: how long another interpreter may take
    to say what it can import (a cold one on a busy disk is slow, not unfit)."""
    raw = (os.environ.get("JARVIS_VENV_PROBE_TIMEOUT_S") or "").strip()
    try:
        value = float(raw) if raw else 20.0
        return value if value > 0 else 20.0
    except ValueError:
        return 20.0


def _first_party(top: str, repo: Path) -> bool:
    """*top* resolves inside the repo (as the kernel's own ``sys.path``
    would find it): the same in every interpreter."""
    return any((root / top).is_dir() or (root / f"{top}.py").is_file() for root in (repo, repo / "backend"))


def declared_imports(source: Path, repo: Optional[Path] = None) -> Dict[str, str]:
    """``{third-party top-level module: strongest severity}`` from the
    import-guard declarations in *source* (the supervisor). Empty when the
    file cannot be read or declares none: there is then no evidence, and
    the caller keeps its precedence."""
    repo = repo or source.resolve().parent
    try:
        text = source.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    found: Dict[str, str] = {}
    for module, severity in _DECLARATION.findall(text):
        top = module.split(".", 1)[0]
        if severity not in SEVERITIES or _first_party(top, repo):
            continue
        if top not in found or SEVERITIES.index(severity) < SEVERITIES.index(found[top]):
            found[top] = severity
    return found


def missing_here(modules: Iterable[str]) -> List[str]:
    """The *modules* this interpreter cannot find. Nothing is imported."""
    out = []
    for m in modules:
        try:
            if importlib.util.find_spec(m) is None:
                out.append(m)
        except Exception:  # noqa: BLE001 -- a module that breaks being looked for is not usable
            out.append(m)
    return out


def missing_in(python: Path, modules: Sequence[str]) -> List[str]:
    """The *modules* the interpreter at *python* cannot find. One that does
    not answer (not executable, crashes, times out, prints something else)
    is missing all of them: it could not run the kernel either."""
    modules = list(modules)
    if not modules:
        return []
    try:
        done = subprocess.run([str(python), "-c", _PROBE, *modules], capture_output=True, text=True,
                              timeout=probe_timeout_s(), stdin=subprocess.DEVNULL)
        answer = json.loads(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 else None
    except Exception:  # noqa: BLE001
        answer = None
    if not isinstance(answer, list):
        return modules
    return [m for m in modules if m in answer]


def score(missing: Iterable[str], declared: Dict[str, str]) -> Tuple[int, ...]:
    """How unfit: the number missing at each severity, strongest first
    (compared in that order -- one CRITICAL outweighs any number of LOW)."""
    gone = set(missing)
    return tuple(sum(1 for m, s in declared.items() if s == sev and m in gone) for sev in SEVERITIES)


@dataclass
class Choice:
    """Which interpreter runs the kernel, and why."""

    python: Path
    switch: bool                       # leave the current interpreter for ``python``
    reason: str
    venv_missing: List[str] = field(default_factory=list)
    current_missing: List[str] = field(default_factory=list)


def _named(missing: Sequence[str], declared: Dict[str, str]) -> str:
    ordered = sorted(missing, key=lambda m: (SEVERITIES.index(declared[m]), m))
    return ", ".join(f"{m} ({declared[m].lower()})" for m in ordered) or "nothing"


def choose(current: Path, venv_python: Path, declared: Dict[str, str]) -> Choice:
    """The project venv, unless the interpreter the kernel was started with
    is strictly fitter. NEVER raises."""
    if not declared:
        return Choice(venv_python, True, "no declared imports to judge by: the project venv")
    names = list(declared)
    venv_gone = missing_in(venv_python, names)
    if not venv_gone:
        return Choice(venv_python, True, "the project venv has everything the kernel declares")
    here_gone = missing_here(names)
    if score(here_gone, declared) < score(venv_gone, declared):
        return Choice(current, False,
                      f"the project venv ({venv_python}) cannot run the kernel -- it lacks "
                      f"{_named(venv_gone, declared)}; this interpreter lacks {_named(here_gone, declared)}",
                      venv_gone, here_gone)
    return Choice(venv_python, True,
                  f"the project venv lacks {_named(venv_gone, declared)}, and this interpreter is no fitter "
                  f"(it lacks {_named(here_gone, declared)})", venv_gone, here_gone)


__all__ = ["Choice", "SEVERITIES", "choose", "declared_imports", "missing_here", "missing_in",
           "probe_timeout_s", "score"]
