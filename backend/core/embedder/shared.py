"""The one embedder client of this process: ``shared.client()``.

Asking for it is cheap, also on an event loop: no disk is searched, no memory
read and no process started until someone asks it for vectors, and then on the
client's own thread. (The policy file is read if nobody in this process has yet.)

While a kernel runs, the embedder is the kernel's, whoever starts it: O+V
ending cannot take it from a voice turn. With no kernel it belongs to the
process that started it. Which of the two is asked again at every start.
"""
from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Optional, Tuple

from backend.core.embedder import policy, weights
from backend.core.embedder.client import BACKGROUND, INTERACTIVE, Client, Unavailable, room_for_it

#: The embedder's program, and the name its memory cost is kept under.
SERVICE = "backend.core.embedder.service"

_guard = threading.Lock()
_client: Optional[Client] = None


def where() -> Tuple[Path, int]:
    """The embedder's folder and whom it belongs to, now."""
    from backend.core import daemon_handover
    try:
        from backend.core import state_dirs
    except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
        from core import state_dirs  # type: ignore[no-redef]

    kernel = daemon_handover.kernel_holder()
    folder = state_dirs.get().runtime_dir / "embedder"
    return (folder / "standalone", os.getpid()) if kernel is None else (folder / "kernel", kernel)


async def admitted() -> Tuple[bool, str]:
    """May one be started? The memory verdict says, and the memory authority too where it runs: the
    kernel. ``may_load`` waits for one that is still to come, and elsewhere none ever does."""
    from backend.core import memory_budget_broker as authority

    allowed, why = await room_for_it()
    if not allowed or authority.get_memory_budget_broker() is None:
        return allowed, why
    return await authority.may_load(SERVICE)


def client() -> Client:
    """This process's client; Unavailable when the policy has no embedder."""
    global _client
    with _guard:
        if _client is None:
            how = policy.current()
            if how is None:
                raise Unavailable("the policy's embedder: section is switched off or unsound")
            _client = Client(how, where=where, model=lambda: weights.folder(how.weights_repo), admit=admitted)
        return _client


def _after_fork() -> None:
    """A forked child has the parent's client without its thread: it makes its own."""
    global _guard, _client
    _guard, _client = threading.Lock(), None


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_after_fork)

__all__ = ["BACKGROUND", "INTERACTIVE", "Unavailable", "client"]
