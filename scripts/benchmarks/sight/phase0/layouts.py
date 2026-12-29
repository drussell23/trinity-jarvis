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
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence

from .. import guards, level0, rows, scenes, settings, testwindow
from ..settings import Refused
from . import textscore

CAPTURES = True
PRODUCTION, PROBE = "production", "probe"
SOURCE = Path(__file__).with_name("capture_probe.swift")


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


async def built() -> Path:
    """The helper, compiled for this source (once: its name carries the source's hash)."""
    out = rows.folder() / "helper" / f"capture_probe-{hashlib.sha256(SOURCE.read_bytes()).hexdigest()[:12]}"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    proc = await asyncio.create_subprocess_exec(
        *settings.names("phase0", "layouts", "compiler"), str(SOURCE), "-o", str(out),
        stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _out, said = await asyncio.wait_for(proc.communicate(), _number("build_timeout_s"))
    except asyncio.TimeoutError as exc:
        proc.kill()
        raise Refused("the capture helper did not finish compiling in time") from exc
    if proc.returncode:
        raise Refused(f"the capture helper did not compile: {said.decode(errors='replace')[-400:]}")
    return out


def _arguments(case: Case, window: testwindow.TestWindow) -> List[str]:
    crop_w, crop_h = settings.numbers("read", "crop_pt")
    asked = {"mode": case.spec["mode"], "scale": case.spec["scale"], "window_id": window.ready["window_id"],
             "bundle_id": settings.get("window", "bundle_id"), "fps": _number("fps"), "slots": _number("ring_slots"),
             "queue_depth": _number("queue_depth"), "surface_scale": case.spec.get("surface_scale", case.spec["scale"]),
             "crop_w": crop_w, "crop_h": crop_h, "crops_per_s": _number("crops_per_s")}
    return [part for name, value in asked.items() for part in (f"--{name}", str(value))]


class Helper:
    """The helper holding the window. ``async with``: capturing inside, gone after."""

    def __init__(self, binary: Path, arguments: Sequence[str]) -> None:
        self._command = [str(binary), *arguments]
        self._proc: Any = None
        self.pid = 0

    async def _line(self) -> Dict[str, Any]:
        raw = await asyncio.wait_for(self._proc.stdout.readline(), settings.number("capture", "start_timeout_s"))
        found = json.loads(raw) if raw else {"refused": "the helper ended without a word"}
        if "refused" in found:
            raise Refused(f"the capture helper refused: {found['refused']}")
        return found

    async def __aenter__(self) -> "Helper":
        self._proc = await asyncio.create_subprocess_exec(
            *self._command, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
        self.pid = int(self._proc.pid)
        await self._line()                               # {"ready": ...}
        return self

    async def stopped(self) -> Dict[str, Any]:
        self._proc.stdin.write(b"stop\n")
        await self._proc.stdin.drain()
        return (await self._line())["done"]

    async def __aexit__(self, *exc: Any) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.returncode is None:
            proc.stdin.close()
            try:
                await asyncio.wait_for(proc.wait(), settings.number("capture", "start_timeout_s"))
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()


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


async def _production(case: Case, window: testwindow.TestWindow, os_reader: Any) -> Dict[str, Any]:
    ext = await level0.extension()
    skip = settings.flags("phase0", "layouts", "skip_idle_frames")[0]
    stream, reader = await asyncio.to_thread(
        level0._start, ext, int(window.ready["window_id"]),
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


async def _probe(case: Case, window: testwindow.TestWindow, os_reader: Any, binary: Path) -> Dict[str, Any]:
    async with Helper(binary, _arguments(case, window)) as helper:
        costs = level0.Costs.of(os_reader, {"capture": helper.pid, "test_window": int(window.ready["pid"])})
        await window.play()
        found = costs.metrics()                          # read while the helper is still holding the window
        return {**found, **(await helper.stopped())}


async def _case(run: rows.Run, case: Case, seed: int, os_reader: Any, binary: Path) -> None:
    scene = settings.scene(case.scene)
    steps = scenes.build(case.scene, testwindow.layout(), scene, seed)
    async with testwindow.TestWindow(steps, seconds=float(scene["seconds"]), theme_name=case.theme) as window:
        if case.spec["via"] == PRODUCTION:
            found = await _production(case, window, os_reader)
        else:
            found = await _probe(case, window, os_reader, binary)
        run.sample("layout", scenario=case.scene, case=case.named(), metrics={**found, **_judged(case, found)},
                   sizes={"window_pixels": window.ready["pixels"], "window_scale": window.ready["scale"]},
                   seconds=float(scene["seconds"]))


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, os_reader: Any) -> None:
    binary = await built()                                # before any case: compiling is not what is measured
    for case in cases:
        guards.check_ready(os_reader)
        await _case(run, case, seed, os_reader, binary)


__all__: List[str] = ["CAPTURES", "Case", "Helper", "PROBE", "PRODUCTION", "built", "describe", "plan", "run_cases"]
