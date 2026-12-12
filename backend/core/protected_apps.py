"""protected_apps - apps whose contents JARVIS never reads, keeps or sends: one answer for the engine and O+V.

Frames, text and activity from these apps are dropped before anything reads
them: the one screen gate (``frame_gate``'s ``sensitive_app_class`` check asks
:func:`is_protected_app`, so a window on JARVIS's display is refused before
OCR), the assistant's activity timeline, the desktop's truth. Three sources,
the stricter answer winning:

* :data:`DENYLIST` -- credential managers, secure messengers, mail. Fixed in
  code, never overridable downward;
* the policy's ``vision_egress.mask_gate.sensitive_app_classes`` -- bundle-id
  patterns (``*`` matches any run of characters), hot-reloaded. A section
  that is missing or malformed makes EVERY app protected (fail closed), said
  once in the log;
* what the user declared off limits -- ``forbidden_app`` memories:
  - read from the preference store's files (``preference_files``), on any
    host and in any process, so the assistant's own process (where no store
    is ever built) honours them too;
  - and any live provider O+V's store registers (:func:`register_provider`),
    so an O+V process whose store lives in another checkout loses nothing.

It lived in O+V's vision sensor, which the desktop engine then imported
(reports/ferrari-pr2-audit-2026-11-25.md §4); a consumer build carries no O+V
(desktop_distribution.md D2). Matches are case-insensitive on macOS bundle
ids. Nothing here imports O+V.
"""
from __future__ import annotations

import fnmatch
import logging
import threading
from typing import Any, Callable, FrozenSet, Iterable, Mapping, Optional, Tuple

from backend.core import preference_files

logger = logging.getLogger(__name__)

#: Never overridable downward. Additional entries come from the user's
#: ``forbidden_app`` memories.
DENYLIST: FrozenSet[str] = frozenset({
    "com.1password.mac",
    "com.1password7.mac",
    "com.agilebits.onepassword",
    "com.agilebits.onepassword4",
    "com.agilebits.onepassword7",
    "com.bitwarden.desktop",
    "com.apple.keychainaccess",
    "com.apple.mobilesms",            # Messages
    "com.apple.mail",
    "com.apple.mailcompose",
    "org.whispersystems.signal-desktop",
})

_PROVIDER: Optional[Callable[[], Iterable[str]]] = None
_PROVIDER_LOCK = threading.Lock()
#: Whether the last read of the policy's classes failed: said once per failure.
_UNREADABLE_SAID = threading.Event()


def _norm(app_id: Optional[str]) -> str:
    return (app_id or "").strip().lower()


def register_provider(provider: Optional[Callable[[], Iterable[str]]]) -> None:
    """Install (or clear, with None) a callable giving further forbidden
    bundle ids -- O+V's preference store installs its live memories. It must
    be fast; a provider that raises is ignored (the other sources still
    apply)."""
    global _PROVIDER
    with _PROVIDER_LOCK:
        _PROVIDER = provider


def registered_provider() -> Optional[Callable[[], Iterable[str]]]:
    """The provider installed now, or None."""
    with _PROVIDER_LOCK:
        return _PROVIDER


def on_denylist(app_id: Optional[str]) -> bool:
    """Whether *app_id* is on the fixed :data:`DENYLIST`."""
    norm = _norm(app_id)
    return bool(norm) and norm in DENYLIST


def forbidden_by_user(app_id: Optional[str]) -> bool:
    """Whether the user declared *app_id* off limits: a ``forbidden_app``
    memory in the store's files, or one the registered provider gives. A
    source that cannot be read answers no for itself only. NEVER raises."""
    norm = _norm(app_id)
    if not norm:
        return False
    if norm in preference_files.forbidden_apps():
        return True
    provider = registered_provider()
    if provider is None:
        return False
    try:
        return any(_norm(str(entry)) == norm for entry in provider())
    except Exception:  # noqa: BLE001 -- a broken provider never opens the surface the others close
        logger.debug("[ProtectedApps] the registered provider failed", exc_info=True)
        return False


def sensitive_classes() -> Tuple[str, ...]:
    """The policy's ``vision_egress.mask_gate.sensitive_app_classes``: bundle-id
    patterns, lowercased. RAISES ``ValueError`` when the section is missing or
    malformed (and whatever ``policy_file.section`` raises when the file cannot
    be read): what that means is the caller's decision."""
    from backend.core import policy_file

    gate = (policy_file.section("vision_egress") or {}).get("mask_gate")
    value: Any = gate.get("sensitive_app_classes") if isinstance(gate, Mapping) else None
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v.strip() for v in value):
        raise ValueError("sensitive_app_classes is not a list of names")
    return tuple(v.strip().lower() for v in value)


def in_sensitive_class(app_id: Optional[str]) -> bool:
    """Whether *app_id* matches a pattern of the policy's sensitive classes.
    Fails closed: classes that cannot be read make every app match (said once
    until they are readable again). NEVER raises."""
    try:
        patterns = sensitive_classes()
    except Exception as exc:  # noqa: BLE001 -- an unreadable policy protects everything
        if not _UNREADABLE_SAID.is_set():
            _UNREADABLE_SAID.set()
            logger.warning("[ProtectedApps] every app is protected: the policy's sensitive classes "
                           "cannot be read (%s)", exc)
        return True
    _UNREADABLE_SAID.clear()
    norm = _norm(app_id)
    return bool(norm) and any(fnmatch.fnmatchcase(norm, pattern) for pattern in patterns)


def is_protected_app(app_id: Optional[str]) -> bool:
    """Is *app_id* (a macOS bundle id) an app whose contents are never kept
    or read -- the fixed denylist, the policy's sensitive classes or a user
    ``forbidden_app`` memory? The one answer for every consumer, the screen
    gate included."""
    return on_denylist(app_id) or in_sensitive_class(app_id) or forbidden_by_user(app_id)


__all__ = ["DENYLIST", "forbidden_by_user", "in_sensitive_class", "is_protected_app", "on_denylist",
           "register_provider", "registered_provider", "sensitive_classes"]
