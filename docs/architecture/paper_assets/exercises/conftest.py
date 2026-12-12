"""Shared test setup for the paper's exercises.

Each Part folder holds, per coding exercise, a starter ``ex_<part>_<n>_<slug>.py`` (what the reader
edits), a test file ``test_ex_<part>_<n>_<slug>.py`` and a reference solution in ``solutions/``.
Tests import the module under test with ``load`` (see ``_exlib.py``), so the same tests run against
the starter (default) or the reference solution (``OV_EX_SOLUTIONS=1``, used by ``grade.py``).

Oracle tests import the real code. The jarvis checkout is found four levels up (or ``OV_EX_REPO``);
J-Prime and Reactor are found beside it as ``jarvis-prime`` and ``reactor-core`` (or
``OV_EX_PRIME_REPO`` / ``OV_EX_REACTOR_REPO``). A missing checkout makes its oracle tests skip.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

# Oracle tests import real modules, and some write under ~/.jarvis on import or at exit (for example
# a shutdown-forensics file). Exercises must never touch the reader's real state, so HOME points at a
# throwaway directory for the whole run unless OV_EX_KEEP_HOME=1.
if os.environ.get("OV_EX_KEEP_HOME") != "1":
    import atexit
    import shutil
    import tempfile

    _home = tempfile.mkdtemp(prefix="ov-exercises-home-")
    os.environ["HOME"] = _home
    atexit.register(shutil.rmtree, _home, True)
REPO = Path(os.environ.get("OV_EX_REPO") or HERE.parents[2])
for p in (REPO,
          Path(os.environ.get("OV_EX_PRIME_REPO") or REPO.parent / "jarvis-prime"),
          Path(os.environ.get("OV_EX_REACTOR_REPO") or REPO.parent / "reactor-core")):
    if p.is_dir() and str(p) not in sys.path:
        sys.path.append(str(p))


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_cwd(tmp_path, monkeypatch):
    """Run every test in a throwaway working directory: some real modules write relative paths
    such as ``.jarvis/...`` into the current directory when imported or called."""
    monkeypatch.chdir(tmp_path)
