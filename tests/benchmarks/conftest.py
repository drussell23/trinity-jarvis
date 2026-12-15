"""Fixtures shared by the sight benchmark's tests."""

from __future__ import annotations

from importlib import import_module
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _ours(module: str) -> bool:
    """Whether *module* would come from this checkout (so its absence is a bug, not this
    Python's set of installed packages)."""
    top = module.split(".")[0]
    return (ROOT / top).is_dir() or (ROOT / f"{top}.py").is_file()


def import_or_skip_foreign(name: str) -> ModuleType:
    """*name*, imported; a skip naming the package when what is missing comes from outside
    this checkout (this Python's set of packages); raised when it is this checkout's own."""
    try:
        return import_module(name)
    except ModuleNotFoundError as missing:
        if missing.name is None or _ours(missing.name):
            raise
        pytest.skip(f"this Python has no {missing.name}")


@pytest.fixture
def native_window() -> ModuleType:
    """The test window's native module, or a skip naming the framework this Python lacks.

    The module itself is imported, so the skip follows whatever it needs (pyobjc's AppKit,
    Foundation, objc and Quartz today): a GitHub Mac had AppKit and no Quartz, and a check
    for AppKit alone let the tests run and fail there."""
    return import_or_skip_foreign("scripts.benchmarks.sight.window")
