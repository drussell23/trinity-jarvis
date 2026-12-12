"""
capture_extension - the one way this process loads the screen capture extension: never a build older than its sources.

``backend.native_extensions.fast_capture_stream`` is compiled. A native
module, once imported, cannot be replaced in a running process. Live
2026-11-27 (reports/2026-11-27-live-session-problems.md, L5): a screen
question read the frame ring at 22:54:34 and so imported the build on disk
-- older than its sources; 17 s later the frame pipeline's
``native_build.ensure`` rebuilt it, correctly, but the process kept the old
one, without ``StreamConfig.skip_idle_frames``: JARVIS's display could not
be seen for the rest of the session. "Build before the first import" was a
rule of one importer, not of the process.

So every importer asks here, and only here:

* :func:`ensure_loaded` (async) -- builds the extension when its sources
  changed (``native_build``: off the loop, one flight), then loads it.
* :func:`load` (sync, for readers that cannot await) -- loads it only when
  the build on disk is the one its sources make; never a stale one, so a
  later :func:`ensure_loaded` still gets the right build.
* Once loaded, a rebuild cannot reach this process: every later ask says so
  -- "restart JARVIS to use it" -- at once, instead of a crash deep in a
  capture thread. That is terminal (:attr:`Unavailable.terminal`): no retry
  of the stream can help.

The build this process loaded is known by the fingerprint stamped beside it
(``native_build.stamped``), read when it was loaded.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import importlib
import logging
import sys
import threading
from typing import Any, Optional, Tuple

logger = logging.getLogger(__name__)

MODULE = "backend.native_extensions.fast_capture_stream"

#: The stamp of the build this process loaded (None: not loaded through here).
_LOADED_STAMP: Optional[str] = None
_LOCK = threading.Lock()


class Unavailable(RuntimeError):
    """The capture extension cannot be used in this process (said why).
    *terminal*: only a restart of JARVIS can change that."""

    def __init__(self, reason: str, *, terminal: bool) -> None:
        super().__init__(reason)
        self.reason, self.terminal = reason, terminal


def _artifact() -> Any:
    from backend.core import native_build
    return native_build.capture_stream()


def _restart_reason() -> str:
    return ("the screen capture extension was rebuilt after JARVIS loaded it, and a loaded native "
            "module cannot be replaced: restart JARVIS to use it")


def _check_loaded(module: Any) -> Tuple[Optional[Any], str, bool]:
    """(*module*, "", False) when the build on disk is still the one loaded;
    (None, why, True) when it was rebuilt since."""
    global _LOADED_STAMP
    from backend.core import native_build
    now = native_build.stamped(_artifact())
    if _LOADED_STAMP is None:
        # Imported by something that did not ask here (a direct import): the
        # build it loaded is the one on disk now, the first time it is seen.
        _LOADED_STAMP = now
    if now and _LOADED_STAMP and now != _LOADED_STAMP:
        return None, _restart_reason(), True
    return module, "", False


def _load() -> Tuple[Optional[Any], str, bool]:
    """(module, why, terminal) -- see :func:`load`."""
    global _LOADED_STAMP
    from backend.core import native_build
    with _LOCK:
        loaded = sys.modules.get(MODULE)
        if loaded is not None:
            return _check_loaded(loaded)
        artifact = _artifact()
        stale = native_build.stale_reason(artifact)
        if stale:
            return None, f"the screen capture extension is not current here ({stale})", False
        try:
            module = importlib.import_module(MODULE)
        except Exception as exc:  # noqa: BLE001 -- not loadable here: said
            return None, f"the screen capture extension could not be loaded ({type(exc).__name__}: {exc})", False
        _LOADED_STAMP = native_build.stamped(artifact)
        logger.info("[CaptureExtension] loaded the build of %s", (_LOADED_STAMP or "unknown sources")[:12])
        return module, "", False


def load() -> Tuple[Optional[Any], str]:
    """The extension, or None and why -- never a build older than its
    sources (it is then not imported at all, so a later
    :func:`ensure_loaded` can still load the right one). A read of the
    build's stamp and sources; builds nothing."""
    module, why, _terminal = _load()
    return module, why


async def ensure_loaded() -> Any:
    """The extension, current: built when its sources changed, then loaded.
    Raises :class:`Unavailable` with why (``terminal`` when only a restart
    can help)."""
    from backend.core import native_build
    if sys.modules.get(MODULE) is None:
        built = await native_build.ensure(_artifact())
        if not built.ok:
            raise Unavailable(f"the screen capture extension is not available: {built.reason}", terminal=False)
    module, why, terminal = _load()
    if module is None:
        if terminal:
            logger.warning("[CaptureExtension] %s", why)
        raise Unavailable(why, terminal=terminal)
    return module


def reset_for_tests() -> None:
    global _LOADED_STAMP
    _LOADED_STAMP = None


__all__ = ["MODULE", "Unavailable", "ensure_loaded", "load", "reset_for_tests"]
