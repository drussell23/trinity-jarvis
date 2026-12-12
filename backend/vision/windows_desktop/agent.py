"""agent - the Windows desktop agent is running when something on this host needs it.

``daemon.py`` must run natively in the interactive session whose desktops it
reports. It used to be started by hand (``uv run ... daemon.py``) and nothing
else did it, so every consumer on the host -- multi-space queries, and now
the visual pipeline's frames -- quietly had no desktop agent unless someone
remembered. The kernel runs natively in that same session, so it can start
the agent on demand.

:func:`ensure_agent` answers "is it up, and if not, can it be brought up?":

* an agent that answers ``/v1/health`` is used as is (it may be one the
  operator started, or the WSL side's);
* on Windows a missing agent is started -- ``daemon.py`` under this process's
  interpreter, detached (``process_identity.spawn_detached``) so it outlives
  the kernel like the other host services, its output in the JARVIS log
  directory -- and waited for until it answers (``JARVIS_DESKTOP_AGENT_START_TIMEOUT_S``);
* anywhere else (WSL cannot make Win32 UI calls) it cannot be started: False.

Concurrent callers share one start. Never raises.
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

DAEMON_PATH = Path(__file__).resolve().parent / "daemon.py"

_start_lock: Optional[asyncio.Lock] = None


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def start_timeout_s() -> float:
    return max(1.0, _env_float("JARVIS_DESKTOP_AGENT_START_TIMEOUT_S", 30.0))


def poll_s() -> float:
    return max(0.05, _env_float("JARVIS_DESKTOP_AGENT_POLL_S", 0.5))


def can_start_here() -> bool:
    """Only a native Windows process can run the agent."""
    return sys.platform == "win32"


async def agent_healthy(provider=None) -> bool:
    """Does an agent answer ``/v1/health`` now? Re-reads endpoint.json each
    time: a restarted agent writes a new port and token."""
    from .provider import AgentError, WindowsDesktopProvider

    provider = provider or WindowsDesktopProvider()
    provider._endpoint = None
    try:
        await provider._get_async("/v1/health")
        return True
    except AgentError:
        return False
    except Exception:  # noqa: BLE001 -- a health probe never raises into its caller
        logger.debug("[DesktopAgent] health probe failed", exc_info=True)
        return False


def _spawn() -> Optional[int]:
    """BLOCKING: start daemon.py detached; its PID, or None."""
    from backend.core.host_platform import log_dir
    from backend.core.process_identity import spawn_detached

    directory = Path(log_dir())
    directory.mkdir(parents=True, exist_ok=True)
    log_path = directory / f"desktop-agent-{time.strftime('%Y%m%d-%H%M%S')}.log"
    out = open(log_path, "ab")  # noqa: SIM115 -- the child holds its own handle
    try:
        proc = spawn_detached(
            [sys.executable, str(DAEMON_PATH)],
            cwd=str(DAEMON_PATH.parent), stdin=subprocess.DEVNULL,
            stdout=out, stderr=subprocess.STDOUT,
        )
    finally:
        out.close()
    logger.info("[DesktopAgent] started PID %s (log: %s)", proc.pid, log_path)
    return proc.pid


async def ensure_agent(timeout_s: Optional[float] = None) -> bool:
    """True when a desktop agent answers -- starting one if this host can."""
    global _start_lock
    if await agent_healthy():
        return True
    if not can_start_here():
        return False
    if _start_lock is None:
        _start_lock = asyncio.Lock()
    async with _start_lock:
        if await agent_healthy():          # another caller started it meanwhile
            return True
        if not DAEMON_PATH.exists():
            logger.warning("[DesktopAgent] %s is missing; cannot start the agent", DAEMON_PATH)
            return False
        try:
            await asyncio.to_thread(_spawn)
        except Exception as exc:  # noqa: BLE001
            logger.warning("[DesktopAgent] could not start the agent: %s", exc)
            return False
        deadline = time.monotonic() + (timeout_s if timeout_s is not None else start_timeout_s())
        while time.monotonic() < deadline:
            if await agent_healthy():
                return True
            await asyncio.sleep(poll_s())
        logger.warning("[DesktopAgent] started, but it did not answer within %.0fs",
                       timeout_s if timeout_s is not None else start_timeout_s())
        return False


__all__ = ["DAEMON_PATH", "agent_healthy", "can_start_here", "ensure_agent",
           "poll_s", "start_timeout_s"]
