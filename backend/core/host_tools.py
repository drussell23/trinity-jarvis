"""
host_tools - where this machine's command-line tools are.

WHY
---
A tool installed by a package manager lives under that manager's prefix, and
the prefix belongs to the machine: ``/opt/homebrew`` on Apple-silicon
Homebrew, ``/usr/local`` on Intel Homebrew, elsewhere for MacPorts, Nix or a
hand install. The code named those prefixes itself (``/opt/homebrew/bin/yabai``
in some thirty places; desktop_distribution.md D7, section 6.3), so a machine
laid out any other way had tools JARVIS could not find, and a downloadable
JARVIS would have carried its author's machine.

The user's own answer to "where are my tools?" is their ``PATH``. A process
started from their shell has it. A process started by launchd or another
service manager does not -- it gets ``/usr/bin:/bin:/usr/sbin:/sbin`` -- which
is why the prefixes were written in. The fix for that is at the launcher:
whoever writes a service definition gives the service the PATH of the user
installing it (:func:`service_path`), so the tools it finds are the ones that
user would find.

WHAT
----
* :func:`search_path` -- this process's PATH as a list: absolute folders only
  (a relative entry would depend on the working folder), each once, in order.
* :func:`find_tool` -- one executable: the tool's own override when one is set
  (``YABAI_PATH`` and the like, the existing per-tool convention) and names an
  executable, else the first match on :func:`search_path`. None when neither
  has it: the caller says the tool is missing, it never guesses a prefix.
* :func:`service_path` -- the PATH string to write into a service definition:
  the folders the service itself needs first (its venv's ``bin``), then this
  process's :func:`search_path`.

* :func:`system_prefix` -- where system-wide, locally installed software goes
  (``/usr/local`` on macOS and under the Linux FHS; ``JARVIS_SYSTEM_PREFIX``
  overrides). The one place that prefix is written: installers and the
  service units JARVIS generates take it from here (:func:`system_prefix_shell`
  for a script that runs on another host and decides there). Not for security
  roots -- the voice-unlock helpers live at fixed, root-owned paths that no
  environment may move.

Standard library only; nothing here starts a process. Runnable as a file for
programs that cannot import it: ``python3 -I backend/core/host_tools.py
--system-prefix`` (scripts/lib/system_prefix.sh).
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path
from typing import List, Mapping, Optional, Sequence, Union

PathLike = Union[str, Path]


def search_path(env: Optional[Mapping[str, str]] = None) -> List[str]:
    """This process's (or *env*'s) PATH: absolute folders, each once, in order."""
    raw = (os.environ if env is None else env).get("PATH", "") or ""
    out: List[str] = []
    for entry in raw.split(os.pathsep):
        entry = entry.strip()
        if entry and os.path.isabs(entry):
            entry = os.path.normpath(entry)
            if entry not in out:
                out.append(entry)
    return out


def _executable(path: str) -> bool:
    return os.path.isfile(path) and os.access(path, os.X_OK)


def find_tool(name: str, *, override: Union[None, str, Sequence[str]] = None,
              env: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Where the executable *name* is, or None.

    *override* names the tool's own variable, or several in order (for
    example ``("JARVIS_YABAI_PATH", "YABAI_PATH")``): the first set to an
    executable wins; one set to anything else is ignored, as a missing tool
    would be, rather than trusted. Then the first *name* on
    :func:`search_path`. Never raises."""
    source = os.environ if env is None else env
    names = (override,) if isinstance(override, str) else tuple(override or ())
    try:
        for var in names:
            explicit = os.path.expanduser((source.get(var) or "").strip())
            if explicit and _executable(explicit):
                return explicit
        found = shutil.which(name, path=os.pathsep.join(search_path(source)))
        return found if found and _executable(found) else None
    except (OSError, ValueError):
        return None


def service_path(*first: PathLike, env: Optional[Mapping[str, str]] = None) -> str:
    """The PATH for a service this process defines (launchd, systemd): *first*
    (the folders the service needs before anything else), then this process's
    own :func:`search_path` -- the installing user's tools, which the service
    manager would not otherwise give it."""
    out: List[str] = []
    for entry in [str(p) for p in first] + search_path(env):
        entry = os.path.normpath(entry) if entry else entry
        if entry and os.path.isabs(entry) and entry not in out:
            out.append(entry)
    return os.pathsep.join(out)


#: The OS's prefix for system-wide software installed locally (macOS, and the
#: Linux Filesystem Hierarchy Standard alike) -- not a package manager's.
DEFAULT_SYSTEM_PREFIX = "/usr/local"
SYSTEM_PREFIX_ENV = "JARVIS_SYSTEM_PREFIX"


def system_prefix(env: Optional[Mapping[str, str]] = None) -> str:
    """Where this machine installs system-wide software: ``JARVIS_SYSTEM_PREFIX``
    when it is an absolute path, else :data:`DEFAULT_SYSTEM_PREFIX`."""
    raw = ((os.environ if env is None else env).get(SYSTEM_PREFIX_ENV) or "").strip()
    if raw and os.path.isabs(raw) and "\n" not in raw:
        return os.path.normpath(raw)
    return DEFAULT_SYSTEM_PREFIX


def system_prefix_shell() -> str:
    """The prefix as a POSIX shell expression, for a script JARVIS writes that
    runs on ANOTHER host (a VM's startup script): decided there, when it runs,
    from that host's ``JARVIS_SYSTEM_PREFIX``, else the default."""
    return "${%s:-%s}" % (SYSTEM_PREFIX_ENV, DEFAULT_SYSTEM_PREFIX)


def main(argv: Optional[List[str]] = None) -> int:
    """``python3 host_tools.py --system-prefix``: print :func:`system_prefix`."""
    import sys
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--system-prefix"]:
        print(system_prefix())
        return 0
    print("usage: host_tools.py --system-prefix", file=sys.stderr)
    return 2


__all__ = ["DEFAULT_SYSTEM_PREFIX", "SYSTEM_PREFIX_ENV", "find_tool", "search_path", "service_path",
           "system_prefix", "system_prefix_shell", "main"]


if __name__ == "__main__":
    raise SystemExit(main())
