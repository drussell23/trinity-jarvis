"""google_api - Google's client libraries, asked about without importing, imported when a client is built.

Two modules that talk to Google (the workspace agent and the Docs client)
imported google-auth, google-auth-oauthlib and google-api-python-client at
module scope: about 2 s cold, holding the GIL, paid by anything that only
read the workspace agent's description or declared actions -- the planning
catalogue imports every agent module to read them (2026-11-26, d6's root
cause of a first planning turn stalling the loop). Here they are reached
through the one optional-dependency seam (``optional_dependencies``):

* :data:`AVAILABLE` asks the import system whether each library is
  INSTALLED (``find_spec``), without importing it. Only top-level package
  names are asked: ``find_spec`` of a dotted name imports its parents, and
  ``google_auth_oauthlib``'s own ``__init__`` imports its OAuth flow.
* :func:`libs` imports them on first use -- call it off the event loop, from
  the code that builds or refreshes a client -- once per process, as one
  namespace; :data:`SHEETS_AVAILABLE` / :func:`sheets` are the same for
  Google Sheets (gspread and service-account credentials; gspread's own
  import pulls in the OAuth flow).
* :func:`refresh_error` / :func:`http_error` are Google's exception types,
  for an ``except`` or ``isinstance`` that must not import anything when no
  Google call was made (a class nothing raises, where the libraries are not
  importable).
"""
from __future__ import annotations

import threading
from types import SimpleNamespace
from typing import Any, Dict, Optional, Tuple

from backend.core.optional_dependencies import get_optional_module, is_available

#: The packages that must be installed (asked without importing).
PACKAGES: Tuple[str, ...] = ("google.auth", "google.oauth2", "google_auth_oauthlib", "googleapiclient")

#: The modules a client uses, by the name :func:`libs` gives them.
MODULES: Dict[str, str] = {
    # A module's name under a key named "credentials": not a secret (the
    # secret scanner reads a high-entropy value under that word as one).
    "credentials": "google.oauth2.credentials",  # pragma: allowlist secret
    "requests": "google.auth.transport.requests",
    "exceptions": "google.auth.exceptions",
    "flow": "google_auth_oauthlib.flow",
    "discovery": "googleapiclient.discovery",
    "errors": "googleapiclient.errors",
}

#: Google Sheets: the packages, and the modules :func:`sheets` gives.
SHEETS_PACKAGES: Tuple[str, ...] = ("gspread", "google.oauth2")
SHEETS_MODULES: Dict[str, str] = {"gspread": "gspread", "service_account": "google.oauth2.service_account"}

#: Where a library is missing: what to install (said once, by the caller's ``note_missing``).
INSTALL = "google-auth google-auth-oauthlib google-auth-httplib2 google-api-python-client"

AVAILABLE: bool = all(is_available(name) for name in PACKAGES)
SHEETS_AVAILABLE: bool = all(is_available(name) for name in SHEETS_PACKAGES)

_loaded: Dict[str, SimpleNamespace] = {}
_lock = threading.Lock()


def _group(key: str, modules: Dict[str, str]) -> SimpleNamespace:
    """*modules* imported on the first call for *key* and kept, as one
    namespace; ImportError naming what is not importable (nothing kept)."""
    found = _loaded.get(key)
    if found is None:
        with _lock:
            found = _loaded.get(key)
            if found is None:
                imported = {name: get_optional_module(module) for name, module in modules.items()}
                missing = sorted(modules[name] for name, module in imported.items() if module is None)
                if missing:
                    raise ImportError(f"not importable here: {', '.join(missing)}")
                found = _loaded[key] = SimpleNamespace(**imported)
    return found


class _NeverRaised(Exception):
    """Stands for a Google exception type where Google's libraries cannot be
    imported: nothing raises it, so an ``except`` of it catches nothing."""


def libs() -> SimpleNamespace:
    """Google's client modules (``credentials``, ``requests``, ``exceptions``,
    ``flow``, ``discovery``, ``errors``), imported on the first call -- off the
    event loop -- and kept. Raises ImportError naming what is not importable."""
    return _group("client", MODULES)


def sheets() -> SimpleNamespace:
    """Google Sheets' modules (``gspread``, ``service_account``), as
    :func:`libs` gives the client's."""
    return _group("sheets", SHEETS_MODULES)


def _error(module: str, name: str) -> type:
    if not AVAILABLE:
        return _NeverRaised
    try:
        found: Any = getattr(getattr(libs(), module), name)
    except (ImportError, AttributeError):
        return _NeverRaised
    return found if isinstance(found, type) else _NeverRaised


def refresh_error() -> type:
    """``google.auth.exceptions.RefreshError`` (a type nothing raises where the
    libraries cannot be imported)."""
    return _error("exceptions", "RefreshError")


def http_error() -> type:
    """``googleapiclient.errors.HttpError`` (a type nothing raises where the
    libraries cannot be imported)."""
    return _error("errors", "HttpError")


def reset_for_tests() -> None:
    _loaded.clear()


__all__ = ["AVAILABLE", "INSTALL", "MODULES", "PACKAGES", "SHEETS_AVAILABLE", "SHEETS_MODULES", "SHEETS_PACKAGES",
           "http_error", "libs", "refresh_error", "reset_for_tests", "sheets"]
