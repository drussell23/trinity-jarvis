"""overlays -- which process really owns a banner, a password prompt, an autofill popover.

Tier 1 keeps what these show on the Mac (spec 13.3), so it must know them by
their owner; the names are measured here, not assumed. For each of the
policy's kinds (``sight_bench.phase0.overlays.kinds``) the operator is told
what to do, presses Enter and brings it up THEMSELVES -- the probe opens
nothing, and types and clicks nothing -- or skips it. Meanwhile the
list of windows on screen is read, and every window that comes up is written.

``overlay_window``  one that came up: its owner's executable, bundle id and activation policy, its
                    layer, its size class, how long it was up (``still_up``: 1 when it was at the
                    end). ``how: resized`` is a window that was up before and changed its size: an
                    owner may keep one up and draw in it.
``overlay_kind``    per kind: how many, and the longest time between two looks (one that came and went
                    inside it was missed). ``nothing_appeared`` and ``skipped`` say so.

EVERY window that came up is written, whoever's: which one was the overlay is for whoever reads it.

Why it polls: no public event covers the windows of every process. An Accessibility observer hears
one app that lets itself be observed, and a password prompt's owner need not be one; NSWorkspace
tells of apps, not of windows. So the list is asked for every ``poll_s``.

No picture is taken, and no window's title or text is asked for.
"""
from __future__ import annotations

import asyncio
import sys
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Mapping, Sequence, Tuple

from .. import guards, rows, settings
from ..settings import Refused
from . import windowlist

CAPTURES = False
APPEARED, RESIZED = "appeared", "resized"
SKIP = "s"


@dataclass(frozen=True)
class Case:
    kind: str
    step: str                        # what the operator is asked to do


@dataclass
class Up:
    """One window that came up, for as long as it stayed."""
    window: windowlist.Window        # at its largest
    owner: windowlist.Owner
    how: str
    first_ns: int
    last_ns: int
    still_up: bool

    @property
    def up_ms(self) -> float:
        return round((self.last_ns - self.first_ns) / 1e6, 1)


# ------------------------------------------------------------------ the policy
def _number(name: str) -> float:
    return settings.number("phase0", "overlays", name)


def plan_kinds() -> List[Case]:
    return [Case(kind, step) for kind, step in settings.patterns("phase0", "overlays", "kinds").items()]


def size_classes() -> Dict[str, float]:
    """name -> the largest share of the main display's area a window of that class covers."""
    found = settings.get("phase0", "overlays", "size_classes")
    if not isinstance(found, dict) or not found:
        raise Refused("sight_bench.phase0.overlays.size_classes must map names to shares of the display")
    return {str(name): settings.number("phase0", "overlays", "size_classes", str(name)) for name in found}


def plan(args: Any) -> List[Case]:
    cases = plan_kinds()
    size_classes(), _number("watch_s"), _number("poll_s")            # missing: refused before anybody is asked for anything
    if not sys.stdin.isatty():
        raise Refused("this probe needs you at the terminal: you bring each overlay up, it opens none")
    return cases


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    return [{"kind": case.kind} for case in cases]


# ------------------------------------------------------------------ what came up
class Appeared:
    """The windows that came up, or changed size, since *before* (seen at *at_ns*)."""

    def __init__(self, os_reader: Any, before: Mapping[int, windowlist.Window], at_ns: int,
                 owner: Callable[[Any, int], windowlist.Owner]) -> None:
        self._reader, self._owner = os_reader, owner
        self._usual = {number: one.size for number, one in before.items()}      # up before, at its own size
        self._up: Dict[int, Up] = {}
        self._at_ns = at_ns
        self.found: List[Up] = []
        self.longest_gap_ms = 0.0

    def look(self, now: Mapping[int, windowlist.Window], at_ns: int) -> None:
        self.longest_gap_ms = max(self.longest_gap_ms, round((at_ns - self._at_ns) / 1e6, 1))
        self._at_ns = at_ns
        news = {number: one for number, one in now.items() if self._usual.get(number) != one.size}
        for number in [number for number in self._up if number not in news]:
            self._up.pop(number).still_up = False
        self._usual = {number: size for number, size in self._usual.items() if number in now}
        for number, one in news.items():
            self._note(one, at_ns)

    def _note(self, one: windowlist.Window, at_ns: int) -> None:
        up = self._up.get(one.number)
        if up is None:                                   # its owner is asked for now: it may not last
            how = RESIZED if one.number in self._usual else APPEARED
            up = self._up[one.number] = Up(one, self._owner(self._reader, one.pid), how, at_ns, at_ns, True)
            self.found.append(up)
        up.last_ns = at_ns
        up.window = max(up.window, one, key=lambda seen: seen.size[0] * seen.size[1])


def size_class(size: Tuple[float, float], area: float, classes: Mapping[str, float]) -> str:
    """The smallest class that holds *size*; past the largest, the largest."""
    ranked = sorted(classes, key=lambda name: classes[name])
    share = size[0] * size[1] / area
    return next((name for name in ranked if share <= classes[name]), ranked[-1])


def watched(os_reader: Any) -> Appeared:
    """What comes up in the next ``watch_s``. Blocks."""
    until, every_s = time.monotonic() + _number("watch_s"), _number("poll_s")
    seen = Appeared(os_reader, windowlist.shown(), time.monotonic_ns(), windowlist.owner)
    while time.monotonic() < until:
        time.sleep(every_s)
        seen.look(windowlist.shown(), time.monotonic_ns())
    return seen


# ------------------------------------------------------------------ the operator, and the rows
def ready(case: Case) -> bool:
    """Tell the operator what to do and wait for a word: False skips this kind."""
    print(f"\n[sight_bench] {case.kind}\n  What to do: {case.step}\n"
          f"  Press Enter FIRST, then do it: windows are watched for {_number('watch_s'):g} s. "
          f"Type {SKIP} and Enter to skip it.", file=sys.stderr)
    try:
        return not input().strip().lower().startswith(SKIP)
    except EOFError:                                     # nobody there any more
        return False


def _window_row(run: rows.Run, case: Case, up: Up, area: float, classes: Mapping[str, float]) -> None:
    run.sample("overlay_window", scenario=case.kind,
               case={"kind": case.kind, **up.owner._asdict(), "layer": up.window.layer,
                     "size": size_class(up.window.size, area, classes), "how": up.how},
               metrics={"up_ms": up.up_ms, "still_up": int(up.still_up)})


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, os_reader: Any) -> None:
    area, classes = windowlist.display_area(), size_classes()
    for case in cases:
        guards.check_ready(os_reader)                    # behind the lock screen nothing comes up
        if not await asyncio.to_thread(ready, case):
            run.sample("overlay_kind", scenario=case.kind, case={"kind": case.kind}, metrics={}, outcome="skipped")
            continue
        seen = await asyncio.to_thread(watched, os_reader)
        for up in seen.found:
            _window_row(run, case, up, area, classes)
        run.sample("overlay_kind", scenario=case.kind, case={"kind": case.kind},
                   metrics={"windows": len(seen.found), "longest_gap_ms": seen.longest_gap_ms,
                            "poll_ms": _number("poll_s") * 1e3},
                   outcome="ok" if seen.found else "nothing_appeared")


__all__: List[str] = ["APPEARED", "Appeared", "CAPTURES", "Case", "RESIZED", "Up", "describe", "plan", "plan_kinds", "ready",
                      "run_cases", "size_class", "size_classes", "watched"]
