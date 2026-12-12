"""
own_hardware - what on this Mac is JARVIS's own, so a brain never reports it as the user's.

JARVIS creates a virtual display to work out of the user's sight (the "ghost
display", ``system.phantom_hardware_manager``). The Mac's own reports list it
like any monitor -- ``system_profiler`` calls it a 5K screen -- and on
2026-11-12 JARVIS told the user, twice, that "the 5K JARVIS GHOST monitor"
was one of their screens.

A leaf module (stdlib only): the brains read it every turn, and the hardware
manager, which takes seconds to import, reads its name from here -- one
source for the name.

Python 3.9+. NEVER raises.
"""
from __future__ import annotations

import os
from typing import List

GHOST_NAME_ENV = "JARVIS_GHOST_DISPLAY_NAME"
_DEFAULT_GHOST_NAME = "JARVIS_GHOST"


def ghost_display_name() -> str:
    """The name JARVIS gives its virtual display (``JARVIS_GHOST_DISPLAY_NAME``)."""
    return (os.environ.get(GHOST_NAME_ENV) or "").strip() or _DEFAULT_GHOST_NAME


def ghost_display_spellings() -> List[str]:
    """How the display's name appears in the Mac's reports (``_`` shown as a space)."""
    name = ghost_display_name()
    return sorted({name, name.replace("_", " ")})


def own_hardware_notes() -> List[str]:
    """What a brain must know about JARVIS's own equipment, in its words."""
    shown = " / ".join(f'"{s}"' for s in ghost_display_spellings())
    return [f"A display named {shown} is JARVIS's own virtual display, which it uses to work out "
            f"of the user's sight. It is not one of the user's screens: leave it out of what you "
            f"tell them about their hardware, or call it JARVIS's virtual display if it matters."]


__all__ = ["GHOST_NAME_ENV", "ghost_display_name", "ghost_display_spellings", "own_hardware_notes"]
