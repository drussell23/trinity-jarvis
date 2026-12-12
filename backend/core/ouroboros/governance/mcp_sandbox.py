"""The environment an MCP server process is allowed to see.

An MCP server is someone else's code. It used to inherit ``os.environ``, so
every server received every credential the organism held. Now it receives a
short allowlist of harmless host values, a private ``HOME`` and working
directory, and whatever its own config entry names explicitly.

This isolates the ENVIRONMENT, not the filesystem: a process running as the
same user can still read the user's files. A server that must not be able to
do that belongs in a container, as ``scripts/mcp/gods_eye_view.sh`` does.

Pure apart from creating the private directory. Imports only the stdlib.
"""
from __future__ import annotations

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
import os
import re
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple

#: The only host values a server inherits. Nothing here should ever hold a
#: secret. Adding a name is a security decision.
INHERITED_ENV: Tuple[str, ...] = (
    "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ",
    "SYSTEMROOT", "WINDIR", "PATHEXT", "COMSPEC",
)

_CREDENTIAL_NAME_RE = re.compile(
    r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|AUTH|COOKIE|SESSION|PRIVATE", re.IGNORECASE,
)
_UNSAFE_NAME_RE = re.compile(r"[^A-Za-z0-9_.-]")


class SandboxRefused(Exception):
    """The server's config asks for something its trust level does not allow."""


def sandbox_home(server_name: str) -> Path:
    """A private ``HOME`` for one server, created with mode 0700.

    ``JARVIS_MCP_SANDBOX_DIR`` overrides the parent (default
    ``~/.jarvis/mcp_sandbox``). ``HOME`` matters as much as the variables:
    tools read credentials from dotfiles found through it.
    """
    parent = Path(os.environ.get("JARVIS_MCP_SANDBOX_DIR", "").strip()
                  or _state_dirs().data_dir / "mcp_sandbox")
    home = parent / (_UNSAFE_NAME_RE.sub("_", server_name) or "server")
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    home.chmod(0o700)
    return home


def build_sterile_env(
    server_name: str,
    declared: Mapping[str, str],
    *,
    untrusted: bool = False,
    host_env: Optional[Mapping[str, str]] = None,
) -> Tuple[Dict[str, str], Path]:
    """``(env, home)`` for a server process. Never reads a secret from the host.

    ``declared`` is the server's ``env:`` block. An ``untrusted`` server may
    not be given anything shaped like a credential; the caller must not start
    it when this raises :class:`SandboxRefused`.
    """
    if untrusted:
        refused = sorted(n for n in declared if _CREDENTIAL_NAME_RE.search(n))
        if refused:
            raise SandboxRefused(
                f"untrusted server {server_name!r} may not receive {refused}")
    source = os.environ if host_env is None else host_env
    env = {name: source[name] for name in INHERITED_ENV if name in source}
    env.update(declared)
    home = sandbox_home(server_name)
    # Set last, so a server's config cannot point itself back at the real ones.
    for name in ("HOME", "USERPROFILE", "TMPDIR", "TEMP", "TMP"):
        env[name] = str(home)
    return env, home
