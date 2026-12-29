"""ocr -- how wrong the recogniser is, how long it takes, and on what it ran.

Text is set in the test window as each allowed app sets its own (the policy's
font, sizes and kind of lines per app: ``sight_bench.phase0.ocr.apps``), in
each theme, and captured at each ring scale. The apps themselves are not
driven (nothing here clicks or types): what is measured is the recogniser on
their typography, with the exact text known.

``ocr_read``     per app, size, theme, scale, region and level: word and character error rate
                 against the text drawn, and the recognition time over the policy's repeats
                 (p50, p95, p99). Where the policy sets a bar for the level and the region, the
                 row says whether p95 is within it. The first reading of a level loads it: an
                 ``ocr_cold`` row, kept out of the rest.
``ocr_device``   per level: the devices each stage of the request may use, the one set by
                 default, the time on each forced in turn, and which of those the time left to
                 the OS is nearest to.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Sequence, Set, Tuple

import numpy as np

from .. import guards, level2, rows, settings, testwindow
from . import textscore, vision

CAPTURES = True
SCENE = "fixture"


@dataclass(frozen=True)
class Case:
    app: str
    font: str
    lines: str
    size_pt: float
    theme: str
    scale: float

    def named(self) -> Dict[str, Any]:
        return {"app": self.app, "size_pt": self.size_pt, "theme": self.theme, "scale": self.scale}

    def captured(self) -> level2.Case:
        scene = {"seconds": settings.number("phase0", "ocr", "seconds"), "font": self.font,
                 "size_pt": self.size_pt, "lines": self.lines}
        return level2.Case(SCENE, self.scale, testwindow.theme(self.theme), scene)


def plan(args: Any) -> List[Case]:
    apps: Mapping[str, Mapping[str, Any]] = settings.get("phase0", "ocr", "apps")
    return [Case(str(app), str(profile["font"]), str(profile["lines"]), float(size), theme, float(scale))
            for app, profile in sorted(apps.items()) if not args.app or app in args.app
            for size in profile["sizes_pt"]
            for theme in settings.names("window", "themes")
            for scale in settings.numbers("read", "scales")]


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    return [{**case.named(), "font": case.font, "lines": case.lines} for case in cases]


def _bar(level: str, region: str, p95: float) -> Dict[str, Any]:
    """Whether *p95* is within the policy's bar for *level*, where *region* is one a bar is set for."""
    bars: Mapping[str, Any] = settings.get("phase0", "ocr", "bars")
    if region not in bars.get("regions", ()) or f"{level}_p95_ms" not in bars:
        return {}
    limit = float(bars[f"{level}_p95_ms"])
    return {"bar_p95_ms": limit, "bar": textscore.within(p95, limit)}


def _expected(picture: level2.Picture, box: level2.Box) -> str:
    inside = sorted(level2.texts_within(picture.texts, box), key=lambda found: (found[1][1], found[1][0]))
    return " ".join(text for text, _box in inside)


def _timed(asked: Any, pixels: np.ndarray, repeats: int) -> Tuple[List[vision.Line], List[float]]:
    lines: List[vision.Line] = []
    took: List[float] = []
    for _ in range(repeats):
        lines, ms = vision.read(asked, pixels)
        took.append(ms)
    return lines, took


async def _region(run: rows.Run, case: Case, picture: level2.Picture, name: str, box: level2.Box,
                  cold: Set[str]) -> None:
    x, y, w, h = box
    pixels = np.ascontiguousarray(picture.pixels[y:y + h, x:x + w])
    expected, quantiles = _expected(picture, box), settings.numbers("phase0", "quantiles")
    for level in settings.names("read", "levels"):
        asked = vision.request(level)
        if level not in cold:
            _lines, first = await asyncio.to_thread(vision.read, asked, pixels)
            run.sample("ocr_cold", scenario=case.app, case={**case.named(), "region": name, "level": level},
                       metrics={"ms": first})
            cold.add(level)
        lines, took = await asyncio.to_thread(_timed, asked, pixels, int(settings.number("phase0", "ocr", "repeats")))
        spread = textscore.spread(took, quantiles)
        run.sample("ocr_read", scenario=case.app, case={**case.named(), "region": name, "level": level},
                   metrics={**textscore.rates(expected, vision.said(lines)), **textscore.named("ms", spread),
                            **_bar(level, name, spread.get("p95", 0.0))},
                   sizes={"pixels": [w, h]}, outcome="ok" if lines else "nothing_read")


async def _case(run: rows.Run, case: Case, seed: int, target: str, cold: Set[str]) -> Any:
    found, size = await level2._capture(case.captured(), seed, target, most=1)
    run.sample("pictures", scenario=case.app, case=case.named(), sizes=size,
               metrics={"pictures": len(found)}, outcome="ok" if found else "no_picture")
    if not found:
        return None
    wanted = settings.names("phase0", "ocr", "regions")
    for name, box in level2.regions(found[-1], size["per_pt"]).items():
        if name in wanted:
            await _region(run, case, found[-1], name, box, cold)
    return found[-1]


def _device_row(run: rows.Run, level: str, pixels: np.ndarray) -> None:
    repeats = int(settings.number("phase0", "ocr", "device_repeats"))
    asked = vision.request(level)
    offered, default = vision.offered(asked), vision.chosen(asked)
    vision.read(asked, pixels)                                       # loaded before anything is timed
    left_to_os = textscore.quantile(_timed(asked, pixels, repeats)[1], 0.5)
    by_device: Dict[str, float] = {}
    not_taken: List[str] = []
    for kind, class_name in sorted(dict(settings.get("phase0", "ocr", "devices")).items()):
        told = vision.request(level)
        if not vision.forced(told, str(class_name)):
            not_taken.append(str(kind))                              # this level does not offer the device
            continue
        vision.read(told, pixels)
        by_device[str(kind)] = textscore.quantile(_timed(told, pixels, repeats)[1], 0.5)
    apart = settings.number("phase0", "ocr", "device_apart")
    run.sample("ocr_device", scenario="devices", case={"level": level},
               metrics={"left_to_os_p50_ms": left_to_os, **textscore.named("forced_p50_ms", by_device)},
               outcome="ok" if offered else "not_said_by_this_os", offered=offered, set_by_default=default,
               not_offered=not_taken, nearest=vision.nearest(left_to_os, by_device, apart))


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, os_reader: Any) -> None:
    cold: Set[str] = set()
    last = None
    for case in cases:
        guards.check_ready(os_reader)
        last = await _case(run, case, seed, "window", cold) or last
    if last is not None:
        for level in settings.names("read", "levels"):
            await asyncio.to_thread(_device_row, run, level, last.pixels)


__all__: List[str] = ["CAPTURES", "Case", "SCENE", "describe", "plan", "run_cases"]
