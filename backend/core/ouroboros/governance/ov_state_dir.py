"""ov_state_dir - O+V's own checkout-scoped state folder, under a name of its own.

O+V (developer profile only; never in a consumer build,
docs/architecture/desktop_distribution.md D2) keeps state beside the
checkout it governs: the roadmap, the posture, the breaker and calibration
files, the artifact volumes. Its readers used to find that folder through
``JARVIS_STATE_DIR``, a name that also meant five other folders to the
kernel's own modules (``backend.core.state_dirs`` retired it). That folder
is now ``JARVIS_OV_STATE_DIR``; unset, it is ``.jarvis`` relative to the
working directory, as it always was. The rule itself lives in
``backend.core.state_dirs.workspace`` (the developer workspace), so code
outside O+V can name the same folder without importing O+V.

The user's state (``backend.core.state_dirs``) is never named by this
variable, and O+V never writes the user's variables into the environment.
"""
from __future__ import annotations

try:
    from backend.core.state_dirs import WORKSPACE_ENV as ENV, workspace_here as _workspace
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import WORKSPACE_ENV as ENV, workspace_here as _workspace  # type: ignore[no-redef]


def ov_state_dir() -> str:
    """O+V's checkout state folder: the declared name, relative to the
    working folder as it always was -- or its full path when this checkout's
    state is kept elsewhere (``state_dirs.workspace_here``). NEVER raises."""
    return _workspace()


__all__ = ["ENV", "ov_state_dir"]
