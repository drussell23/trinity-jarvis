"""
native_auth - what the Mac's own authentication layer can do right now.

The single reader of ``jarvis-audiod auth state`` (``NativeAuth.swift``): the
console session's lock state and which LocalAuthentication policies this Mac
can evaluate -- Touch ID, a paired Apple Watch, the device owner's password.
Read-only: it shows no prompt, writes nothing, and never touches the lock
screen or the authorization database. ``screen_unlock`` delegates to what this
reports.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

logger = logging.getLogger("JARVIS.NativeAuth")


def state_timeout_s() -> float:
    """Bound on one state read (a process start and a few LocalAuthentication
    queries; no prompt is ever shown, so nothing waits on the operator)."""
    try:
        v = float((os.environ.get("JARVIS_NATIVE_AUTH_TIMEOUT_S") or "").strip() or 10.0)
        return v if v > 0 else 10.0
    except ValueError:
        return 10.0


@dataclass(frozen=True)
class AuthState:
    screen_locked: Optional[bool]
    on_console: Optional[bool]
    biometry: str
    policies: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def can(self, policy: str) -> bool:
        return bool((self.policies.get(policy) or {}).get("available"))

    def why_not(self, policy: str) -> str:
        return str((self.policies.get(policy) or {}).get("reason") or "")

    @classmethod
    def of(cls, d: Dict[str, Any]) -> "AuthState":
        return cls(screen_locked=d.get("screenLocked"), on_console=d.get("onConsole"),
                   biometry=str(d.get("biometry") or "unknown"), policies=dict(d.get("policies") or {}))


@dataclass(frozen=True)
class Reading:
    """A state, or why there is none."""

    state: Optional[AuthState]
    why: str = ""


async def read_state() -> Reading:
    """The current state. NEVER raises: an unreadable state says why."""
    from backend.audio.mac_audio_daemon import daemon_binary

    exe = daemon_binary()
    if exe is None:
        return Reading(None, "jarvis-audiod is not built (swift build in JARVIS-Apple/JARVISKit)")
    try:
        proc = await asyncio.create_subprocess_exec(str(exe), "auth", "state", stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), timeout=state_timeout_s())
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return Reading(None, f"jarvis-audiod auth state took longer than {state_timeout_s():.0f}s")
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        return Reading(None, f"jarvis-audiod auth state: {type(exc).__name__}: {exc}")
    try:
        reply = json.loads(out.decode() or "{}")
    except ValueError:
        return Reading(None, "jarvis-audiod auth state: unreadable reply")
    if not reply.get("ok"):
        return Reading(None, str(reply.get("error") or err.decode().strip() or "jarvis-audiod auth state failed"))
    return Reading(AuthState.of(reply.get("state") or {}))


__all__ = ["AuthState", "Reading", "read_state", "state_timeout_s"]
