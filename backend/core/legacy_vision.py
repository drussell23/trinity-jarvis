"""
legacy_vision - which legacy vision modules this process has loaded: read from ``sys.modules``, never imported.

Ferrari PR 2 (reports/ferrari-pr2-audit-2026-11-25.md §7) retires the vision
code the Ghost Workspace replaced. The operator's acceptance check for a live
session is "0 legacy vision modules loaded after boot": this is that check, a
canary of what is IN the process, not of what is in the tree (the tree's side
is the tombstone ratchet, ``tests/host_paths.py`` TOMBSTONES).

:data:`LEGACY_VISION` is the one list: each module on the way out, with the
slice that removes it. A module is loaded when it is in ``sys.modules`` under
either import root (``backend.x`` or ``x``: ``backend/`` is on the path too).
Reading it imports nothing and constructs nothing, so it is safe on the event
loop and in ``/health``.

Reported twice, because they are two processes: the kernel logs it once its
boot settles (``SupervisorEventType.STARTUP_COMPLETE``), and the backend
answers it in ``/health`` (``legacy_vision``).

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import sys
from typing import Any, Dict, List, Mapping, Optional

#: Every legacy vision module, and the slice that removes it. A module stays
#: here after its deletion: a deleted module that is loaded again came back.
LEGACY_VISION: Dict[str, str] = {
    "backend.vision.frame_server": "Ferrari PR2-3 (lean_loop's tier 2 starts the in-process stream instead)",
    "backend.neural_mesh.agents.visual_monitor_agent": "Ferrari PR2-8 (ghost_watch watches instead)",
}


def _spellings(module: str) -> tuple:
    """*module* under both import roots."""
    bare = module[len("backend."):] if module.startswith("backend.") else module
    return (module, bare) if bare != module else (module, f"backend.{module}")


def loaded(modules: Optional[Mapping[str, Any]] = None) -> List[str]:
    """The legacy vision modules in *modules* (default ``sys.modules``),
    each under its canonical name, in :data:`LEGACY_VISION`'s order."""
    present = sys.modules if modules is None else modules
    return [name for name in LEGACY_VISION if any(present.get(s) is not None for s in _spellings(name))]


def snapshot(modules: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """``{"clean", "loaded", "watched"}``: whether none is loaded, which
    are (each with the slice that removes it), and how many are watched."""
    found = loaded(modules)
    return {"clean": not found, "loaded": {name: LEGACY_VISION[name] for name in found},
            "watched": len(LEGACY_VISION)}


def report(where: str, modules: Optional[Mapping[str, Any]] = None) -> str:
    """The one line the acceptance check reads: ``[LegacyVision] <where>:
    0 of 2 legacy vision modules loaded`` -- or the ones that are."""
    found = loaded(modules)
    line = f"[LegacyVision] {where}: {len(found)} of {len(LEGACY_VISION)} legacy vision modules loaded"
    return line if not found else line + ": " + ", ".join(f"{n} (removed by {LEGACY_VISION[n].split(' (')[0]})"
                                                          for n in found)


def log_report(logger: Any, where: str, modules: Optional[Mapping[str, Any]] = None) -> str:
    """:func:`report` logged once: at INFO when clean, at WARNING naming each
    one loaded and the slice that removes it (expected until that slice
    lands). Never raises: one line is the canary's verdict, and a fault here
    would read as a fault of whatever called it -- a reading that failed is
    said as such, in the same one line. Returns the line."""
    try:
        found = loaded(modules)
        line = report(where, modules)
    except Exception as exc:  # noqa: BLE001 -- the verdict is a line, never a raise
        found, line = [None], f"[LegacyVision] {where}: could not be read ({type(exc).__name__}: {exc})"[:300]
    try:
        (logger.warning if found else logger.info)(line)
    except Exception:  # noqa: BLE001 -- a logger that fails leaves the line returned
        pass
    return line


__all__ = ["LEGACY_VISION", "loaded", "log_report", "report", "snapshot"]
