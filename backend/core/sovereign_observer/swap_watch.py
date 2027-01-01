"""swap_watch -- when the machine is writing a lot of memory out to swap. Recorded only.

The verdict (``verdict``) goes by headroom, and headroom counts inactive pages, which may have to be
compressed or swapped out before they are free: in the recordings of December 2026 it never read CRITICAL
in any of 79 spells of heavy swapping. This alarm reads the swapping itself
(``memory_sovereign.state.swapping``): swap-outs averaged over ``window_s`` above ``swapouts_mb_s`` while
the OS's own pressure level is above ``pressure_above``. An OS without a level (Linux) goes by the rate
alone; one that does not count swap-outs (Windows) never alarms.

It changes no verdict: the observer writes each change into its capture as an ``alarm`` row, and that is
all. Whether anything should act on it is the operator's decision. Standard library only, pure: the
caller gives the time.
"""
from __future__ import annotations

import mmap
from typing import Any, Dict, List, Mapping, NamedTuple, Optional, Tuple

OFF, RECORD = "off", "record"
_PAGE_MB = mmap.PAGESIZE / (1024 * 1024)


class Rules(NamedTuple):
    swapouts_mb_s: float
    window_s: float
    clear_s: float
    pressure_above: float


def parse(section: Any) -> Optional[Rules]:
    """*section* checked; None when it is absent or off. RAISES ValueError naming the key that is wrong."""
    if section is None:
        return None
    if not isinstance(section, Mapping):
        raise ValueError("memory_sovereign.state.swapping is not a mapping")
    mode = section.get("mode")
    if mode is not False and mode not in (OFF, RECORD):          # YAML reads a bare "off" as false
        raise ValueError(f"memory_sovereign.state.swapping.mode is {OFF} or {RECORD}")
    for key in Rules._fields:
        value = section.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            raise ValueError(f"memory_sovereign.state.swapping.{key} is not a positive number")
    return Rules(*(float(section[key]) for key in Rules._fields)) if mode == RECORD else None


class SwapWatch:
    def __init__(self, rules: Rules) -> None:
        self._rules = rules
        self._at: Optional[float] = None                         # the last reading's time
        self._spans: List[Tuple[float, float, float]] = []       # (from, to, MB a second)
        self._since: Optional[float] = None                      # the alarm is on since then
        self._quiet: Optional[float] = None                      # ... and the swapping stopped then

    def observe(self, system: Mapping[str, Any], at_s: float) -> Optional[Dict[str, Any]]:
        """The ``alarm`` row when the machine's reading *system* turns the alarm on or off, else None."""
        began, self._at = self._at, at_s
        rate, level = system.get("swapouts_per_s"), system.get("pressure_level")
        if rate is None or began is None:
            return None
        average = self._average((began, at_s, rate * _PAGE_MB))
        pressed = level is None or level > self._rules.pressure_above
        changed = self._turn(pressed and average > self._rules.swapouts_mb_s, at_s)
        return changed and {"kind": "alarm", "alarm": "swapping", **changed,
                            "swapouts_mb_s": round(average, 1), "pressure_level": level}

    def _average(self, span: Tuple[float, float, float]) -> float:
        """MB a second over the window that ends with *span* (time before the first reading counts as none)."""
        start = span[1] - self._rules.window_s
        self._spans = [s for s in (*self._spans, span) if s[1] > start]
        return sum((to - max(began, start)) * rate for began, to, rate in self._spans) / self._rules.window_s

    def _turn(self, hot: bool, at_s: float) -> Optional[Dict[str, Any]]:
        if hot:
            self._quiet = None
            if self._since is None:
                self._since = at_s
                return {"on": True}
        elif self._since is not None:
            self._quiet = at_s if self._quiet is None else self._quiet
            if at_s - self._quiet >= self._rules.clear_s:
                lasted, self._since, self._quiet = self._quiet - self._since, None, None
                return {"on": False, "lasted_s": round(lasted, 1)}
        return None
