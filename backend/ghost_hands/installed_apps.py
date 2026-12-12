"""
installed_apps - the application the user means, found by the name they said.

WHY
---
``open -a <name>`` asks LaunchServices, which matches the name an app is
filed under and nothing else. Asked on this Mac (2026-11-17):
``fullPathForApplication("TextEdit")`` is /System/Applications/TextEdit.app;
"text edit" and "Text Edit" -- which is how speech recognition hears it -- are
nothing. So "open text edit" failed, while every other part of the system
(the consent judge, the hands' pid lookup, the postconditions) already
treated those as one name (``action_contract.name_key``). The launcher's
fallback looked in /Applications only, which does not hold TextEdit at all.

WHAT
----
:func:`find` answers with the bundle of the application the user called
*name*: the running one first (``running_apps``: what they see is what they
mean), else an installed one -- every application folder macOS itself lists
(``NSAllApplicationsDirectory`` in every domain: the user's, the local one,
/System/Applications, their Utilities), each bundle known by its file name
and its own names for itself (``CFBundleDisplayName``, ``CFBundleName``).
Matched by the one rule (``action_contract``): the same name however it was
split or heard, else the shortest name that holds every word asked -- never
a guess at a different word (a wrong app launched is worse than "not
found"). The folder listing is cached until a folder changes.

Python 3.9+. NEVER raises: nothing found is None.
"""
from __future__ import annotations

from backend.core.module_identity import unify as _unify_module_identity

# One module under both of its names (``backend.ghost_hands.x`` and, with
# backend/ on sys.path, ``ghost_hands.x``): loaded twice, the narration engine
# started twice, each with a voice of its own (2026-11-17 08:14).
_unify_module_identity(__name__)

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional, Tuple

logger = logging.getLogger(__name__)

#: The bundle's own names for itself, beside its file name.
_BUNDLE_NAME_KEYS = ("CFBundleDisplayName", "CFBundleName")


@dataclass(frozen=True)
class InstalledApp:
    path: Path
    names: Tuple[str, ...]


def application_dirs() -> List[Path]:
    """Every folder macOS keeps applications in, as it lists them itself
    (``JARVIS_APP_DIRS``, os.pathsep-separated, adds to them)."""
    dirs: List[str] = []
    try:
        from Foundation import NSAllApplicationsDirectory, NSAllDomainsMask, NSSearchPathForDirectoriesInDomains

        dirs += [str(d) for d in NSSearchPathForDirectoriesInDomains(NSAllApplicationsDirectory, NSAllDomainsMask, True)]
    except Exception:  # noqa: BLE001 -- no Foundation: the settings alone
        logger.debug("[InstalledApps] application folders not asked of macOS", exc_info=True)
    extra = (os.environ.get("JARVIS_APP_DIRS") or "").strip()
    dirs += [d for d in extra.split(os.pathsep) if d.strip()] if extra else []
    return [Path(d).expanduser() for d in dict.fromkeys(dirs)]


def _bundle_names(bundle: Path) -> Tuple[str, ...]:
    names = [bundle.stem]
    try:
        from Foundation import NSBundle

        info = NSBundle.bundleWithPath_(str(bundle))
        info = info.infoDictionary() if info is not None else None
        for key in _BUNDLE_NAME_KEYS:
            value = info.get(key) if info is not None else None
            if value:
                names.append(str(value))
    except Exception:  # noqa: BLE001 -- a bundle that cannot be read is known by its file name
        pass
    return tuple(dict.fromkeys(n for n in names if n))


_lock = threading.Lock()
_cache: Tuple[Tuple[Tuple[str, float], ...], List[InstalledApp]] = ((), [])


def _stamp(dirs: List[Path]) -> Tuple[Tuple[str, float], ...]:
    out = []
    for d in dirs:
        try:
            out.append((str(d), d.stat().st_mtime))
        except OSError:
            continue
    return tuple(out)


def installed() -> List[InstalledApp]:
    """Every application bundle in the application folders (cached until a
    folder's contents change). BLOCKS briefly (a listing and the bundles'
    Info.plist on a change); call it off the event loop."""
    global _cache
    dirs = application_dirs()
    stamp = _stamp(dirs)
    with _lock:
        if stamp == _cache[0]:
            return _cache[1]
    apps: List[InstalledApp] = []
    for d, _ in stamp:
        try:
            entries = sorted(Path(d).iterdir())
        except OSError:
            continue
        apps += [InstalledApp(e, _bundle_names(e)) for e in entries if e.suffix == ".app"]
    with _lock:
        _cache = (stamp, apps)
    return apps


def _rank(name: str, candidates: List[Tuple[Path, Tuple[str, ...]]]) -> Optional[Path]:
    """The one rule (``action_contract``): the same name however split, else
    the shortest that holds every word asked."""
    from backend.core.action_contract import name_key, names_match

    wanted = name_key(name)
    if not wanted:
        return None
    exact = [p for p, names in candidates if any(name_key(n) == wanted for n in names)]
    if exact:
        return min(exact, key=lambda p: len(p.stem))
    holding = [(min(len(name_key(n)) for n in names if names_match(name, n)), p)
               for p, names in candidates if any(names_match(name, n) for n in names)]
    return min(holding)[1] if holding else None


def _running_bundles() -> List[Tuple[Path, Tuple[str, ...]]]:
    try:
        from backend.ghost_hands import running_apps

        out = []
        for app in running_apps.regular():
            url = app.bundleURL()
            if url is not None and url.path():
                out.append((Path(str(url.path())), tuple(running_apps.names_of(app))))
        return out
    except Exception:  # noqa: BLE001
        logger.debug("[InstalledApps] running apps not read", exc_info=True)
        return []


def find(name: str) -> Optional[Path]:
    """The bundle of the application the user called *name*: the running
    one, else an installed one. None when none is. NEVER raises. BLOCKS."""
    try:
        return _rank(name, _running_bundles()) or _rank(name, [(a.path, a.names) for a in installed()])
    except Exception:  # noqa: BLE001
        logger.debug("[InstalledApps] %r not resolved", name, exc_info=True)
        return None


__all__ = ["InstalledApp", "application_dirs", "find", "installed"]
