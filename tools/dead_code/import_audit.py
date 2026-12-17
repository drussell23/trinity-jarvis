"""Opt-in proof of what every JARVIS Python process imports.

Off unless ``JARVIS_IMPORT_AUDIT_DIR`` names a folder; ``sitecustomize.py``
then calls :func:`install` before anything else runs. Each process appends
the module names it imports to ``<dir>/<pid>.imports`` as they happen, so
the record survives ``os._exit`` and SIGKILL (an at-exit dump would lose the
emergency-shutdown boots that matter most). The first line is a JSON header
with pid, parent pid and argv. ``reach --runtime <dir>`` reads the folder.

Child processes inherit the variable; the repo root is added to their
PYTHONPATH so the same sitecustomize (and this hook) loads in them too.
That PYTHONPATH change happens only while the audit is on.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import IO, Optional, Set

ENV = "JARVIS_IMPORT_AUDIT_DIR"
REPO = Path(__file__).resolve().parents[2]


class _Recorder:
    """Writes each first-seen module name once, line-buffered."""

    def __init__(self, out: IO[str]) -> None:
        self._out = out
        self._seen: Set[str] = set()

    def __call__(self, event: str, args: tuple) -> None:
        if event != "import" or not args:
            return
        name = args[0]
        if isinstance(name, str) and name not in self._seen:
            self._seen.add(name)
            self._out.write(name + "\n")


def _share_with_children(repo: Path) -> None:
    paths = [p for p in os.environ.get("PYTHONPATH", "").split(os.pathsep) if p]
    if str(repo) not in paths:
        os.environ["PYTHONPATH"] = os.pathsep.join([str(repo), *paths])


def install(folder: Optional[str] = None, repo: Path = REPO) -> Optional[Path]:
    """Start recording this process's imports; None when the audit is off."""
    folder = folder if folder is not None else os.environ.get(ENV)
    if not folder:
        return None
    path = Path(folder).expanduser() / f"{os.getpid()}.imports"
    path.parent.mkdir(parents=True, exist_ok=True)
    out = open(path, "a", buffering=1, encoding="utf-8")  # one write per line
    header = {"pid": os.getpid(), "ppid": os.getppid(), "argv": sys.argv}
    out.write(json.dumps(header) + "\n")
    for name in sorted(sys.modules):  # what loaded before the hook did
        out.write(name + "\n")
    recorder = _Recorder(out)
    recorder._seen.update(sys.modules)
    sys.addaudithook(recorder)
    _share_with_children(repo)
    return path
