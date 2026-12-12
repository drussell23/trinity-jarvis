"""
gcp_auth - Google Cloud credentials and project without starting ``gcloud``.

The second live capture (2026-12-06) saw eight ``gcloud`` processes in the
first 25 seconds of boot, on a Mac already deep in swap, for a project whose
billing was disabled. None of them asked Google anything. Each one answered
"which project?" from gcloud's own local config:

* the kernel's config ran ``gcloud config get-value project`` three times
  (once per config it built);
* every Google client built without credentials (``compute_v1.InstancesClient()``
  and the rest) went through ``google.auth.default()``, which for a user
  login -- an application-default credentials file that names no project --
  runs ``gcloud config get project`` on every call, uncached.

That answer is in a file. This module reads it:

* :func:`project_id` -- the project from the environment, else from the
  active gcloud configuration's file (``[core] project``), as gcloud itself
  would resolve it;
* :func:`credentials` -- the credentials file (``GOOGLE_APPLICATION_CREDENTIALS``,
  else the application-default one) loaded with the public
  ``google.auth.load_credentials_from_file``, which starts nothing;
* :func:`client` -- builds a Google client with those credentials. With no
  credentials file there is nothing for gcloud to answer:
  ``google.auth.default()`` only asks it about that file, so the client is
  built as it always was.

Every Google client and every project lookup goes through here
(``tests/core/test_gcp_without_gcloud.py`` holds the code to that).
Cross-platform: the config folder is ``CLOUDSDK_CONFIG``, else ``%APPDATA%\\gcloud``
on Windows and ``~/.config/gcloud`` elsewhere -- where gcloud keeps it.
"""
from __future__ import annotations

import configparser
import logging
import os
from typing import Any, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: Where a project is declared in the environment, in the order honoured:
#: Google's own names first, then gcloud's override, then this repo's names.
_PROJECT_ENV = ("GOOGLE_CLOUD_PROJECT", "GCLOUD_PROJECT", "CLOUDSDK_CORE_PROJECT",
                "GCP_PROJECT", "GCP_PROJECT_ID")


def config_dir(env: Optional[Mapping[str, str]] = None) -> str:
    """gcloud's configuration folder, where gcloud itself keeps it."""
    env = os.environ if env is None else env
    if env.get("CLOUDSDK_CONFIG"):
        return env["CLOUDSDK_CONFIG"]
    if os.name == "nt":
        root = env.get("APPDATA") or os.path.join(env.get("SystemDrive", "C:"), "\\")
        return os.path.join(root, "gcloud")
    return os.path.join(os.path.expanduser("~"), ".config", "gcloud")


def _active_config(folder: str, env: Mapping[str, str]) -> str:
    named = (env.get("CLOUDSDK_ACTIVE_CONFIG_NAME") or "").strip()
    if named:
        return named
    try:
        with open(os.path.join(folder, "active_config"), encoding="utf-8") as stream:
            return stream.read().strip() or "default"
    except OSError:
        return "default"


def configured_project(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """The active gcloud configuration's ``[core] project``, read as a file."""
    env = os.environ if env is None else env
    folder = config_dir(env)
    parser = configparser.ConfigParser(interpolation=None)
    try:
        parser.read(os.path.join(folder, "configurations", "config_" + _active_config(folder, env)),
                    encoding="utf-8")
        return parser.get("core", "project", fallback="").strip() or None
    except configparser.Error as exc:
        logger.debug("[gcp_auth] gcloud configuration unreadable: %s", exc)
        return None


def project_id(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """The project: the environment's, else the active gcloud configuration's.
    Reads files; starts no process."""
    env = os.environ if env is None else env
    for name in _PROJECT_ENV:
        declared = (env.get(name) or "").strip()
        if declared:
            return declared
    return configured_project(env)


def credentials_file(env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """The credentials file google-auth would use, if there is one."""
    env = os.environ if env is None else env
    for path in (env.get("GOOGLE_APPLICATION_CREDENTIALS") or "",
                 os.path.join(config_dir(env), "application_default_credentials.json")):
        if path and os.path.isfile(path):
            return path
    return None


def credentials(scopes: Optional[Sequence[str]] = None) -> Tuple[Any, Optional[str]]:
    """``(credentials, project)`` like ``google.auth.default()``, without
    asking gcloud for the project. Raises what google-auth raises when there
    are no credentials at all."""
    import google.auth
    path = credentials_file()
    if path is None:
        creds, project = google.auth.default(scopes=scopes)    # no file: gcloud is never asked
    else:
        creds, project = google.auth.load_credentials_from_file(path, scopes=scopes)
    return creds, project or project_id()


def client(cls: Any, **options: Any) -> Any:
    """``cls(**options)`` -- a Google client -- with credentials that did
    not ask gcloud for the project. Blocks on a file read: build clients off
    the event loop, as before."""
    if "credentials" not in options and credentials_file() is not None:
        options["credentials"] = credentials()[0]
    return cls(**options)


__all__ = ["client", "config_dir", "configured_project", "credentials", "credentials_file", "project_id"]
