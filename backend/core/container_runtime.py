"""
container_runtime - Docker runs when a lane asks for it, never because JARVIS booted.

The kernel's resources phase used to start Docker Desktop on every boot
(``DockerDaemonManager``, auto-start defaulting on) although nothing on the
boot path runs a container: every lane that does -- the runtime sandbox, a
J-Prime container, the OpenHands sandbox, a cross-repo hybrid container --
shells out to ``docker`` when its own work begins. On 2026-10-19 09:24 the
boot started Docker Desktop at 88-90 % host RAM; its WSL integration fell
over (``write |1: The pipe is being closed``) and the memory guard tripped a
minute later.

So the decision is made in one place, and late:

* :func:`boot_auto_start` -- whether boot may start the daemon at all. Off by
  default (``JARVIS_DOCKER_AUTO_START``; the legacy ``DOCKER_AUTO_START=false``
  still opts out);
* :func:`daemon_responsive` -- the one probe: ``GET /_ping`` on the daemon's
  own endpoint (:func:`docker_endpoint`, :func:`ping`), starting no process.
  ``docker info`` made the CLI run every installed plugin to list it
  (``docker-scout`` reached 5,514 page-ins/s at boot on 2026-12-06, three
  times over); the CLI is run only for a host it alone can reach (``ssh://``,
  or tcp with TLS verification);
* :func:`require` -- a lane's explicit request, named by the lane. A running
  daemon is used as is; otherwise the process's registered PROVIDER starts it
  (the kernel registers its ``DockerDaemonManager.ensure_running``). A process
  with no provider -- an O+V organism in WSL, a test, a script -- gets the
  probe's honest answer and starts nothing.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import shutil
import socket
from typing import Awaitable, Callable, Mapping, Optional, Tuple

logger = logging.getLogger(__name__)

Provider = Callable[[str], Awaitable[bool]]
_provider: Optional[Provider] = None


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def boot_auto_start() -> bool:
    """May boot start the Docker daemon? Only when asked for by configuration."""
    return _env_bool("JARVIS_DOCKER_AUTO_START", False) and _env_bool("DOCKER_AUTO_START", True)


def probe_timeout_s() -> float:
    try:
        return max(0.5, float(os.environ.get("JARVIS_DOCKER_PROBE_TIMEOUT_S", "") or 5.0))
    except ValueError:
        return 5.0


def docker_binary() -> Optional[str]:
    return shutil.which(os.environ.get("JARVIS_DOCKER_BIN", "") or "docker")


_PING = b"GET /_ping HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n"

#: What a daemon that is simply not there looks like on each transport: the
#: pipe/socket file does not exist, or nothing accepts the connection. That is
#: a FINDING (stopped, or not installed) -- not a probe failure.
ABSENT_ERRORS = (FileNotFoundError, ConnectionRefusedError)


def _read_json(*parts: str):
    with open(os.path.join(*parts), encoding="utf-8") as stream:
        return json.load(stream)


def _context_host(env: Mapping[str, str], home: str) -> str:
    """The current Docker context's daemon address (``~/.docker``, read as
    files); "" for the default context or anything unreadable."""
    folder = env.get("DOCKER_CONFIG") or os.path.join(home, ".docker")
    try:
        name = env.get("DOCKER_CONTEXT") or _read_json(folder, "config.json").get("currentContext")
        if not name or name == "default":
            return ""
        digest = hashlib.sha256(name.encode()).hexdigest()
        return str(_read_json(folder, "contexts", "meta", digest, "meta.json")["Endpoints"]["docker"]["Host"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ""


def docker_endpoint(env: Optional[Mapping[str, str]] = None, home: Optional[str] = None) -> str:
    """The daemon endpoint the Docker CLI itself would use, as a URL:
    ``DOCKER_HOST``, else the current context, else the platform default (the
    named pipe on Windows; the first socket that exists elsewhere). Reads
    files: call it off the event loop."""
    env = os.environ if env is None else env
    home = home or os.path.expanduser("~")
    declared = (env.get("DOCKER_HOST") or "").strip() or _context_host(env, home)
    if declared:
        return declared
    if os.name == "nt":
        return "npipe:////./pipe/docker_engine"
    for path in ("/var/run/docker.sock", os.path.join(home, ".docker", "run", "docker.sock")):
        if os.path.exists(path):
            return "unix://" + path
    return "unix:///var/run/docker.sock"


def _needs_cli(endpoint: str, env: Mapping[str, str]) -> bool:
    """A host only the CLI can reach: ``ssh://``, or tcp with TLS verification."""
    scheme = endpoint.partition("://")[0]
    tls = (env.get("DOCKER_TLS_VERIFY") or "").strip() not in ("", "0")
    return scheme == "ssh" or (scheme == "tcp" and tls)


def _socket_for(endpoint: str) -> Tuple[socket.socket, object]:
    scheme, _, rest = endpoint.partition("://")
    if scheme == "unix":
        return socket.socket(socket.AF_UNIX, socket.SOCK_STREAM), rest
    if scheme == "tcp":
        host, _, port = rest.rstrip("/").rpartition(":")
        return socket.socket(socket.AF_INET, socket.SOCK_STREAM), (host, int(port))
    raise ValueError(f"unsupported DOCKER_HOST scheme: {endpoint}")


def ping(endpoint: str, timeout: float) -> bool:
    """``GET /_ping`` over the daemon's own transport: True on 200. Raises
    :data:`ABSENT_ERRORS` when no daemon is there, and other errors when the
    probe could not reach a verdict (timeout, bad endpoint). Blocks."""
    scheme, _, rest = endpoint.partition("://")
    if scheme == "npipe":
        # A Windows named pipe is a file: write the request, read the reply.
        with open(rest.replace("/", "\\"), "r+b", buffering=0) as stream:
            stream.write(_PING)
            return b" 200 " in stream.read(256)
    sock, address = _socket_for(endpoint)
    with sock:
        sock.settimeout(timeout)
        sock.connect(address)
        sock.sendall(_PING)
        return b" 200 " in sock.recv(256)


def _answers(timeout: float) -> Optional[bool]:
    """The socket probe's verdict; None when only the CLI can ask."""
    endpoint = docker_endpoint()
    if _needs_cli(endpoint, os.environ):
        return None
    try:
        return ping(endpoint, timeout)
    except ABSENT_ERRORS:
        return False


async def _cli_probe(timeout: float) -> bool:
    """``docker info`` (off the loop, bounded): only for a host the socket
    probe cannot reach."""
    binary = docker_binary()
    if binary is None:
        return False
    from backend.core.bounded_subprocess import run_bounded_async
    done = await run_bounded_async([binary, "info"], timeout=timeout, key="docker:probe")
    return done is not None and done.returncode == 0


async def daemon_responsive(timeout_s: Optional[float] = None) -> bool:
    """Does a Docker daemon answer now? Never starts one, never raises, and
    starts no process (``GET /_ping`` on :func:`docker_endpoint`, off the
    event loop), except for a host only the CLI can reach."""
    from backend.core.async_offload import call_off_loop
    timeout = timeout_s or probe_timeout_s()
    try:
        answer = await asyncio.wait_for(call_off_loop(_answers, timeout), timeout + 1.0)
        return answer if answer is not None else await _cli_probe(timeout)
    except Exception as exc:  # noqa: BLE001 -- no verdict is no daemon
        logger.debug("[ContainerRuntime] Docker probe: %s", exc)
        return False


def register_provider(provider: Optional[Provider]) -> None:
    """The process's way to START the daemon (None withdraws it)."""
    global _provider
    _provider = provider


def provider_registered() -> bool:
    return _provider is not None


async def require(requester: str) -> bool:
    """*requester* is about to run containers: True when a daemon answers,
    starting it through the registered provider if it must. Never raises."""
    if await daemon_responsive():
        return True
    provider = _provider
    if provider is None:
        logger.info("[ContainerRuntime] %s needs Docker; it is not running and this "
                    "process cannot start it", requester)
        return False
    try:
        return bool(await provider(requester))
    except Exception as exc:  # noqa: BLE001 -- the lane decides what an unavailable runtime means
        logger.warning("[ContainerRuntime] starting Docker for %s failed: %s", requester, exc)
        return False


__all__ = [
    "ABSENT_ERRORS", "boot_auto_start", "daemon_responsive", "docker_binary", "docker_endpoint", "ping",
    "probe_timeout_s",
    "provider_registered", "register_provider", "require",
]
