"""One name for the sight modules that hold state.

``backend/`` and the repository root are both on ``sys.path``, so ``vision.x`` and
``backend.vision.x`` import the same file as two modules, each with its own copy of whatever it
holds. For these three that is a second desktop detector, ghost-display manager, circuit breaker and
window ledger, and status values that never compare equal (audit of 2026-12-29).

A relative import counts as the short name: it follows whatever its importer was loaded as. So does
an import after ``except``: the detector and ``trinity_handlers`` import each other, the full name
failed while the detector was half loaded, and that "fallback" was what made the second copy.
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

REPO = Path(__file__).resolve().parents[2]
STATEFUL = ("ghost_persistence_manager", "multi_space_monitor", "yabai_space_detector")
#: Left for the session that owns the kernel: tried after the full name, long after both have loaded.
LEFT = ["unified_supervisor.py vision.ghost_persistence_manager"]


def _named(node):
    """Every module *node* imports or spells: ``from . import x`` and ``from a import x`` included."""
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    if isinstance(node, ast.ImportFrom):
        package = "." * node.level + (node.module or "")
        joint = "" if package.endswith(".") else "."
        return [package, *(package + joint + alias.name for alias in node.names)]
    if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.isprintable():
        return [node.value] if "." in node.value and " " not in node.value and "/" not in node.value else []
    return []


def _full(name):
    return name.startswith("backend.vision.")


def _short(tree):
    """(line, name) of each short-named import of a stateful module."""
    return sorted({(node.lineno, name) for node in ast.walk(tree) for name in _named(node)
                   if name.split(".")[-1] in STATEFUL and not _full(name)})


def test_production_code_uses_the_full_name():
    found = []
    for path in [REPO / "unified_supervisor.py", *sorted((REPO / "backend").rglob("*.py"))]:
        relative = path.relative_to(REPO)
        if "tests" in relative.parts or path.name.startswith("test_"):
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        if any(name in text for name in STATEFUL):
            found += [f"{relative} {name}" for _line, name in _short(ast.parse(text))]
    assert found == LEFT


@pytest.mark.parametrize("source", [
    "from vision.yabai_space_detector import x", "import vision.multi_space_monitor", "from vision import multi_space_monitor",
    "from .yabai_space_detector import x", "from . import yabai_space_detector", "NAME = 'vision.yabai_space_detector'",
    "try:\n    from vision.yabai_space_detector import x\nexcept ImportError:\n    pass",
    "try:\n    from backend.vision.yabai_space_detector import x\nexcept ImportError:\n"
    "    from vision.yabai_space_detector import x", "from yabai_space_detector import x", "import yabai_space_detector",
])
def test_the_guard_sees_a_short_name(source):
    assert _short(ast.parse(source))


@pytest.mark.parametrize("source", [
    "from backend.vision.yabai_space_detector import x", "from backend.vision import multi_space_monitor",
    "SOURCE = 'yabai_space_detector'", "NOTE = 'see vision/yabai_space_detector.py'",
])
def test_the_guard_allows_the_full_name(source):
    assert _short(ast.parse(source)) == []


_ONE_COPY = """
    import sys
    sys.path[:0] = [{repo!r}, {backend!r}]
    from backend.vision import yabai_space_detector as detector
    detector.YabaiSpaceDetector.__init__ = lambda self, **_: None      # asks the machine nothing
    made = detector.get_yabai_detector(auto_start=False)
    from vision.windows_desktop.provider import WindowsDesktopProvider
    status = WindowsDesktopProvider(endpoint_loader=lambda: None).get_status()
    print(type(made) is detector.YabaiSpaceDetector, status is detector.YabaiStatus.NOT_RUNNING,
          sorted(name for name in sys.modules if name.split(".")[-1] in {stateful!r}
                 and not name.startswith("backend.")))
"""


def test_the_detector_made_is_the_one_asked_for_and_there_is_one_copy():
    code = textwrap.dedent(_ONE_COPY).format(repo=str(REPO), backend=str(REPO / "backend"), stateful=STATEFUL)
    ran = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120, cwd=REPO)
    assert ran.returncode == 0, ran.stderr[-2000:]
    assert ran.stdout.strip().splitlines()[-1] == "True True []"


# ------------------------------------------------------------------ the two commands that ask late
@pytest.mark.parametrize("handler, module, getter, missing", [
    ("handle_exile_window", "yabai_space_detector", "get_yabai_detector", "Yabai detector not available"),
    ("handle_bring_back_window", "ghost_persistence_manager", "get_persistence_manager",
     "GhostPersistenceManager not available"),
])
def test_a_command_asks_the_one_copy_and_says_when_there_is_none(monkeypatch, handler, module, getter, missing):
    from backend.system import trinity_handlers as th
    said = []

    async def answer(_command, message=""):
        said.append(message)
    monkeypatch.setattr(th, "_send_ack", answer)
    monkeypatch.setattr(th, "_send_nack", answer)
    monkeypatch.setattr(th, "CRYOSTASIS_AVAILABLE", False)
    done = AsyncMock(return_value={"success": True, "restored_count": 2})
    made = SimpleNamespace(teleport_window_to_ghost_async=done, restore_windows_async=done)
    one = importlib.import_module(f"backend.vision.{module}")
    ask = lambda: asyncio.run(getattr(th, handler)(SimpleNamespace(payload={"app_name": "Notes"})))  # noqa: E731
    monkeypatch.setattr(one, getter, lambda: made)
    ask()
    monkeypatch.setitem(sys.modules, f"backend.vision.{module}", None)          # not importable here
    ask()
    assert done.await_count == 1 and len(said) == 2 and said[0] != missing and said[1] == missing
