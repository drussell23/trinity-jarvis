"""
secure_input - whether macOS is keeping keystrokes from synthetic events now, and who asked.

While any app holds Secure Event Input (a password field focused, a terminal's
"Secure Keyboard Entry", a password manager unlocking), macOS routes keyboard
input only to that app: keystrokes JARVIS synthesises go nowhere useful, and
typing toward a password field is exactly what JARVIS must never do. The
locked screen is the same kind of fact: nothing is typed or clicked into it
(screen unlock stays off, the operator's decision of 7 August).

One read, no process, ~0.1 ms:

* ``IsSecureEventInputEnabled()`` (Carbon, HIToolbox) -- on or off;
* the window server's session dictionary (``CGSessionCopyCurrentDictionary``)
  -- ``kCGSSessionSecureInputPID``, which process holds it, and
  ``CGSSessionScreenIsLocked``.

Anything that cannot be read is said as unknown (None), never as "off": a
caller gating input on this treats unknown as not safe to type.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import ctypes
import logging
import sys
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

logger = logging.getLogger(__name__)

_CARBON = "/System/Library/Frameworks/Carbon.framework/Carbon"
_HOLDER_KEY = "kCGSSessionSecureInputPID"
_LOCKED_KEY = "CGSSessionScreenIsLocked"


@dataclass(frozen=True)
class SecureInput:
    enabled: Optional[bool]          # None: cannot be told
    holder_pid: Optional[int] = None
    holder: Optional[str] = None     # the holding app's name, when it can be named
    screen_locked: Optional[bool] = None

    @property
    def typing_is_safe(self) -> bool:
        """Synthetic keystrokes may be sent: secure input KNOWN off and the
        screen KNOWN unlocked."""
        return self.enabled is False and self.screen_locked is False

    def why_not(self) -> str:
        """Why typing is not safe now, as a person reads it ('' when it is)."""
        if self.screen_locked:
            return "the screen is locked"
        if self.enabled:
            return f"{self.holder or 'an app'} has secure keyboard entry on (a password field or secure input)"
        if self.enabled is None or self.screen_locked is None:
            return "whether the keyboard is in secure entry cannot be told"
        return ""


_is_enabled: Optional[Callable[[], bool]] = None


def _carbon_probe() -> Optional[Callable[[], bool]]:
    global _is_enabled
    if _is_enabled is None:
        try:
            fn = ctypes.CDLL(_CARBON).IsSecureEventInputEnabled
            fn.restype, fn.argtypes = ctypes.c_bool, []
            _is_enabled = fn
        except (OSError, AttributeError) as exc:
            logger.debug("[SecureInput] IsSecureEventInputEnabled unavailable: %s", exc)
            return None
    return _is_enabled


def _session() -> Optional[Mapping[str, Any]]:
    try:
        import Quartz
        d = Quartz.CGSessionCopyCurrentDictionary()
        return {str(k): d[k] for k in d.keys()} if d is not None else None
    except Exception as exc:  # noqa: BLE001
        logger.debug("[SecureInput] session dictionary unreadable: %s", exc)
        return None


def _app_name(pid: int) -> Optional[str]:
    try:
        from AppKit import NSRunningApplication
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(int(pid))
        return str(app.localizedName()) if app is not None and app.localizedName() else None
    except Exception:  # noqa: BLE001
        return None


def read(*, probe: Optional[Callable[[], bool]] = None,
         session: Optional[Callable[[], Optional[Mapping[str, Any]]]] = None,
         name_of: Callable[[int], Optional[str]] = _app_name) -> SecureInput:
    """Secure Event Input and the screen lock, now. NEVER raises.
    (*probe* / *session* / *name_of*: testing seams.)"""
    if sys.platform != "darwin" and probe is None:
        return SecureInput(enabled=None)
    fn = probe or _carbon_probe()
    try:
        enabled: Optional[bool] = bool(fn()) if fn is not None else None
    except Exception:  # noqa: BLE001
        enabled = None
    d = (session or _session)()
    if d is None:
        return SecureInput(enabled=enabled)
    pid = d.get(_HOLDER_KEY)
    holder_pid = int(pid) if isinstance(pid, int) and pid > 0 else None
    return SecureInput(enabled=enabled, holder_pid=holder_pid,
                       holder=name_of(holder_pid) if holder_pid is not None else None,
                       screen_locked=bool(d.get(_LOCKED_KEY, False)))


__all__ = ["SecureInput", "read"]
