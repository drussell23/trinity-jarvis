"""platform_backend -- which backend reads this OS.

A backend is a module offering ``NAME``, ``all_pids``, ``child_pids``, ``info``, ``argv``,
``exe_path``, ``usage``, ``threads``, ``memory``, ``power``, ``mapped_files`` and
``Watch`` (see ``darwin``), and optionally ``cpu_ticks``, ``gpu_memory`` and
``boot_session``. ``memory`` always has ``swap_used_mb``, ``free_pct``,
``compressor_mb`` (the RAM compressed memory takes), ``pressure_level`` and ``counters``;
one the OS does not tell is None, never 0. macOS (``darwin``), Linux (``linux``: ``/proc``,
``pidfd``) and Windows (``windows``: Toolhelp, psapi, PDH,
``WaitForMultipleObjects``) each have one. Where none exists the observer
says the OS has no backend and JARVIS boots without it.
"""
from __future__ import annotations

import importlib
import sys
from typing import Any, Optional, Tuple

#: ``sys.platform`` -> the sibling module that reads it.
BACKENDS = {"darwin": "darwin", "linux": "linux", "win32": "windows"}


def load(platform: str = "") -> Tuple[Optional[Any], str]:
    """(the backend module, "") or (None, why there is none)."""
    platform = platform or sys.platform
    name = BACKENDS.get(platform)
    if name is None:
        return None, f"no memory observer backend for {platform} yet"
    try:
        return importlib.import_module(f"{__package__}.{name}"), ""
    except (ImportError, OSError) as exc:
        return None, f"the {platform} observer backend did not load: {exc}"
