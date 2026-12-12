"""Is the vision loop getting anywhere?

The loop used to judge progress by whether its last few actions changed
pixels anywhere on the screen. A ticking menu-bar clock was progress; a
blinking caret was progress; two screens alternating forever (a menu opened,
closed, opened) was progress; a page that was still loading was a stall.

Here a screen's state is a :class:`Signature` of two parts:

- a difference hash of the TARGET window only (the front window the loop
  acts in, the menu bar cut away), compared with a tolerance so a caret's
  blink is the same screen;
- a fingerprint of the window's structure through Accessibility (its title,
  the page's origin, the focused control's kind, place and the LENGTH of
  what it holds -- never the words in a field -- how many controls can be
  used, and the state of each control that can be pressed or selected: a
  checkbox ticked, a tab chosen), which tells apart what the hash may not:
  one more character typed, a small control toggled.

:class:`Progress` keeps the recent states. It sees a stall (A-A-A) and a
cycle (A-B-A-B), and a step that changed nothing, or whose actuator said it
may have been ignored, or that the window moved under it. Its first verdict
on such a turn is a PIVOT: the loop is told exactly which way of acting on
which target got nowhere and which ways remain. A second is a HALT,
``loop_stagnated``. A page that says it is busy is given one bounded settle
re-check (:func:`settle_while_busy`) before any of this is judged.

Thresholds come from the policy (``vision_loop.stagnation``). Nothing here
touches the desktop: the loop hands it pictures and views.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Set, Tuple

logger = logging.getLogger(__name__)

STALLED = "stalled"
CYCLING = "cycling"
GO, PIVOT, HALT = "go", "pivot", "halt"
#: The kind of a halt, as the loop reports it.
LOOP_STAGNATED = "loop_stagnated"

#: Ways of acting on a target (an action's *modality*).
POINTER, AX_PRESS, KEYBOARD = "pointer", "ax_press", "keyboard"
MODALITIES = (POINTER, AX_PRESS, KEYBOARD)
#: What an actuator says when a step may not have landed (cursor_free).
FLAGGED = ("may_be_ignored", "window_drifted", "off_space", "covered")


# ------------------------------------------------------------------ policy
def policy() -> Dict[str, Any]:
    """``vision_loop.stagnation`` from the policy. Raises when it is missing
    or malformed: the loop then says it cannot judge progress, never guesses."""
    from backend.core import policy_file

    # The policy file parsed once per change (policy_file), never per call.
    section = policy_file.section("vision_loop")
    found = dict(section.get("stagnation") or {})
    for key in ("stall_repeats", "cycle_repeats", "frame_grid", "same_frame_max_fraction",
                "menu_bar_fallback_pt", "busy_settle_max_s", "busy_poll_first_s", "settle_max_s"):
        if key not in found:
            raise ValueError(f"vision_loop.stagnation.{key} is not in the policy")
    cols, rows = (int(v) for v in found["frame_grid"])
    if cols < 2 or rows < 1 or int(found["stall_repeats"]) < 2 or int(found["cycle_repeats"]) < 2:
        raise ValueError("vision_loop.stagnation is malformed")
    return found


# ------------------------------------------------------------------ a screen's state
@dataclass(frozen=True)
class Signature:
    """One screen state: the target window's hash (None: not seen) with how
    many bits it has, its structure's fingerprint ("" when it could not be
    read), and whether the app said it was busy."""

    frame: Optional[int]
    bits: int = 0
    ax: str = ""
    busy: bool = False

    @property
    def known(self) -> bool:
        return self.frame is not None or bool(self.ax)


def same(a: Optional[Signature], b: Optional[Signature], max_fraction: float) -> Optional[bool]:
    """Are *a* and *b* the same screen? None when that cannot be told (a part
    known on one side only is not compared; nothing comparable: None)."""
    if a is None or b is None:
        return None
    told = False
    if a.frame is not None and b.frame is not None and a.bits == b.bits and a.bits:
        told = True
        if bin(a.frame ^ b.frame).count("1") > max_fraction * a.bits:
            return False
    if a.ax and b.ax:
        told = True
        if a.ax != b.ax:
            return False
    return True if told else None


def menu_bar_points(fallback: float) -> float:
    """The menu bar's height on the main screen, in points (asked of AppKit:
    a notched screen's is taller); *fallback* when it cannot be asked."""
    try:
        from AppKit import NSScreen  # type: ignore[import-not-found]
        screen = NSScreen.mainScreen()
        whole, visible = screen.frame(), screen.visibleFrame()
        top = float(whole.size.height) - float(visible.origin.y + visible.size.height)
        return top if top > 0 else float(fallback)
    except Exception:  # noqa: BLE001 -- not macOS, or AppKit not loadable
        return float(fallback)


def target_window(seen: Optional[Sequence[Mapping[str, Any]]]) -> Optional[Mapping[str, Any]]:
    """The front window of the ordinary layer (``cursor_free.look``'s list is
    front to back), or None."""
    for window in seen or ():
        frame = window.get("frame")
        if int(window.get("layer", 0) or 0) == 0 and float(window.get("alpha", 1) or 0) > 0 and frame \
                and len(frame) == 4 and float(frame[2]) > 0 and float(frame[3]) > 0:
            return window
    return None


def crop_box(window: Optional[Mapping[str, Any]], scale: Optional[Tuple[float, float]], size: Tuple[int, int],
             menu_bar_pt: float) -> Optional[Tuple[int, int, int, int]]:
    """*window*'s frame (global points) in the picture's pixels (*scale* is
    points per pixel), below the menu bar and inside the picture; None when
    there is nothing left to compare."""
    if window is None or not scale or scale[0] <= 0 or scale[1] <= 0:
        return None
    x, y, w, h = (float(v) for v in window["frame"])
    top = max(y, menu_bar_pt)
    left, right = max(0, int(x / scale[0])), min(size[0], int((x + w) / scale[0]))
    upper, lower = max(0, int(top / scale[1])), min(size[1], int((y + h) / scale[1]))
    return (left, upper, right, lower) if right - left >= 2 and lower - upper >= 2 else None


def frame_hash(png_b64: str, box: Optional[Tuple[int, int, int, int]], grid: Sequence[int],
               skip_top_px: int = 0) -> Tuple[Optional[int], int]:
    """A difference hash of *box* of the picture (the whole picture below
    *skip_top_px* when there is no box): ``(hash, bits)``, or ``(None, 0)``
    when the picture cannot be read. CPU work: call it off the loop."""
    try:
        from PIL import Image
        image = Image.open(io.BytesIO(base64.b64decode(png_b64))).convert("L")
        if box is not None:
            image = image.crop(box)
        elif skip_top_px > 0 and image.height > skip_top_px + 2:
            image = image.crop((0, skip_top_px, image.width, image.height))
        cols, rows = int(grid[0]), int(grid[1])
        small = image.resize((cols, rows), Image.Resampling.BOX)
        pixels = list(small.getdata())
    except Exception:  # noqa: BLE001 -- an unreadable picture is no state
        return None, 0
    value, bits = 0, 0
    for row in range(rows):
        line = pixels[row * cols:(row + 1) * cols]
        for left, right in zip(line, line[1:]):
            value = (value << 1) | (1 if left > right else 0)
            bits += 1
    return value, bits


def ax_fingerprint(view: Optional[Mapping[str, Any]]) -> str:
    """The structure of a worker ``ax_view`` answer, as a digest: window
    title, the page's origin, the focused control's kind, place and how much
    it holds, how many controls can be pressed, set or selected, and the
    state of each one that can be pressed or selected (not written into).
    The words in a field are never part of it, only their length; static
    text is not part of it (a clock in the window is not progress).
    "" when there is no view."""
    if not isinstance(view, Mapping) or not view.get("ok"):
        return ""
    from urllib.parse import urlparse
    url = str(view.get("url") or "")
    origin = ""
    if url:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
    elements = [e for e in view.get("elements") or () if isinstance(e, Mapping)]
    focused = next((e for e in elements if e.get("focused")), None)
    focus = ""
    if focused is not None:
        where = [round(float(v)) for v in (focused.get("frame") or ())]
        focus = f"{focused.get('kind')}|{where}|{len(str(focused.get('value') or ''))}"
    usable = sum(1 for e in elements if e.get("can"))
    states = [f"{e.get('id')}={e.get('value')}" for e in elements
              if e.get("can") and "set" not in e.get("can") and not e.get("secure") and "value" in e]
    shape = "\x1f".join([str(view.get("window") or ""), origin, focus, str(usable), str(len(elements)),
                         "\x1e".join(states)])
    return hashlib.sha256(shape.encode("utf-8", "replace")).hexdigest()[:16]


async def signature(png_b64: Optional[str], *, seen: Optional[Sequence[Mapping[str, Any]]],
                    scale: Optional[Tuple[float, float]], size: Tuple[int, int],
                    view: Optional[Mapping[str, Any]], settings: Optional[Mapping[str, Any]] = None) -> Signature:
    """The state of the screen in *png_b64* (with the windows *seen* with it,
    and the target window's *view*). Never raises."""
    settings = settings or policy()
    menu_bar = menu_bar_points(float(settings["menu_bar_fallback_pt"]))
    frame, bits = None, 0
    if png_b64:
        box = crop_box(target_window(seen), scale, size, menu_bar)
        skip = int(menu_bar / scale[1]) if scale and scale[1] > 0 else 0
        frame, bits = await asyncio.to_thread(frame_hash, png_b64, box, settings["frame_grid"], skip)
    busy = bool(view.get("busy")) if isinstance(view, Mapping) and view.get("ok") else False
    return Signature(frame, bits, ax_fingerprint(view), busy)


async def settle_while_busy(read: Callable[[], Awaitable[Signature]], first: Signature,
                            settings: Optional[Mapping[str, Any]] = None) -> Signature:
    """While the app says it is busy (a page loading), look again -- soon,
    then each time twice as late -- until it is not, or the screen has moved
    on, or ``busy_settle_max_s`` is up. ONE such re-check per judgement."""
    if not first.busy:
        return first
    settings = settings or policy()
    deadline = time.monotonic() + float(settings["busy_settle_max_s"])
    pause = float(settings["busy_poll_first_s"])
    latest = first
    while time.monotonic() < deadline:
        await asyncio.sleep(min(pause, max(0.0, deadline - time.monotonic())))
        latest = await read()
        if not latest.busy or same(latest, first, float(settings["same_frame_max_fraction"])) is False:
            break
        pause *= 2
    return latest


# ------------------------------------------------------------------ judging progress
@dataclass(frozen=True)
class Verdict:
    kind: str                     # GO, PIVOT or HALT
    why: str = ""                 # what the loop is told (PIVOT) or reports (HALT)
    pattern: str = ""             # STALLED, CYCLING, or "" (a step that changed nothing)


def _target_key(target: Any) -> str:
    return " ".join(str(target or "").casefold().split())


@dataclass
class Progress:
    """The recent states of one task's screen, and the ways of acting that
    got nowhere. One per run of the loop."""

    settings: Mapping[str, Any] = field(default_factory=policy)
    states: List[Signature] = field(default_factory=list)
    blocked: Dict[str, Set[str]] = field(default_factory=dict)
    pivot_offered: bool = False
    _last_blocked: Tuple[str, str] = ("", "")

    def _same(self, a: Optional[Signature], b: Optional[Signature]) -> Optional[bool]:
        return same(a, b, float(self.settings["same_frame_max_fraction"]))

    def pattern(self) -> str:
        """STALLED, CYCLING, or "" over the recent states."""
        known = [s for s in self.states if s.known]
        stall = int(self.settings["stall_repeats"])
        if len(known) >= stall and all(self._same(known[-1], s) is True for s in known[-stall:-1]):
            return STALLED
        cycle = 2 * int(self.settings["cycle_repeats"])
        if len(known) >= cycle:
            tail = known[-cycle:]
            a, b = tail[-2], tail[-1]
            if self._same(a, b) is False and all(self._same(s, a if i % 2 == 0 else b) is True
                                                 for i, s in enumerate(tail)):
                return CYCLING
        return ""

    def observe(self, state: Signature) -> None:
        """The screen as the loop saw it at the start of a turn."""
        self.states.append(state)
        del self.states[:-4 * max(int(self.settings["stall_repeats"]), int(self.settings["cycle_repeats"]))]

    def after_step(self, *, target: Any, modality: str, before: Optional[Signature], after: Optional[Signature],
                   said: str = "") -> Optional[bool]:
        """A step's effect: True (the screen changed), False (it did not, or
        the actuator said it may not have landed), None (cannot be told).
        A step without effect blocks that way of acting on that target."""
        changed = self._same(before, after)
        changed = None if changed is None else not changed
        flagged = any(flag in (said or "") for flag in FLAGGED) or "may ignore it" in (said or "")
        if changed is False or (flagged and changed is not True):
            key = _target_key(target)
            self.blocked.setdefault(key, set()).add(modality)
            self._last_blocked = (key, modality)
            return False
        if changed is True and not self.pattern() and not any(self._same(after, s) is True
                                                               for s in self.states):
            # A screen not seen before in this window: real progress, so a
            # later stall earns its own pivot.
            self.pivot_offered = False
            self._last_blocked = ("", "")
        return changed

    def unblock_last(self) -> None:
        """The last step's effect arrived late (a page it started loading has
        finished): its way of acting on its target got somewhere after all."""
        key, modality = self._last_blocked
        if modality:
            self.blocked.get(key, set()).discard(modality)
        self._last_blocked = ("", "")
        self.pivot_offered = False

    def judging(self) -> bool:
        """Would :meth:`verdict` say anything but GO now? (Asked before
        waiting on a busy page: only a judgement is worth the wait.)"""
        return bool(self.pattern() or self._last_blocked[1])

    def verdict(self) -> Verdict:
        """What the loop does next: GO, a PIVOT (once), or HALT."""
        pattern = self.pattern()
        target, modality = self._last_blocked
        if not pattern and not modality:
            return Verdict(GO)
        if self.pivot_offered:
            return Verdict(HALT, self._halt_reason(pattern, target, modality), pattern)
        self.pivot_offered = True
        return Verdict(PIVOT, self._pivot_hint(pattern, target, modality), pattern)

    def remaining(self, target: Any) -> List[str]:
        """The ways of acting on *target* not yet shown to get nowhere."""
        tried = self.blocked.get(_target_key(target), set())
        return [m for m in MODALITIES if m not in tried]

    def _pivot_hint(self, pattern: str, target: str, modality: str) -> str:
        said = {STALLED: "The screen has not changed for several turns.",
                CYCLING: "The screen is going back and forth between the same two states."}.get(pattern, "")
        if modality:
            ways = ", ".join(self.remaining(target)) or "none"
            said = (f"{said} Acting on {target or 'that'} by {modality} changed nothing. "
                    f"Use another way to reach it ({ways}: an Accessibility press of the named control, or the "
                    f"keyboard -- Tab to it, Return or a shortcut) or a different element.").strip()
        else:
            said += " Do something different: another element, or another way of acting."
        return f"NOT PROGRESSING: {said} If it cannot be done, say so instead of repeating."

    @staticmethod
    def _halt_reason(pattern: str, target: str, modality: str) -> str:
        what = {STALLED: "the screen stayed the same", CYCLING: "the screen went back and forth"}.get(
            pattern, f"acting on {target or 'the target'} by {modality} changed nothing")
        return f"{LOOP_STAGNATED}: {what}, after one change of approach"


__all__ = ["AX_PRESS", "CYCLING", "GO", "HALT", "KEYBOARD", "LOOP_STAGNATED", "MODALITIES", "PIVOT", "POINTER",
           "Progress", "STALLED", "Signature", "Verdict", "ax_fingerprint", "crop_box", "frame_hash",
           "menu_bar_points", "policy", "same", "settle_while_busy", "signature", "target_window"]
