"""memory -- the parts of sight's memory budget nobody can work out from a picture's size.

The budget (spec 13.6) is ``runtime + vision_private + scene + filmstrip + ring + native surface``.
Three things in it are measured here, each in a small helper process that does nothing else, stopped
at each stage while every process concerned is read:

``vision``    Apple Vision's own memory: reading made-up text, per level and picture size.
``encoder``   a video encoder's buffers for a small filmstrip, per codec, and the strip's own size.
              macOS encodes in a service of its own, so that service is read beside the helper.
``surface``   who the capture source's shared pictures are charged to: a helper keeps a few surfaces
              of the test window's stream, then more; whoever grows by a surface for each one more
              held is who pays.

``memory_stage``    a row per stage: each process's footprint, and the helper's own ledger (memory it
                    owns that the OS leaves OUT of its footprint is there and nowhere else).
``memory_grew``     per run: the most each process grew by, and what it had not given back at the end.
``surface_charged`` who pays: per process, its share of each surface more, and of the stream's pool.

Only ``surface`` captures, and only the benchmark's own test window; the other two draw their pictures.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Sequence, Tuple

from .. import guards, rows, scenes, settings, testwindow
from ..settings import Refused
from . import charges, footprints, layouts, textscore
from .helper import HERE, Helper, built, flags

CAPTURES = True
SOURCE = HERE / "memory_probe.swift"
HELPER = "helper"                    # the helper's own name among the processes read
_MB = 1024 * 1024
Stages = List[Dict[str, Any]]        # each: its name, what it found, what every process held


@dataclass(frozen=True)
class Case:
    part: str                        # vision / encoder / surface
    name: str
    asked: Mapping[str, Any]         # what the helper is asked

    def named(self) -> Dict[str, Any]:
        return {"part": self.part, "run": self.name}


def _get(*path: str) -> Any:
    return settings.get("phase0", "memory", *path)


def _number(*path: str) -> float:
    return settings.number("phase0", "memory", *path)


def _size(*path: str) -> Dict[str, float]:
    found = settings.numbers("phase0", "memory", *path)
    if len(found) != 2:
        raise Refused(f"sight_bench.phase0.memory.{'.'.join(path)} must be a width and a height, not {list(found)}")
    return {"width": found[0], "height": found[1]}


# ------------------------------------------------------------------ what is run
def _vision() -> List[Case]:
    each = {"mode": "vision", "repeats": _number("vision", "repeats"), "text_px": _number("text_px")}
    return [Case("vision", f"{picture}_{levels}", {**each, **_size("vision", "pictures_px", picture),
                                                   "levels": ",".join(settings.names("phase0", "memory", "vision", "levels", levels))})
            for picture in _get("vision", "pictures_px") for levels in _get("vision", "levels")]


def _encoder() -> List[Case]:
    each = {"mode": "encoder", **_size("encoder", "picture_px"), "text_px": _number("text_px"),
            **{name: _number("encoder", name) for name in ("frames", "fps", "quality", "key_every")}}
    return [Case("encoder", str(name), {**each, "codec": code})
            for name, code in settings.patterns("phase0", "memory", "encoder", "codecs").items()]


def _surface() -> List[Case]:
    depth, holds = _number("surface", "queue_depth"), settings.numbers("phase0", "memory", "surface", "hold")
    if len(set(holds)) < 2 or max(holds) >= depth:
        raise Refused("sight_bench.phase0.memory.surface.hold must be at least two counts, each under queue_depth: "
                      "one count says nothing of who pays, and a stream whose every surface is held gives no more")
    return [Case("surface", f"hold_{hold:g}", {"mode": "hold", "hold": hold, "queue_depth": depth, "look_at": "window",
                                               "scale": _number("surface", "scale"), "fps": _number("surface", "fps"),
                                               "bundle_id": settings.get("window", "bundle_id")}) for hold in holds]


def plan(args: Any) -> List[Case]:
    for part in ("vision", "encoder", "surface"):
        settings.names("phase0", "memory", "watch", part)            # missing: refused now, not after a run
    return _vision() + _encoder() + _surface()


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    return [{**case.named(), **case.asked} for case in cases]


# ------------------------------------------------------------------ one run, stage by stage
def _stage_row(run: rows.Run, case: Case, said: Mapping[str, Any], held: Mapping[str, footprints.Held]) -> None:
    metrics = {f"footprint_mb.{name}": one.mb for name, one in held.items() if one.mb is not None}
    metrics.update({f"processes.{name}": one.processes for name, one in held.items()})
    metrics.update({f"ledger_mb.{name}": round(size / _MB, 2) for name, size in said["ledger"].items()})
    run.sample("memory_stage", scenario=case.part, case={**case.named(), "stage": said["stage"]}, metrics=metrics,
               found=said["found"], unreadable=sorted(name for name, one in held.items() if one.mb is None))


async def _staged(run: rows.Run, case: Case, helper: Helper, os_reader: Any, reached: Any = None) -> Stages:
    """Every stage of *helper* read and written; *reached* (when given) hears each stage's name after its reading."""
    names, found = settings.names("phase0", "memory", "watch", case.part), []
    async for said in helper.stages():
        held = await footprints.read(os_reader, {HELPER: helper.pid}, names, _number("top_timeout_s"))
        _stage_row(run, case, said, held)
        found.append({"stage": said["stage"], "found": said["found"], "held": {name: one.mb for name, one in held.items()}})
        if reached is not None:
            reached(said["stage"])
    return found


def _strip(stages: Stages) -> Dict[str, Any]:
    """The filmstrip's own size against its limit, where the run made one."""
    sizes = [stage["found"]["strip_bytes"] for stage in stages if "strip_bytes" in stage["found"]]
    if not sizes:
        return {}
    limit, made = _number("encoder", "bar_strip_mb"), round(max(sizes) / _MB, 3)
    return {"strip_mb": made, "bar_strip_mb": limit, "bar_strip": textscore.within(made, limit)}


def _nothing_done(stages: Stages) -> bool:
    """Whether a stage says its work gave nothing: no line read, no picture kept."""
    return any(stage["found"].get(name) == 0 for stage in stages[:-1] for name in ("lines", "pictures", "surfaces"))


def _grew_row(run: rows.Run, case: Case, stages: Stages) -> Dict[str, float]:
    held = [stage["held"] for stage in stages]
    grew = charges.grew(held)
    run.sample("memory_grew", scenario=case.part, case=case.named(),
               metrics={**textscore.named("grew_mb", grew), **textscore.named("kept_mb", charges.kept(held)), **_strip(stages)},
               outcome="nothing_done" if _nothing_done(stages) else "ok" if grew else "not_read")
    return grew


async def _alone(run: rows.Run, case: Case, os_reader: Any, binary: Any) -> None:
    async with Helper(binary, flags(case.asked), _number("stage_timeout_s")) as helper:
        _grew_row(run, case, await _staged(run, case, helper, os_reader))


# ------------------------------------------------------------------ who pays for a shared picture
async def _held(run: rows.Run, case: Case, seed: int, os_reader: Any, binary: Any) -> Tuple[Dict[str, float], int]:
    """How much each process grew by while the helper kept surfaces, and one surface's bytes."""
    name = str(_get("surface", "scene"))
    scene = {**settings.scene(name), "frames_per_s": case.asked["fps"]}
    steps = scenes.build(name, testwindow.layout(), scene, seed)
    look = settings.names("window", "themes")[0]
    async with testwindow.TestWindow(steps, seconds=float(scene["seconds"]), theme_name=look) as window:
        asked = flags({**case.asked, "window_id": window.ready["window_id"]})
        playing: List["asyncio.Task[Any]"] = []

        def reached(stage: str) -> None:
            if stage == "base":                           # the stream needs a screen that changes, and only then
                playing.append(asyncio.ensure_future(window.play()))
        try:
            async with Helper(binary, asked, _number("stage_timeout_s")) as helper:
                stages = await _staged(run, case, helper, os_reader, reached)
        finally:
            for task in playing:
                task.cancel()
            await asyncio.gather(*playing, return_exceptions=True)
    size = max(stage["found"].get("surface_bytes", 0) for stage in stages)
    return _grew_row(run, case, stages), int(size)


def _charged_row(run: rows.Run, by_count: Mapping[int, Mapping[str, float]], surface_mb: float) -> None:
    share = _number("surface", "charged_share")
    each = charges.per_surface(by_count, surface_mb)
    pool = charges.of_pool(by_count, surface_mb * _number("surface", "queue_depth"))
    payers, owners = charges.charged(each, share), charges.charged(pool, share)
    run.sample("surface_charged", scenario="surface", case={"held": sorted(by_count)},
               metrics={"surface_mb": round(surface_mb, 2), **textscore.named("share_of_each", each),
                        **textscore.named("share_of_pool", pool)},
               outcome="ok" if payers else "whole_pool" if owners else "nobody_seen_to_grow",
               charged_to=payers or owners)


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, os_reader: Any) -> None:
    drawing, capturing = await built(SOURCE), await built(layouts.SOURCE)
    by_count: Dict[int, Mapping[str, float]] = {}
    surface = 0
    for case in cases:
        guards.check_ready(os_reader)
        if case.part != "surface":
            await _alone(run, case, os_reader, drawing)
            continue
        by_count[int(case.asked["hold"])], surface = await _held(run, case, seed, os_reader, capturing)
    if by_count:
        _charged_row(run, by_count, surface / _MB)


__all__: List[str] = ["CAPTURES", "Case", "HELPER", "SOURCE", "describe", "plan", "run_cases"]
