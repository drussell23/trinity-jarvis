"""spine_replay - ``/replay <id>``: everything the event spine kept about one finding, incident or operation.

  /replay o-82       every kept event about operation o-82, oldest first:
                     when, who said it, and the sentence
  /replay f-12       the same for a finding (and i-N for an incident)

The verb is ``replay_repl``'s (which also browses recorded sessions); an
argument written as an identifier of the stream is answered here. It reads
the ring (``backend.core.event_spine``); it starts nothing and changes
nothing. An identifier the ring no longer keeps is said as such.
"""
from __future__ import annotations

import time
from typing import Any, Mapping, Sequence, Tuple


def is_id(word: Any) -> bool:
    from backend.core import event_spine
    return event_spine.is_id(word)


def render(ref: str, events: Sequence[Mapping[str, Any]]) -> str:
    """*events* (all about *ref*) as lines: local time, who, the sentence."""
    from backend.core import event_spine
    if not events:
        return f"  {ref}: nothing is kept about it (never published here, or older than the ring keeps)"
    lines = [f"  {ref}: {len(events)} event(s)"]
    for event in events:
        at = event.get("at")
        when = time.strftime("%H:%M:%S", time.localtime(at)) if isinstance(at, (int, float)) else "--:--:--"
        lines.append(f"    {when}  {event_spine.log_line(event)}")
    return "\n".join(lines)


def answer(ref: str) -> Tuple[bool, str]:
    """``(ok, text)`` for ``/replay <ref>``. NEVER raises. BLOCKS on the
    ring's files (the REPL dispatches verbs off the loop)."""
    try:
        from backend.core import event_spine
        return True, render(ref, event_spine.find(ref))
    except Exception as exc:  # noqa: BLE001 -- a verb answers, it does not raise
        return False, f"  /replay: the event ring could not be read: {exc}"


__all__ = ["answer", "is_id", "render"]
