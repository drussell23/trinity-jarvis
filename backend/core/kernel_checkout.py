"""kernel_checkout - is a JARVIS kernel running from this checkout?

The kernel's code is the checkout it was started from. Anything that would
change that checkout's files while it runs (a fast-forward of the branch it
has checked out) changes the code of a running kernel: modules imported
later come from a different commit than the ones already loaded, and the
hot-reload watcher restarts the backend under a conversation.

:func:`running_from` answers from the kernel's own record of the code it
runs (``kernel_runtime_identity``: pid and start time, checkout, boot
commit -- the record the git hook and every CLI read too). A kernel that
has not written one -- early in its boot, or code from before the record --
is answered for by the supervisor's lock state (``supervisor_singleton``:
pid, start time, working directory, command line). Never from a scan of the
process table.

Python 3.9+, ``from __future__ import annotations``.
"""
from __future__ import annotations

import os
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, Optional

KERNEL_SCRIPT = "unified_supervisor.py"


@dataclass(frozen=True)
class Holder:
    """The kernel that holds a checkout."""
    pid: int
    #: The checkout its code runs from; None when its record does not say
    #: (it is then taken to hold EVERY checkout: unknown is not "elsewhere").
    root: Optional[Path]

    def said(self) -> str:
        where = f"from {self.root}" if self.root is not None else "from a checkout its record does not name"
        return f"JARVIS kernel PID {self.pid} is running {where}"


def code_root(state: Mapping[str, Any]) -> Optional[Path]:
    """The checkout a supervisor's code runs from, by its record: the
    directory of the kernel script on its command line (resolved against its
    working directory), or None when the record does not name the script."""
    try:
        argv = shlex.split(str(state.get("command_line") or ""))
    except ValueError:
        return None
    script = next((a for a in argv if os.path.basename(a) == KERNEL_SCRIPT), None)
    if script is None:
        return None
    path = Path(script)
    if not path.is_absolute():
        cwd = str(state.get("working_dir") or "")
        if not cwd:
            return None
        path = Path(cwd) / path
    return Path(os.path.realpath(path)).parent


def _running_supervisor() -> Optional[Mapping[str, Any]]:
    from backend.core.supervisor_singleton import is_supervisor_running
    running, state = is_supervisor_running()
    return state if running and state else None


def running_from(root: Any) -> Optional[Holder]:
    """The kernel running from the checkout *root*, or None. A running
    kernel whose checkout cannot be told holds it too. When the supervisor's
    record itself cannot be read, None is NOT assumed: the error is raised
    for the caller to hold on (a landing is held, not risked)."""
    from backend.core import kernel_runtime_identity
    live = kernel_runtime_identity.read_live()      # IdentityUnknown is raised: held
    if live is not None:
        if os.path.realpath(str(root)) == live.checkout_root:
            return Holder(live.pid, Path(live.checkout_root))
        return None
    state = _running_supervisor()
    if state is None:
        return None
    pid = int(state.get("pid") or 0)
    held = code_root(state)
    if held is None:
        return Holder(pid, None)
    if os.path.realpath(str(root)) == str(held):
        return Holder(pid, held)
    return None


__all__ = ["Holder", "KERNEL_SCRIPT", "code_root", "running_from"]
