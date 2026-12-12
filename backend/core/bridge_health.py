"""
bridge_health - the integration bridges' health, read from what is already running: no import, no construction.

``/health`` reported each bridge by IMPORTING its module and calling a getter.
On the event loop that cost a cold import the first time it ran (measured
2026-11-25: 6.03 s wedged in ``backend.core.configuration``'s dataclasses),
three of the getters it imported did not exist (the import ran to raise
ImportError, every time the module was not yet loaded), and two of the rest
CREATED their bridge when none existed -- the Trinity bridge adapter was even
STARTED by a health read.

A bridge that is running was built by the code that runs it, so its module is
in ``sys.modules`` and its instance in that module's global. This reads only
those: a module not imported, or a global not set, is a bridge not running
("unavailable", as before). O(1) per bridge, safe on the event loop, and a
health read never starts anything.

Each bridge is ONE row of :data:`BRIDGES` -- where its instance is kept and
how its health reads from it.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple

#: (status, initialized) from a running bridge's instance.
Reading = Tuple[str, bool]


def _flag(obj: Any, name: str) -> bool:
    """A health attribute that may be a property, a method, or a plain flag."""
    value = getattr(obj, name, False)
    if callable(value):
        value = value()
    return bool(value)


def _initialized(obj: Any) -> Reading:
    ready = bool(getattr(obj, "_initialized", False))
    return ("healthy" if ready else "degraded"), ready


def _present(obj: Any) -> Reading:
    return "healthy", True


def _coordinator(obj: Any) -> Reading:
    """A supervisor coordinator by its own state (its ``state`` enum)."""
    state = getattr(getattr(obj, "state", None), "name", "") or ""
    if state == "RUNNING":
        return "healthy", True
    if state in ("DEGRADED", "INITIALIZING"):
        return "degraded", True
    if state == "ERROR":
        return "error", True
    return "unavailable", False                        # UNINITIALIZED / SHUTTING_DOWN / SHUTDOWN


def _healthy_flag(obj: Any) -> Reading:
    return ("healthy" if _flag(obj, "is_healthy") else "degraded"), True


@dataclass(frozen=True)
class Bridge:
    key: str                     # its name in /health
    module: str                  # where it lives, as imported under backend/ ("core.x"; "backend.core.x" too)
    attr: str                    # the module global that holds the running instance
    read: Callable[[Any], Reading]


BRIDGES: Tuple[Bridge, ...] = (
    Bridge("supervisor_progress", "core.supervisor.supervisor_integration", "_progress_bridge", _initialized),
    Bridge("context_integration", "core.context.context_integration_bridge", "_global_bridge", _present),
    Bridge("configuration", "core.configuration.supervisor_integration", "_supervisor", _coordinator),
    Bridge("security", "core.security.supervisor_integration", "_supervisor", _coordinator),
    Bridge("resource_management", "core.resource_management.supervisor_integration", "_supervisor", _coordinator),
    Bridge("trinity_bridge", "system.trinity_bridge_adapter", "_bridge_adapter", _healthy_flag),
)


def _running(bridge: Bridge) -> Optional[Any]:
    """The bridge's running instance, from a module already loaded (under
    either import root), or None. Never imports."""
    for name in (bridge.module, f"backend.{bridge.module}"):
        module = sys.modules.get(name)
        if module is not None:
            instance = getattr(module, bridge.attr, None)
            if instance is not None:
                return instance
    return None


def read(bridge: Bridge) -> Dict[str, Any]:
    instance = _running(bridge)
    if instance is None:
        return {"status": "unavailable", "initialized": False}
    try:
        status, initialized = bridge.read(instance)
    except Exception as exc:  # noqa: BLE001 -- one bridge's fault never hides the others
        return {"status": "error", "initialized": False, "error": str(exc)[:100]}
    return {"status": status, "initialized": initialized}


def overall(bridges: Dict[str, Dict[str, Any]]) -> str:
    statuses = [b["status"] for b in bridges.values()]
    if not statuses or all(s in ("unavailable", "error") for s in statuses):
        return "unavailable"
    if any(s in ("degraded", "error") for s in statuses):
        return "degraded"
    return "healthy"


def snapshot() -> Dict[str, Any]:
    """Every bridge's health now: ``{"overall": ..., "bridges": {key: {...}}}``."""
    bridges = {bridge.key: read(bridge) for bridge in BRIDGES}
    return {"overall": overall(bridges), "bridges": bridges}


__all__ = ["BRIDGES", "Bridge", "overall", "read", "snapshot"]
