"""``/backlog``: the one queue of goals waiting for O+V (cockpit spec §9).

    /backlog                     how many wait, how many intake has taken, and
                                 the waiting goals, oldest first
    /backlog auto-proposed ...   review what O+V proposed for itself
                                 (``backlog_auto_proposed_repl``)

Reads ``backlog_store.view`` -- the same reading as the cockpit's "N in
backlog" -- and changes nothing. The auto-proposed review is registered as
``/backlog_auto_proposed``, a line its own parser does not accept, so it was
out of reach; here it is reached by the line its help has always shown.
"""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List, Mapping, Optional

from backend.core.ouroboros.governance import backlog_store

_VERB = "/backlog"
_LISTS = frozenset({"", "list"})
_MAX_SAID = 100           # a goal's own words, cut for one line of a terminal

_HELP = (
    "  /backlog                     the goals waiting for O+V, oldest first\n"
    "  /backlog auto-proposed ...   review what O+V proposed for itself\n"
)


@dataclass(frozen=True)
class BacklogDispatchResult:
    ok: bool
    text: str
    matched: bool = True


def _said(entry: Mapping[str, Any]) -> str:
    """One waiting goal on one line: its own words, then who filed it."""
    words = " ".join(str(entry.get("description") or entry.get("task_id") or "").split())
    words = words if len(words) <= _MAX_SAID else words[:_MAX_SAID - 1].rstrip() + "…"
    source = str(entry.get("source") or "").strip()
    return f"  - {words}" + (f"  ({source})" if source else "")


def render(seen: Mapping[str, Any]) -> str:
    """What :func:`backlog_store.view` saw, as the lines ``/backlog`` says."""
    waiting: List[Mapping[str, Any]] = list(seen.get("waiting") or [])
    head = f"  {int(seen.get('pending') or 0)} in backlog · {int(seen.get('in_progress') or 0)} taken by intake"
    return "\n".join([head] + [_said(entry) for entry in waiting]) + "\n"


def _auto_proposed(line: str, root: Optional[os.PathLike]) -> BacklogDispatchResult:
    from backend.core.ouroboros.governance.backlog_auto_proposed_repl import dispatch_backlog_auto_proposed_command
    got = dispatch_backlog_auto_proposed_command(line, project_root=Path(root) if root is not None else None)
    return BacklogDispatchResult(ok=bool(got.ok), text=str(got.text), matched=bool(got.matched))


def answer(line: str, project_root: Optional[os.PathLike] = None) -> BacklogDispatchResult:
    """What ``/backlog ...`` says for the checkout at *project_root*
    (default: the working folder). BLOCKS: one small file is read."""
    parts = (line or "").split()
    if not parts or parts[0].lower() not in (_VERB, _VERB[1:]):
        return BacklogDispatchResult(ok=False, text="", matched=False)
    head = parts[1].lower() if len(parts) > 1 else ""
    if head == "auto-proposed":
        return _auto_proposed(" ".join([_VERB] + parts[1:]), project_root)
    if head in ("help", "?"):
        return BacklogDispatchResult(ok=True, text=_HELP)
    if head not in _LISTS:
        return BacklogDispatchResult(ok=False, text=f"  /backlog: unknown subcommand {head!r}.\n" + _HELP)
    return BacklogDispatchResult(ok=True, text=render(backlog_store.view(backlog_store.default_path(project_root))))


async def dispatch_backlog_command(line: str, *, project_root: Optional[os.PathLike] = None) -> BacklogDispatchResult:
    """Show the goals waiting for O+V, and review what O+V proposed for itself."""
    return await asyncio.to_thread(answer, line, project_root)


__all__ = ["BacklogDispatchResult", "answer", "dispatch_backlog_command", "render"]
