"""ui_face - which face JARVIS shows the operator: the native HUD, the web app, both, or none.

A boot that shows a UI (``env_bootstrap.presents_ui``) used to have one face:
the browser loading page, handing over to the React web app. On the Mac the
native HUD -- the halo around the screen and the menu-bar item, started by
the supervisor (``backend/ui/hud_face.py``) -- is the face now, and the web
app the legacy one, still there when asked for. One answer to "which face?",
because three things follow from it and must not disagree: whether the HUD is
started, whether the loading page is opened in a browser, and whether the web
app it hands over to is started (``env_bootstrap.frontend_autolaunch_enabled``).

``JARVIS_UI_FACE`` (the operator's word, either way, when set):

* ``native`` -- the HUD. ``web`` -- the web app. ``both``. ``none``.
* unset -- the platform's face for a boot that shows a UI: ``native`` on a Mac,
  ``web`` elsewhere; no face for a service or ``--headless`` boot.
* any other value -- as unset, logged.

Never faceless by accident: when the native face is chosen but cannot be
shown here (not a Mac, the app not built, a build from before the face), the
web app is shown instead, and :func:`native_unavailable` says why. An app
that is merely not built yet (or built from older sources) is not
"unavailable": the kernel builds it (``backend.core.native_build``).

Reads only; NEVER raises.
"""
from __future__ import annotations

import logging
import os
import sys
from typing import FrozenSet, Optional

logger = logging.getLogger("JARVIS.UIFace")

FACE_ENV = "JARVIS_UI_FACE"
NATIVE = "native"
WEB = "web"

_WORDS = {
    "native": frozenset({NATIVE}),
    "web": frozenset({WEB}),
    "both": frozenset({NATIVE, WEB}),
    "none": frozenset(),
}
_warned: set = set()


def declared() -> Optional[FrozenSet[str]]:
    """The operator's ``JARVIS_UI_FACE``, or None when unset or not a face
    (an unknown value is logged once)."""
    raw = (os.environ.get(FACE_ENV) or "").strip().lower()
    if not raw:
        return None
    faces = _WORDS.get(raw)
    if faces is None and raw not in _warned:
        _warned.add(raw)
        logger.warning("[UIFace] %s=%r is not a face (%s); using the platform's", FACE_ENV, raw, "|".join(_WORDS))
    return faces


def platform_faces() -> FrozenSet[str]:
    """A UI boot's face where nothing is declared: the HUD on a Mac."""
    return frozenset({NATIVE}) if sys.platform == "darwin" else frozenset({WEB})


def faces(argv: Optional[list] = None) -> FrozenSet[str]:
    """The faces this boot was asked to show."""
    try:
        chosen = declared()
        if chosen is not None:
            return chosen
        from backend.core.env_bootstrap import presents_ui
        return platform_faces() if presents_ui(argv) else frozenset()
    except Exception:  # noqa: BLE001
        return frozenset({WEB})


def native_unavailable() -> str:
    """Why the native face cannot be shown on this host, or '' when it can."""
    try:
        if sys.platform != "darwin":
            return "the HUD runs only on a Mac"
        from backend.ui.hud_face import bundle_problem, find_app
        problem = bundle_problem(find_app())
        if not problem:
            return ""
        # Not built, or an older build: the kernel builds it
        # (backend.core.native_build) -- unless it cannot here.
        from backend.core import native_build
        blocked = native_build.can_build(native_build.hud())
        return f"{problem}; not built here: {blocked}" if blocked else ""
    except Exception as exc:  # noqa: BLE001
        return f"the HUD build could not be read ({exc})"


def native_face(argv: Optional[list] = None) -> bool:
    """The HUD is a face of this boot."""
    return NATIVE in faces(argv)


def web_face(argv: Optional[list] = None) -> bool:
    """The web app is a face of this boot: chosen, or standing in for a
    native face that cannot be shown."""
    chosen = faces(argv)
    if WEB in chosen:
        return True
    return NATIVE in chosen and bool(native_unavailable())


def describe(argv: Optional[list] = None) -> str:
    """The faces, as the log says them."""
    chosen = faces(argv)
    if not chosen:
        return "no face (a service or --headless boot)" if declared() is None else f"no face ({FACE_ENV}=none)"
    words = " and ".join(sorted("the native HUD" if f == NATIVE else "the web app" for f in chosen))
    return words + ("" if declared() is not None else " (the platform's face; set JARVIS_UI_FACE to choose)")


__all__ = ["FACE_ENV", "NATIVE", "WEB", "declared", "describe", "faces", "native_face", "native_unavailable",
           "platform_faces", "web_face"]
