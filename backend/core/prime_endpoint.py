"""
prime_endpoint - where the Mind (J-Prime) is, one answer.

Three clients located it three ways (boot of 2026-11-11, this Mac, with
``JARVIS_PRIME_URL=http://localhost:11434`` in ``.env``):

* ``prime_client`` parsed ``JARVIS_PRIME_URL``            -> localhost:11434  (serving)
* ``mind_client`` read ``JARVIS_PRIME_HOST`` / ``_PORT``  -> localhost:8000   (nothing there)
* ``unified_model_serving`` read ``JARVIS_PRIME_API_URL`` -> localhost:8000   (nothing there)

So one log line said "JARVIS-Prime (Mind) connected", the model server said
"No Prime model available - using Claude-only mode", the only provider left
had no credit, and the flight check reported ``not ready: Answering`` -- with
the local model up the whole time. The same disease ``trinity_repos`` cured
for repository paths.

Resolution -- every historical name, the first that is set wins:

1. ``JARVIS_PRIME_URL``                (the supervisor propagates it; ``.env``)
2. ``JARVIS_PRIME_API_URL``            (the model server's own name)
3. ``JARVIS_INVINCIBLE_NODE_IP`` / ``_PORT``   (a GCP node the supervisor started)
4. ``JARVIS_PRIME_HOST`` / ``JARVIS_PRIME_PORT``
5. ``JARVIS_LOCAL_MODEL_BASE_URL``     (the local lane's base URL)
6. ``localhost`` and J-Prime's own port

Read at call time, never cached: the supervisor sets these while it runs
(a cloud node coming up), and a client built afterwards must see the change.
Python 3.9+. NEVER raises.
"""
from __future__ import annotations

import logging
import os
from typing import Optional, Tuple
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

#: J-Prime's own listening port (llama-server; docs/BRINGUP_WINDOWS_WSL2.md).
JPRIME_PORT = 8000

#: Full-URL names, in precedence order.
_URL_VARS: Tuple[str, ...] = ("JARVIS_PRIME_URL", "JARVIS_PRIME_API_URL")
#: Consulted after the host/port names: the local lane's base URL.
_LATE_URL_VARS: Tuple[str, ...] = ("JARVIS_LOCAL_MODEL_BASE_URL",)


def _usable(port: Optional[int]) -> Optional[int]:
    """*port* when a client may dial it; privileged / sentinel ports are not."""
    return port if port is not None and 1024 <= port <= 65535 else None


def _url_port(url) -> Optional[int]:
    try:
        return url.port
    except ValueError:              # "host:notaport"
        return None


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


def _parsed(names: Tuple[str, ...]):
    """The first of *names* that holds a URL with a host, parsed; else None."""
    for name in names:
        raw = _env(name)
        if not raw:
            continue
        try:
            url = urlparse(raw if "//" in raw else f"//{raw}")
        except ValueError:
            continue
        if url.hostname:
            return name, url
    return None


def _port_from(name: str) -> Optional[int]:
    raw = _env(name)
    if not raw:
        return None
    try:
        return _usable(int(raw))
    except ValueError:
        return None


def prime_host() -> str:
    found = _parsed(_URL_VARS)
    if found:
        return found[1].hostname or "localhost"
    for name in ("JARVIS_INVINCIBLE_NODE_IP", "JARVIS_PRIME_HOST"):
        if _env(name):
            return _env(name)
    found = _parsed(_LATE_URL_VARS)
    return (found[1].hostname if found else None) or "localhost"


def prime_source() -> str:
    """The variable that supplied the host -- what an operator has to
    change to move the Mind -- or ``"default"`` when none is set."""
    found = _parsed(_URL_VARS)
    if found:
        return found[0]
    for name in ("JARVIS_INVINCIBLE_NODE_IP", "JARVIS_PRIME_HOST"):
        if _env(name):
            return name
    found = _parsed(_LATE_URL_VARS)
    return found[0] if found else "default"


def prime_configured() -> bool:
    """Whether anything declares where the Mind is. False means the address
    is the default (this host, J-Prime's port): a guess, not a declaration --
    a client may choose not to poll a guess. A bare
    ``JARVIS_PRIME_HOST=localhost`` restates the default and declares nothing."""
    source = prime_source()
    if source == "default":
        return False
    return not (source == "JARVIS_PRIME_HOST" and prime_host() == "localhost")


def prime_port() -> int:
    found = _parsed(_URL_VARS)
    if found:
        name, url = found
        port = _usable(_url_port(url))
        if port is not None:
            return port
        if _url_port(url) is not None:
            logger.warning("[PrimeEndpoint] %s port %s is outside 1024-65535; looking further",
                           name, _url_port(url))
    for name in ("JARVIS_INVINCIBLE_NODE_PORT", "JARVIS_PRIME_PORT"):
        port = _port_from(name)
        if port is not None:
            return port
    found = _parsed(_LATE_URL_VARS)
    port = _usable(_url_port(found[1])) if found else None
    return port if port is not None else JPRIME_PORT


def prime_scheme() -> str:
    """The scheme of the source that supplied the host: ``https`` only when
    that configured URL says so (a Cloud Run endpoint). A bare host/IP name
    carries no scheme and is plain http."""
    found = _parsed(_URL_VARS)
    if found is None and not any(_env(n) for n in ("JARVIS_INVINCIBLE_NODE_IP", "JARVIS_PRIME_HOST")):
        found = _parsed(_LATE_URL_VARS)
    if found and found[1].scheme in ("http", "https"):
        return found[1].scheme
    return "http"


def prime_base_url() -> str:
    """``scheme://host:port`` of the Mind, no trailing slash."""
    return f"{prime_scheme()}://{prime_host()}:{prime_port()}"


__all__ = ["JPRIME_PORT", "prime_base_url", "prime_configured", "prime_host", "prime_port",
           "prime_scheme", "prime_source"]
