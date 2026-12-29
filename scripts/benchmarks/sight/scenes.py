"""scenes -- what the test window shows, as a script: repeatable input with exact ground truth.

A scene is a list of :class:`Step`: at ``at_s`` seconds from the scene's
start the window shows exactly these :class:`Item` (text at a place, in a UI
or a code font) and, for motion, a ``bar`` (a filled band at a fraction of
the window's height). The window draws each step and stamps the moment it
drew it; where each text ended up, in pixels, is measured as it is drawn.
Nothing here draws: a scene is data, the same for a given seed.

    static   nothing changes (what does an idle screen cost?)
    typing   one line grows at typing speed
    scroll   a long page scrolls at a steady rate
    video    the whole window changes every frame
    dialog   a dialog with known text appears at a moment the seed picks; a second replaces it
    burst    several changes inside a second, each with known text
"""
from __future__ import annotations

import random
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from .settings import Refused

UI, CODE = "ui", "code"
MARGIN_PT = 24.0
LINE_SPACING = 1.5


@dataclass(frozen=True)
class Item:
    text: str
    x_pt: float
    y_pt: float                     # of the text's top edge, from the window's top
    size_pt: float
    font: str = UI                  # UI (the system font), CODE (its fixed-width font) or a font's own name
    role: str = "text"              # what it is in the scene: text, title, dialog, button, counter


@dataclass(frozen=True)
class Step:
    at_s: float
    label: str
    items: Tuple[Item, ...]
    bar: Optional[float] = None     # motion: a band across the window at this fraction of its height
    dialog: bool = False            # its dialog and button items stand in a dialog box

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class Layout:
    width_pt: float
    height_pt: float
    sizes_pt: Tuple[float, ...]     # the font sizes text is drawn at, smallest first

    def lines(self, size_pt: float) -> int:
        """Lines of *size_pt* text that fit under the margins."""
        return max(1, int((self.height_pt - 2 * MARGIN_PT) // (size_pt * LINE_SPACING)))

    def row_y(self, row: int, size_pt: float) -> float:
        return MARGIN_PT + row * size_pt * LINE_SPACING


def _code_line(number: int) -> str:
    return f"{number:04d}  value_{number} = compute(row={number}, scale={number % 7 + 1})"


def _page(layout: Layout, first: int, size_pt: float, font: str = CODE) -> Tuple[Item, ...]:
    """A window-full of numbered lines starting at line *first*."""
    return tuple(Item(_code_line(first + row), MARGIN_PT, layout.row_y(row, size_pt), size_pt, font)
                 for row in range(layout.lines(size_pt)))


def _mixed_page(layout: Layout) -> Tuple[Item, ...]:
    """Every font size the policy names, UI and code alternating, down the window."""
    items: List[Item] = []
    y, number = MARGIN_PT, 1
    while y + max(layout.sizes_pt) * LINE_SPACING < layout.height_pt - MARGIN_PT:
        size = layout.sizes_pt[number % len(layout.sizes_pt)]
        font = CODE if number % 2 else UI
        text = _code_line(number) if font == CODE else f"Setting {number}: sync every {number * 5} minutes"
        items.append(Item(text, MARGIN_PT, y, size, font))
        y, number = y + size * LINE_SPACING, number + 1
    return tuple(items)


def static(layout: Layout, s: Mapping[str, Any], rng: random.Random) -> List[Step]:
    return [Step(0.0, "static", _mixed_page(layout))]


def typing(layout: Layout, s: Mapping[str, Any], rng: random.Random) -> List[Step]:
    size = layout.sizes_pt[len(layout.sizes_pt) // 2]
    text = " ".join(_code_line(n) for n in range(1, 40))
    count = int(float(s["seconds"]) * float(s["characters_per_s"]))
    base = (Item("Typing", MARGIN_PT, MARGIN_PT, size, UI, "title"),)
    typed = [Step(n / float(s["characters_per_s"]), f"typed {n}",
                  base + (Item(text[:n], MARGIN_PT, layout.row_y(2, size), size, CODE),))
             for n in range(1, count + 1)]
    return [Step(0.0, "typed 0", base)] + typed


def scroll(layout: Layout, s: Mapping[str, Any], rng: random.Random) -> List[Step]:
    size = layout.sizes_pt[len(layout.sizes_pt) // 2]
    count = int(float(s["seconds"]) * float(s["lines_per_s"]))
    return [Step(n / float(s["lines_per_s"]), f"line {n + 1}", _page(layout, n + 1, size)) for n in range(count)]


def video(layout: Layout, s: Mapping[str, Any], rng: random.Random) -> List[Step]:
    rate = float(s["frames_per_s"])
    size = layout.sizes_pt[-1]
    return [Step(n / rate, f"frame {n}", (Item(f"frame {n:06d}", MARGIN_PT, MARGIN_PT, size, CODE, "counter"),),
                 bar=(n % int(rate)) / rate)
            for n in range(int(float(s["seconds"]) * rate))]


def _dialog(layout: Layout, title: str, body: str, button: str) -> Tuple[Item, ...]:
    size = layout.sizes_pt[-1]
    x, y = layout.width_pt * 0.3, layout.height_pt * 0.35
    return (Item(title, x, y, size, UI, "dialog"), Item(body, x, y + size * LINE_SPACING * 1.5, size, UI, "dialog"),
            Item(button, x, y + size * LINE_SPACING * 4, size, UI, "button"))


def dialog(layout: Layout, s: Mapping[str, Any], rng: random.Random) -> List[Step]:
    seconds = float(s["seconds"])
    base = _mixed_page(layout)
    first = rng.uniform(seconds * 0.2, seconds * 0.5)
    second = rng.uniform(first + seconds * 0.1, seconds * 0.9)
    code = rng.randrange(100000, 999999)
    return [Step(0.0, "base", base),
            Step(first, "dialog 1", base + _dialog(layout, "Export finished", f"Report {code} was saved to Documents.",
                                                   "Open Report"), dialog=True),
            Step(second, "dialog 2", base + _dialog(layout, "Connection lost", f"Retry upload {code + 1} when online?",
                                                    "Retry Upload"), dialog=True)]


def burst(layout: Layout, s: Mapping[str, Any], rng: random.Random) -> List[Step]:
    seconds, changes, within = float(s["seconds"]), int(s["changes"]), float(s["within_s"])
    start = rng.uniform(seconds * 0.2, max(seconds * 0.2, seconds - within - 1.0))
    size = layout.sizes_pt[-1]
    steps = [Step(0.0, "base", (Item("Waiting", MARGIN_PT, MARGIN_PT, size, UI, "title"),))]
    for n in range(changes):
        token = rng.randrange(1000, 9999)
        steps.append(Step(start + n * within / changes, f"change {n + 1}",
                          (Item(f"Build step {n + 1} of {changes}: token {token}", MARGIN_PT, MARGIN_PT, size, UI),)))
    return steps


def _name_line(number: int) -> str:
    return f"Report {number:03d} draft.pdf    {number * 37 % 900 + 100} KB    Modified {number % 28 + 1} March"


def fixture(layout: Layout, s: Mapping[str, Any], rng: random.Random) -> List[Step]:
    """One still page set as an app sets its text: the font (``ui``, ``code`` or a font's own
    name), the size and the kind of lines (``code`` or ``names``) are the scene's settings."""
    size, font = float(s["size_pt"]), str(s["font"])
    line = {"code": _code_line, "names": _name_line}[str(s["lines"])]
    first = rng.randrange(1, 9000)
    return [Step(0.0, "fixture", tuple(Item(line(first + row), MARGIN_PT, layout.row_y(row, size), size, font)
                                       for row in range(layout.lines(size))))]


SCENES: Dict[str, Callable[[Layout, Mapping[str, Any], random.Random], List[Step]]] = {
    "static": static, "typing": typing, "scroll": scroll, "video": video, "dialog": dialog, "burst": burst,
}
#: Scenes a probe sets itself, with settings of its own: not among the policy's ``scenes``, so no
#: level plays one by default.
SET_PIECES: Dict[str, Callable[[Layout, Mapping[str, Any], random.Random], List[Step]]] = {"fixture": fixture}


def build(name: str, layout: Layout, scene_settings: Mapping[str, Any], seed: int) -> List[Step]:
    """The steps of scene *name*, in order of time: the same for the same seed and settings."""
    known = {**SCENES, **SET_PIECES}
    if name not in known:
        raise Refused(f"there is no scene {name!r} (there are: {', '.join(sorted(known))})")
    try:
        steps = known[name](layout, scene_settings, random.Random(seed))
    except (KeyError, TypeError, ValueError) as exc:
        raise Refused(f"sight_bench.scenes.{name} is missing or malformed: {exc!r}") from exc
    if not steps or any(b.at_s < a.at_s for a, b in zip(steps, steps[1:])):
        raise Refused(f"scene {name} has no steps, or steps out of order")
    return steps


def from_dicts(raw: List[Mapping[str, Any]]) -> List[Step]:
    """Steps as :meth:`Step.as_dict` wrote them (how a scene is handed to the window's process)."""
    return [Step(float(one["at_s"]), str(one["label"]), tuple(Item(**item) for item in one["items"]),
                 bar=one.get("bar"), dialog=bool(one.get("dialog"))) for one in raw]
