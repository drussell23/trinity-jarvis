"""Load the module an exercise test checks: the reader's starter, or the reference solution."""
from __future__ import annotations

import importlib.util
import inspect
import os
import sys
from pathlib import Path
from types import ModuleType


def solutions_mode() -> bool:
    return os.environ.get("OV_EX_SOLUTIONS", "") == "1"


def load(stem: str) -> ModuleType:
    """Import ``<part>/<stem>.py`` (or ``<part>/solutions/<stem>.py`` when OV_EX_SOLUTIONS=1).

    The part folder is the folder of the calling test file. Each call loads a fresh module under a
    unique name, so a starter and a solution never shadow each other in ``sys.modules``.
    """
    caller = Path(inspect.stack()[1].filename).resolve().parent
    path = caller / "solutions" / f"{stem}.py" if solutions_mode() else caller / f"{stem}.py"
    name = f"ovex_{'sol' if solutions_mode() else 'start'}_{caller.name.replace('-', '_')}_{stem}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    mod = importlib.util.module_from_spec(spec)
    # Registered before execution: dataclasses (and anything else that looks a module up by name)
    # need it in sys.modules, notably under ``from __future__ import annotations``.
    sys.modules[name] = mod
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return mod
