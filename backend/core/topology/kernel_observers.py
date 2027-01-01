"""The kernel's host observers (Zones 6.12b and 6.12c), off unless asked for.

They were nested in the kernel's proactive drive and so ran only where the
kernel owned the O+V engine. The engine is ``ov``'s alone since 2026-12-29;
these need none of it. ``kernel_observers.enabled`` in
``brain_selection_policy.yaml`` turns them on. A missing or malformed block
is off. NEVER raises: a boot does not depend on an observer.

Zone 6.12d (graduation) is not here: it imported classes archived in April
2026 and so never ran; ``cleanup_invariants`` forbids wiring them again.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Mapping, Optional, Tuple

logger = logging.getLogger("jarvis.kernel")


def _settings() -> Mapping[str, Any]:
    from backend.core import policy_file
    found = policy_file.section("kernel_observers")
    return found if isinstance(found, Mapping) else {}


async def _started(name: str, make: Any, budget_s: float) -> Optional[Any]:
    """*make*'s observer once running, or None (said why, and stopped)."""
    observer = None
    try:
        observer = make()
        await asyncio.wait_for(observer.start(), timeout=budget_s)
    except Exception as exc:  # noqa: BLE001 -- an observer never decides a boot
        logger.warning("[Kernel] %s did not start: %r", name, exc)
        if observer is not None:
            try:
                await asyncio.wait_for(observer.stop(), timeout=budget_s)
            except Exception as stop_exc:  # noqa: BLE001
                logger.debug("[Kernel] %s stop after a failed start: %r", name, stop_exc)
        return None
    logger.info("[Kernel] %s: %s", name, observer.health())
    return observer


async def start_kernel_observers() -> Tuple[Optional[Any], Optional[Any]]:
    """(host observer, tendril manager), each None when off or not started."""
    try:
        settings = _settings()
        if settings.get("enabled") is not True:
            return None, None
        budget_s = float(settings["start_timeout_s"])
        from backend.core.telemetry_contract import get_telemetry_bus
        from backend.core.topology.capability_loader import load_topology
        from backend.core.topology.macos_host_observer import MacOSHostObserver
        from backend.core.topology.tendril_manager import TendrilManager
        bus, topology = get_telemetry_bus(), load_topology()
        host = await _started("host observer", lambda: MacOSHostObserver(bus, topology), budget_s)
        tendrils = await _started(
            "tendril manager", lambda: TendrilManager(topology=topology, telemetry_bus=bus), budget_s)
        return host, tendrils
    except Exception as exc:  # noqa: BLE001
        logger.warning("[Kernel] host observers not started: %r", exc)
        return None, None
