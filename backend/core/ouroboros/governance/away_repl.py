"""``/away`` -- what O+V landed, held and undid while no terminal was attached.

  /away    the last time you were away (or, while you still are, so far): how
           long, and each operation that landed, was held for a restart or was
           undone, with the commands that ask why or take it back

It reads the event journal and the one small file that says when the last
absence was (``ui.cockpit_away``). It changes nothing.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

__verb_help__ = {"away": "what landed, was held or was undone while you were away"}


@dataclass(frozen=True)
class AwayDispatchResult:
    ok: bool
    text: str
    matched: bool = True


def _line(item) -> str:
    from backend.core.ouroboros.ui import cockpit_away
    offered = f"/undo {item.ref} · /why {item.ref}" if item.kind == cockpit_away.LANDED else f"/why {item.ref}"
    return "  ".join(part for part in (f"  {item.ref}", item.kind, item.say, offered) if part)


def render(path: Optional[Path] = None, now: Optional[float] = None) -> str:
    """The last absence, listed. BLOCKS."""
    from backend.core.ouroboros.ui import cockpit_away
    from backend.core.ouroboros.ui.cockpit_blocks import duration
    absence = cockpit_away.last_absence(path)
    if absence is None:
        return "/away: no time away has been noted yet"
    away = cockpit_away.told_of(absence, time.time() if now is None else now)
    lines: List[str] = [f"/away: {'gone' if absence.back_at is None else 'you were away'} {duration(away.seconds)}"]
    lines += [_line(item) for item in away.items] or ["  nothing landed, was held or was undone"]
    if away.lost:
        lines.append(f"  {away.lost} event(s) were already gone from the journal, so there may be more")
    return "\n".join(lines)


def dispatch_away_command(line: str) -> AwayDispatchResult:
    """List what happened while no terminal was attached."""
    if len(str(line or "").split()) > 1:
        return AwayDispatchResult(False, "usage: /away")
    try:
        return AwayDispatchResult(True, render())
    except Exception as exc:  # noqa: BLE001
        return AwayDispatchResult(False, f"/away could not be read ({type(exc).__name__})")


__all__ = ["AwayDispatchResult", "dispatch_away_command", "render"]
