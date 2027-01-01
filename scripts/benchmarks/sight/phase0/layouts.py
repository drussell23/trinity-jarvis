"""layouts -- what three ways of holding the screen cost: CPU still, CPU at video rate, footprint.

Tier 1 reads small text from crops at the display's own pixels. Holding a
whole ring of frames at that size costs four times the memory of the ring at
points that live sight keeps now. The layouts measured (the policy's:
``sight_bench.phase0.layouts.layouts``), each over a still scene and a scene
that changes every frame:

    a ring at points                  what live sight keeps now
    a ring at the display's pixels    the simple way to sharper crops
    a ring at points, beside ONE      the Tier 1 design: the ring notices, and crops are cut on
    live surface at the display's     the GPU from the newest surface, which is held, never
    pixels                            copied

``via: production`` runs the production stream in this process (the ring as it
ships). ``via: probe`` runs a small Swift helper (``capture_probe.swift``,
built for the run) that holds the window the same three ways and nothing
else, so the three are compared like for like; production has no path for
the third yet, which is why the helper exists.

One ``layout`` row per layout and scene: the capturing process's CPU (as a
percentage of one core) and footprint, the window server's and the capture
daemon's where this user may read them, what was delivered, and whether each
is within the policy's bar.
"""
from __future__ import annotations

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from .. import guards, level0, rows, scenes, settings, testwindow
from . import textscore
from .helper import HERE, Helper, built, flags

CAPTURES = True
PRODUCTION, PROBE = "production", "probe"
SOURCE = HERE / "capture_probe.swift"


@dataclass(frozen=True)
class Case:
    layout: str
    spec: Mapping[str, Any]
    kind: str                        # still / video: which bar the row is held against
    scene: str
    theme: str

    def named(self) -> Dict[str, Any]:
        return {"layout": self.layout, "via": str(self.spec["via"]), "kind": self.kind}


def _number(*path: str) -> float:
    return settings.number("phase0", "layouts", *path)


def plan(args: Any) -> List[Case]:
    look = testwindow.theme(args.theme or settings.names("window", "themes")[0])
    layouts: Mapping[str, Mapping[str, Any]] = settings.get("phase0", "layouts", "layouts")
    kinds: Mapping[str, str] = settings.get("phase0", "layouts", "scenes")
    return [Case(str(name), dict(spec), str(kind), str(scene), look)
            for name, spec in layouts.items() for kind, scene in kinds.items()]


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    return [{**case.named(), "scene": case.scene, **{k: v for k, v in case.spec.items() if k != "via"}}
            for case in cases]


def scene_of(case: Case) -> Dict[str, Any]:
    """The case's scene. One the policy gives several paces is played at the rate that is captured:
    a scene that changes every frame."""
    scene = settings.scene(case.scene)
    if isinstance(scene.get("frames_per_s"), list):
        scene["frames_per_s"] = _number("fps")
    return scene


def arguments(case: Case, window: testwindow.TestWindow, looked: Mapping[str, Any]) -> List[str]:
    """What the helper is asked; *looked* (empty: the test window alone) says what it looks at."""
    crop_w, crop_h = settings.numbers("read", "crop_pt")
    return flags({"mode": case.spec["mode"], "scale": case.spec["scale"], "window_id": window.ready["window_id"],
                  "bundle_id": settings.get("window", "bundle_id"), "fps": _number("fps"), "slots": _number("ring_slots"),
                  "queue_depth": _number("queue_depth"), "crop_w": crop_w, "crop_h": crop_h,
                  "surface_scale": case.spec.get("surface_scale", case.spec["scale"]),
                  "crops_per_s": _number("crops_per_s"), "look_at": "window", **looked})


def _judged(case: Case, costs: Mapping[str, Any]) -> Dict[str, Any]:
    """The capturing process's CPU as a percentage of one core and its footprint, against the bars."""
    bars: Mapping[str, Any] = settings.get("phase0", "layouts", "bars")
    cpu, footprint = costs.get("cpu_ms_per_s.capture"), costs.get("footprint_mb.capture")
    out: Dict[str, Any] = {}
    if cpu is not None:
        out.update({"cpu_pct.capture": round(cpu / 10.0, 2), "bar_cpu_pct": float(bars[f"{case.kind}_cpu_pct"])})
        out["bar_cpu"] = textscore.within(out["cpu_pct.capture"], out["bar_cpu_pct"])
    if footprint is not None:
        out.update({"bar_footprint_mb": float(bars["footprint_mb"]),
                    "bar_footprint": textscore.within(footprint, float(bars["footprint_mb"]))})
    return out


async def _production(case: Case, window: testwindow.TestWindow, os_reader: Any, window_id: int) -> Dict[str, Any]:
    ext = await level0.extension()
    skip = settings.flags("phase0", "layouts", "skip_idle_frames")[0]
    stream, reader = await asyncio.to_thread(
        level0._start, ext, window_id,
        level0.Case(case.scene, int(_number("fps")), skip, case.theme, {}), float(case.spec["scale"]))
    try:
        costs = level0.Costs.of(os_reader, {"capture": os.getpid(), "test_window": int(window.ready["pid"])})
        before = level0._counters(reader)
        await window.play()
        after = level0._counters(reader)
        return {**costs.metrics(), "ring_delivered": after["frames"] - before["frames"],
                "ring_bytes": int(reader.frame_size) * int(_number("ring_slots"))}
    finally:
        await asyncio.to_thread(stream.stop)


async def _probe(window: testwindow.TestWindow, os_reader: Any, binary: Path, asked: Sequence[str]) -> Dict[str, Any]:
    async with Helper(binary, asked) as helper:
        costs = level0.Costs.of(os_reader, {"capture": helper.pid, "test_window": int(window.ready["pid"])})
        await window.play()
        found = costs.metrics()                          # read while the helper is still holding the screen
        return {**found, **(await helper.stopped())}


async def measured(case: Case, seed: int, os_reader: Any, binary: Path, looked: Mapping[str, Any]) -> Dict[str, Any]:
    """One case played and held: a row's ``metrics``, ``sizes`` and ``seconds``. *looked* is empty for
    the test window alone; ``look_at: display`` in it is the whole display (window 0 to production)."""
    scene = scene_of(case)
    steps = scenes.build(case.scene, testwindow.layout(), scene, seed)
    async with testwindow.TestWindow(steps, seconds=float(scene["seconds"]), theme_name=case.theme) as window:
        if case.spec["via"] == PRODUCTION:
            window_id = 0 if looked.get("look_at") == "display" else int(window.ready["window_id"])
            found = await _production(case, window, os_reader, window_id)
        else:
            found = await _probe(window, os_reader, binary, arguments(case, window, looked))
        return {"metrics": {**found, **_judged(case, found)}, "seconds": float(scene["seconds"]),
                "sizes": {"window_pixels": window.ready["pixels"], "window_scale": window.ready["scale"]}}


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, os_reader: Any) -> None:
    binary = await built(SOURCE)                          # before any case: compiling is not what is measured
    for case in cases:
        guards.check_ready(os_reader)
        run.sample("layout", scenario=case.scene, case=case.named(),
                   **(await measured(case, seed, os_reader, binary, {})))


__all__: List[str] = ["CAPTURES", "Case", "PROBE", "PRODUCTION", "SOURCE", "arguments", "describe", "measured", "plan",
                      "run_cases", "scene_of"]
