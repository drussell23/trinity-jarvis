"""
title_art - the colours of JARVIS's title, and how they move.

The title is drawn in two places: once, still, in the session's opening box
(``console_view``), and live at the top of the status region
(``supervisor.elite_dashboard``), where a wave of colour travels across it.
Both ask this module what colour a point of the title has at a moment, so
the still one is a frame of the moving one.

A leaf module (stdlib only). Nothing here knows about a terminal: a caller
turns an RGB colour into whatever its writer speaks (``ansi256`` for raw
escape codes -- 256 colours, which every terminal the kernel runs in draws;
24-bit escapes are misread by Terminal.app).

Configuration:
  JARVIS_TITLE_ANIMATION            false: the title is still (true)
  JARVIS_TITLE_PALETTE              the colours the wave passes through, as
                                    comma-separated hex (#00E5FF,#2979FF,...)
  JARVIS_TITLE_ANIMATION_PERIOD_S   seconds for the wave to come round (8)
  JARVIS_TITLE_WAVES                how many times the palette repeats across
                                    the title's width (1)

Python 3.9+. NEVER raises.
"""
from __future__ import annotations

import os
import time
from typing import Callable, List, Tuple

RGB = Tuple[int, int, int]

#: The arc reactor's colours, then round the wheel and back: cyan, blue,
#: violet, magenta, amber, green.
_DEFAULT_PALETTE: Tuple[RGB, ...] = (
    (0, 229, 255), (41, 121, 255), (124, 77, 255), (224, 64, 251), (255, 171, 64), (0, 230, 118),
)


def _number(name: str, default: float, floor: float) -> float:
    try:
        return max(floor, float((os.environ.get(name) or "").strip() or default))
    except ValueError:
        return default


def animated() -> bool:
    return (os.environ.get("JARVIS_TITLE_ANIMATION") or "true").strip().lower() not in ("0", "false", "no", "off")


def palette() -> Tuple[RGB, ...]:
    """The colours the wave passes through (``JARVIS_TITLE_PALETTE``); a
    value that is not a list of hex colours leaves the default."""
    raw = (os.environ.get("JARVIS_TITLE_PALETTE") or "").strip()
    if not raw:
        return _DEFAULT_PALETTE
    colours: List[RGB] = []
    for part in raw.split(","):
        text = part.strip().lstrip("#")
        if len(text) != 6:
            return _DEFAULT_PALETTE
        try:
            colours.append((int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)))
        except ValueError:
            return _DEFAULT_PALETTE
    return tuple(colours) or _DEFAULT_PALETTE


def period_s() -> float:
    return _number("JARVIS_TITLE_ANIMATION_PERIOD_S", 8.0, 0.5)


def waves() -> float:
    return _number("JARVIS_TITLE_WAVES", 1.0, 0.1)


def phase_now(clock: Callable[[], float] = time.monotonic) -> float:
    """How far round the wave is, in [0, 1): 0 always when the title is still."""
    if not animated():
        return 0.0
    return (clock() / period_s()) % 1.0


def colour_at(position: float, phase: float = 0.0) -> RGB:
    """The colour of the point *position* (0 = the title's left edge, 1 = its
    right) at *phase* of the wave: the palette, blended between neighbours and
    closed into a ring, so the wave has no seam as it comes round. The wave
    travels left to right as the phase grows."""
    colours = palette()
    count = len(colours)
    if count == 1:
        return colours[0]
    turn = (position * waves() - phase) % 1.0
    at = turn * count
    index = int(at) % count
    blend = at - int(at)
    first, second = colours[index], colours[(index + 1) % count]
    return tuple(round(a + (b - a) * blend) for a, b in zip(first, second))  # type: ignore[return-value]


#: The six levels of each channel in the 256-colour cube (16..231).
_CUBE = (0, 95, 135, 175, 215, 255)


def ansi256(colour: RGB) -> int:
    """The nearest of the terminal's 256 colours (the 6x6x6 cube)."""
    red, green, blue = (min(range(6), key=lambda i, v=value: abs(_CUBE[i] - v)) for value in colour)
    return 16 + 36 * red + 6 * green + blue


def paint(row: str, width: int, phase: float = 0.0, *, bold: bool = True) -> str:
    """*row* (one line of the title, *width* cells wide in all) with each
    cell in its colour, as ANSI 256-colour escapes; blank cells are left
    alone, and a run of one colour is one escape."""
    width = max(1, width)
    out: List[str] = []
    current = -1
    for column, char in enumerate(row):
        if char == " ":
            out.append(char)
            continue
        code = ansi256(colour_at(column / width, phase))
        if code != current:
            out.append(f"\033[{'1;' if bold else ''}38;5;{code}m")
            current = code
        out.append(char)
    return "".join(out) + ("\033[0m" if current != -1 else "")


__all__ = ["RGB", "animated", "ansi256", "colour_at", "paint", "palette", "period_s", "phase_now", "waves"]
