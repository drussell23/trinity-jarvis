"""bracket -- the screen gate's before and after marks for a look: the window's security state.

The screen gate's ``toctou_generation_check`` refuses a picture whose mark changed while it was
being checked. This stage used to mark a picture by its frame number, so any new pixels in the
tens of milliseconds the window's controls take to read refused it. At the display's refresh
(#71353) a window that is moving always has new pixels: the first change of the 2026-12-15 burst
was refused that way. New pixels are not a security change.

So a look's picture is bracketed by two readings of the window (:func:`state`): its password
fields (each one, where it is, whether it has the keyboard focus), whether the keyboard is in
secure entry, its app, its window, a sheet, a menu, its page. Focus moving between ordinary
fields is not a security change. The facts are read, THEN the newest kept frame is
taken and its crops cut, THEN the facts are read again. The marks are ``(stream epoch, digest of
the state)`` before and after; the gate's check holds only when they are equal.

Why that covers the picture: the frame taken is the newest at a moment after the first reading
ended. If it arrived after the first reading began, it was captured between the readings. If it
arrived before, no newer frame came in until it was taken, so the screen did not change from its
capture through the first reading. Either way the state when it was captured is a state the two
equal readings bracket. What is left is what the frame-number mark left too: a change shown and
gone within the bracket, and a frame's few milliseconds between capture and arrival.

Nothing a person typed is in the state (no label, no value, no caret): text changing is not a
security change, and the digest is all that is kept.
"""
from __future__ import annotations

import dataclasses
import hashlib
import json
from typing import Any, Mapping, Optional, Sequence, Tuple

Mark = Tuple[int, int]

def _guarded(element: Mapping[str, Any]) -> Tuple[bool, str]:
    """One password field: whether it has the keyboard focus, and where it is. Never its label,
    its value or its caret."""
    return bool(element.get("focused")), json.dumps(element.get("frame"), sort_keys=True, default=str)


def _guarded_all(view: Mapping[str, Any]) -> Tuple[Tuple[bool, str], ...]:
    elements = view.get("elements")
    found = (e for e in elements if isinstance(e, Mapping) and e.get("secure")) if isinstance(elements, list) else ()
    return tuple(sorted(_guarded(e) for e in found))


def state(facts: Any) -> Tuple[Any, ...]:
    """The window's security state from one reading (``FrameFacts`` without pictures or marks).
    An unreadable view is a state too (the gate's own check refuses it, under its own reason)."""
    view = facts.ax_view if isinstance(facts.ax_view, Mapping) else {}
    window = tuple(str(view.get(key) or "") for key in ("ok", "truncated", "window_id", "dialog", "url"))
    return (window, "menu" in view, _guarded_all(view), str(getattr(facts.secure_input, "enabled", None)),
            str(facts.bundle_id or ""))


def mark(epoch: int, facts: Any) -> Mark:
    """``(stream epoch, digest of the window's security state)``."""
    said = json.dumps(state(facts), sort_keys=True, default=str).encode()
    return int(epoch), int.from_bytes(hashlib.blake2b(said, digest_size=8).digest(), "big")


def for_gate(after: Any, images: Sequence[bytes], before: Mark, after_mark: Optional[Mark],
             regions: Sequence[Any] = ()) -> Any:
    """The facts the gate is asked with: the second reading, the crops (and where on screen each
    was cut, ``[x, y, w, h]`` in points), the two marks. No mark after (the newest frame could not
    be taken) is unknown, which the gate refuses."""
    return dataclasses.replace(after, images=list(images), regions=list(regions), mark_before=before,
                               mark_after=after_mark)


__all__ = ["Mark", "for_gate", "mark", "state"]
