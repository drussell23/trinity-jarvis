"""
app_readability - which apps the hands can read, as seen.

The app hands (``core.app_hands``) work inside an app through its own
controls -- about a second a step, one fast-brain call a turn. Working by
SIGHT (``interact_with_app``) is a vision-model call for every step and its
checks: tens of seconds, and most of a task's cost. Sight is for an app the
hands cannot read. This module keeps what the hands have SEEN: an app whose
window showed controls is readable; one that showed none
(``NO_CONTROLS``) is not. Kept for the process (an app's accessibility does
not change between requests); keyed as a person names the app.

2026-11-14: the planner sent a WhatsApp message and a YouTube search by
sight -- 55 s and over two minutes -- for apps the hands read (WhatsApp:
35 controls; Chrome's page, the worker asking Chromium for it: 300).
"""
from __future__ import annotations

from typing import Dict, Optional

_SEEN: Dict[str, bool] = {}


def _key(app: str) -> str:
    from backend.ghost_hands.running_apps import plain

    return plain(app)


def note(app: str, readable: bool) -> None:
    """The hands saw *app*'s window: with controls (*readable*) or without."""
    key = _key(app)
    if key:
        _SEEN[key] = bool(readable)


def readable(app: str) -> Optional[bool]:
    """True / False as last seen; None when the hands have not looked."""
    return _SEEN.get(_key(app))


def reset_for_tests() -> None:
    _SEEN.clear()


__all__ = ["note", "readable", "reset_for_tests"]
