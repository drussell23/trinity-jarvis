"""Import Reactor's training modules for oracle tests WITHOUT running ``reactor_core/__init__``.

``reactor_core/__init__`` imports the ML stack (torch, peft, trl). The modules these exercises
compare against are standard-library only, so this installs two namespace packages with nothing
but a ``__path__`` -- the same trick ``reactor-core/scripts/grpo_preflight.py:78-121`` uses -- and
imports through them. Skips the calling test when no Reactor checkout is on ``sys.path``.
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
import types
from pathlib import Path

import pytest


def reactor_root() -> Path:
    for p in sys.path:
        root = Path(p)
        if (root / "reactor_core" / "training" / "grpo_pipeline.py").is_file():
            return root
    pytest.skip("no reactor-core checkout on sys.path (set OV_EX_REACTOR_REPO)")


def training(name: str):
    """``reactor_core.training.<name>``, imported without either package ``__init__``."""
    root = reactor_root()
    if "reactor_core" not in sys.modules:
        pkg = types.ModuleType("reactor_core")
        pkg.__path__ = [str(root / "reactor_core")]
        sub = types.ModuleType("reactor_core.training")
        sub.__path__ = [str(root / "reactor_core" / "training")]
        pkg.training = sub
        sys.modules["reactor_core"] = pkg
        sys.modules["reactor_core.training"] = sub
    return importlib.import_module(f"reactor_core.training.{name}")


def script(name: str):
    """``reactor-core/scripts/<name>.py`` loaded by path (after the namespace packages)."""
    root = reactor_root()
    training("grpo_reward")
    path = root / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(f"ovex_reactor_script_{name}", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod
