"""stop_looking - the operator's "stop looking" and "look again" (operator locks 2026-12-14).

:func:`stop_looking` revokes every sight lease FIRST (``leases.revoke_all_sight_leases``: the
epoch moves, the pause latches, every look in flight is halted, every stream stopped, every
picture refused through ``capture_gate``), then keeps a 0600 audit line of what it did, then says
so (aloud through the audio daemon, and to the HUD and the event spine) -- the saying never delays
the stop, and a failure to say is logged, never raised. :func:`look_again` is the explicit resume.

Everything said or kept comes from the policy's ``sight.stop_looking`` (:func:`settings`). The
audit line carries what was stopped and how long it took, never what was on the screen.
Python 3.9+.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import asyncio
import json
import logging
import os
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Set

from backend.core import leases

logger = logging.getLogger(__name__)

SECTION = "sight"
KEY = "stop_looking"

_SAYING: Set["asyncio.Future[Any]"] = set()


@dataclass(frozen=True)
class Settings:
    """The policy's ``sight.stop_looking`` (module docstring)."""

    hotkey: Optional[str]
    resume_hotkey: Optional[str]
    confirm_line: str
    resume_line: str
    audit_file: str


def _text(found: Mapping[str, Any], key: str, *, required: bool) -> Optional[str]:
    value = found.get(key)
    if value is None and not required:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{SECTION}.{KEY}.{key} is not a non-empty string ({value!r})")
    return value.strip()


def settings(given: Optional[Mapping[str, Any]] = None) -> Settings:
    """The policy's settings (*given*: a section to read instead). Raises ValueError, saying which,
    when one is missing or malformed."""
    if given is None:
        from backend.core import policy_file
        given = policy_file.section(SECTION).get(KEY)
    if not isinstance(given, Mapping):
        raise ValueError(f"{SECTION}.{KEY} is not declared")
    audit = _text(given, "audit_file", required=True) or ""
    if os.path.basename(audit) != audit or audit in (".", ".."):
        raise ValueError(f"{SECTION}.{KEY}.audit_file must be a plain file name ({audit!r})")
    return Settings(_text(given, "hotkey", required=False), _text(given, "resume_hotkey", required=False),
                    _text(given, "confirm_line", required=True) or "", _text(given, "resume_line", required=True) or "",
                    audit)


def audit_path(found: Settings) -> Path:
    """The audit file (the data folder's ``sight/``), made private if new."""
    return state_dirs.private_file(state_dirs.get().ensure("data", "sight") / found.audit_file)


def _append(path: Path, record: Mapping[str, Any]) -> None:
    line = (json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    fd = os.open(str(path), os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


async def _keep(found: Settings, record: Mapping[str, Any]) -> bool:
    """*record* appended to the audit file, off the loop. False (said) when it could not be."""
    try:
        path = await asyncio.get_running_loop().run_in_executor(None, audit_path, found)
        await asyncio.get_running_loop().run_in_executor(None, _append, path, record)
        return True
    except Exception as exc:  # noqa: BLE001 -- the stop has happened; an unkept line is said, not raised
        logger.error("[StopLooking] the audit line was not kept: %s", exc)
        return False


async def _speak(line: str) -> None:
    from backend.audio import mac_audio_daemon
    if not await mac_audio_daemon.speak(line):
        logger.warning("[StopLooking] not said aloud (the audio daemon is not attached): %s", line)


def _say(line: str, event: str, data: Dict[str, Any]) -> None:
    """*line* aloud, and sight's *event* (stopped, resumed) to the HUD (``sight_<event>``) and the
    spine (``sight.<event>``), without waiting: NEVER raises."""
    try:
        from backend.core import event_spine
        from backend.hud import ipc_server
        ipc_server.publish(f"sight_{event}", dict(data, line=line))
        event_spine.publish(f"sight.{event}", line, data=data)
        task = asyncio.ensure_future(_speak(line))
        _SAYING.add(task)
        task.add_done_callback(_said)
    except Exception:  # noqa: BLE001 -- saying it is a courtesy; the stop has happened
        logger.warning("[StopLooking] could not say %r", line, exc_info=True)


def _said(task: "asyncio.Future[Any]") -> None:
    _SAYING.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.warning("[StopLooking] saying it failed: %s", task.exception())


def _found() -> Optional[Settings]:
    try:
        return settings()
    except ValueError as exc:
        logger.error("[StopLooking] %s: nothing is said or kept, sight is still stopped", exc)
        return None


async def stop_looking(*, source: str, reason: str = "stop_looking") -> leases.Revocation:
    """Stop every look now (module docstring); *source* names who asked (the hotkey, a voice turn)."""
    revocation = await leases.revoke_all_sight_leases(reason)
    found = _found()
    record = dict(asdict(revocation), act="stop", source=source, at=time.time(), pid=os.getpid())
    if found is not None:
        await _keep(found, record)
        _say(found.confirm_line, "stopped", {"epoch": revocation.epoch, "source": source})
    return revocation


async def look_again(*, source: str) -> bool:
    """The operator's explicit resume: sight may start again. False when it was not stopped
    (nothing is then kept or said)."""
    if not leases.resume_sight():
        return False
    found = _found()
    if found is not None:
        await _keep(found, {"act": "resume", "source": source, "epoch": leases.SIGHT.epoch,
                            "at": time.time(), "pid": os.getpid()})
        _say(found.resume_line, "resumed", {"epoch": leases.SIGHT.epoch, "source": source})
    return True


__all__ = ["KEY", "SECTION", "Settings", "audit_path", "look_again", "settings", "stop_looking"]
