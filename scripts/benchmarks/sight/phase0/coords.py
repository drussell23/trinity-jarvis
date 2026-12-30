"""coords -- one rectangle followed through every space a frame passes, at each ring scale.

A scene with known text changes in the test window while the production
stream captures it. For each change the truth is the pixels that differ
between the settled frames before and after. Against it:

``coords_window``  where the window is: Accessibility's frame against the window server's (points);
                   the ring's pixels per point MEASURED (ring width over window width) against what
                   production says it is (``change_notice.pixels_per_point``); the buffer the source
                   delivered against the ring; and a box taken through every space and back.
``coords_dirty``   what the source said changed, as the ring stores it (``raw``) and as production
                   maps it into the ring (``change_notice.ring_boxes``): how much of the truth each
                   covers, how far each reaches past the frame, and the factor that would make it
                   agree (1: the units already agree; anything else is the defect, as a number).
``coords_text``    each text's box as the window measured it against where the recogniser put it
                   (its bottom-left unit box, mapped into the ring) and against where the secret
                   mask's projection puts it (``CaptureGeometry.to_pixels``): corner errors in
                   pixels and in points, and each side's offset.

The display's own scale is read, never set: a row says which scale it was measured at. A display
at one pixel per point is measured when the test window opens on one.
"""
from __future__ import annotations

import asyncio
import collections
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from .. import guards, level0, level1, level2, rows, scenes, settings, testwindow
from . import axread, geometry, textscore, vision

CAPTURES = True


@dataclass(frozen=True)
class Case:
    scene: str
    scale: float
    theme: str
    scene_settings: Mapping[str, Any]

    def named(self) -> Dict[str, Any]:
        return {"scale": self.scale, "theme": self.theme}


def plan(args: Any) -> List[Case]:
    look = testwindow.theme(args.theme or settings.names("window", "themes")[0])
    return [Case(name, float(scale), look, settings.scene(name))
            for name in settings.names("phase0", "coords", "scenes")
            for scale in settings.numbers("phase0", "coords", "ring_scales")]


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    return [{"scene": case.scene, **case.named()} for case in cases]


class Watch(level0.RingListener):
    """Every commit's account (``frames``) AND the newest frame of each wake (``kept``)."""

    def __init__(self, reader: Any, most: int) -> None:
        super().__init__(reader)
        self.kept: "collections.deque[Tuple[int, np.ndarray]]" = collections.deque(maxlen=most)
        self._newest = int(reader.counter())

    def _take(self) -> None:
        super()._take()
        got = self._reader.read_latest(self._newest, False)
        if got is not None:
            frame, info = got
            self._newest = int(info["counter"])
            self.kept.append((int(info["capture_ns"]), frame))


@dataclass(frozen=True)
class Taken:
    """One case, captured: what was drawn, each step's settled frame, what every commit said, and
    where the window was."""
    drawn: List[Dict[str, Any]]
    frames: List[Optional[np.ndarray]]
    commits: List[Dict[str, Any]]
    ready: Dict[str, Any]
    ring_px: Tuple[int, int]
    server_pt: Optional[geometry.Box]
    ax_pt: Optional[geometry.Box]


def _placed(ready: Mapping[str, Any]) -> Tuple[Optional[geometry.Box], Optional[geometry.Box]]:
    """The test window's frame in points: the window server's, and Accessibility's (None: not given)."""
    from backend.ghost_hands import ax_windows

    pid, window_id = int(ready["pid"]), int(ready["window_id"])
    listed = ax_windows.server_windows(pid).get(window_id)
    server = tuple(float(v) for v in ax_windows.bounds_of(listed)) if listed else None
    return server, axread.frame(ax_windows.window_by_id(pid, window_id, strict=True))    # type: ignore[return-value]


async def _taken(case: Case, seed: int) -> Taken:
    ext = await level0.extension()
    steps = scenes.build(case.scene, testwindow.layout(), case.scene_settings, seed)
    rate = int(max(settings.numbers("capture", "fps")))
    async with testwindow.TestWindow(steps, seconds=float(case.scene_settings["seconds"]),
                                     theme_name=case.theme) as window:
        stream, reader = await asyncio.to_thread(
            level0._start, ext, int(window.ready["window_id"]), level0.Case(case.scene, rate, False, case.theme, {}),
            case.scale)
        try:
            watch = Watch(reader, int(settings.number("read", "keep_frames")))
            watch.start()
            drawn = await window.play()
            watch.stop()
            server, ax = await asyncio.to_thread(_placed, window.ready)
            ring = (int(reader.width), int(reader.height))
        finally:
            await asyncio.to_thread(stream.stop)
    return Taken(drawn, level2.settled(drawn, list(watch.kept)), watch.frames, dict(window.ready), ring, server, ax)


def _capture(taken: Taken) -> Optional[geometry.Capture]:
    said = next((c for c in reversed(taken.commits) if all(c.get("source_size") or (0, 0))), None)
    if taken.server_pt is None:
        return None
    buffer = tuple(int(v) for v in said["source_size"]) if said else taken.ring_px
    return geometry.Capture(taken.server_pt[:2], taken.server_pt[2:], buffer, taken.ring_px)   # type: ignore[arg-type]


# ------------------------------------------------------------------ where the window is
def _said_per_point(taken: Taken) -> Optional[float]:
    from backend.vision import change_notice, shm_frame_reader

    said = [change_notice.pixels_per_point(shm_frame_reader._change(c), taken.ring_px) for c in taken.commits]
    return next((value for value in reversed(said) if value is not None), None)


def _window_row(run: rows.Run, case: Case, taken: Taken, capture: geometry.Capture) -> None:
    measured, said = capture.per_point[0], _said_per_point(taken)
    probe = (capture.origin_pt[0] + capture.size_pt[0] / 3, capture.origin_pt[1] + capture.size_pt[1] / 3,
             capture.size_pt[0] / 3, capture.size_pt[1] / 3)
    last = taken.commits[-1] if taken.commits else {}
    metrics = {"per_point_measured": round(measured, 4), "reduction": round(capture.reduction[0], 4),
               "round_trip_error_pt": geometry.corner_errors(probe, geometry.round_trip(capture, probe))["max"],
               "display_scale": float(taken.ready["scale"]), "scale_factor_said": last.get("scale_factor"),
               "content_scale_said": last.get("content_scale")}
    if said is not None:
        metrics.update({"per_point_said": round(said, 4), "per_point_said_over_measured": round(said / measured, 4)})
    if taken.ax_pt is not None:
        metrics.update(textscore.named("ax_corner_error_pt", geometry.corner_errors(taken.server_pt, taken.ax_pt)))
    run.sample("coords_window", scenario=case.scene, case=case.named(), metrics=metrics,
               sizes={"ring_pixels": list(capture.ring_px), "buffer_pixels": list(capture.buffer_px),
                      "window_points": list(capture.size_pt), "content_rect_said": list(last.get("content_rect") or ())},
               outcome="ok" if said is not None else "scale_not_said", ax="given" if taken.ax_pt else "not_given")


# ------------------------------------------------------------------ what the source said changed
def _xywh(box: Sequence[float]) -> geometry.Box:
    return float(box[0]), float(box[1]), float(box[2] - box[0]), float(box[3] - box[1])


def _said(commits: Sequence[Mapping[str, Any]], ring: Tuple[int, int]) -> Tuple[List[geometry.Box], List[geometry.Box]]:
    """What *commits* said changed: as the ring stores it, and as production maps it into the ring."""
    from backend.vision import change_notice, shm_frame_reader

    raw = [tuple(float(v) for v in rect) for commit in commits for rect in commit.get("dirty") or ()]
    mapped = [_xywh(box) for commit in commits
              for box in change_notice.ring_boxes(shm_frame_reader._change(commit), ring)]
    return raw, mapped                                                # type: ignore[return-value]


def _scored(truth: geometry.Box, said: Sequence[geometry.Box], ring: Tuple[int, int]) -> Dict[str, Any]:
    factors = settings.numbers("phase0", "coords", "factors")
    return {"covered": round(geometry.covered(truth, said), 4), "beyond_px": round(geometry.beyond(said, ring), 2),
            **textscore.named("agrees_at", geometry.agreeing_factor(truth, said, ring, factors))}


def _dirty_rows(run: rows.Run, case: Case, taken: Taken) -> None:
    noise = int(settings.number("noise_levels"))
    for index in range(1, len(taken.drawn)):
        before, after = taken.frames[index - 1], taken.frames[index]
        if before is None or after is None or before.shape != after.shape:
            continue
        truth = level1.diff_box(before, after, noise)
        since = taken.drawn[index]["t_ns"]
        until = taken.drawn[index + 1]["t_ns"] if index + 1 < len(taken.drawn) else None
        commits = [c for c in taken.commits if c.get("changed") and c.get("dirty_given") and not c.get("dirty_overflow")
                   and c["capture_ns"] >= since and (until is None or c["capture_ns"] < until)]
        if truth is None or not commits:
            continue
        raw, mapped = _said(commits, taken.ring_px)
        box = tuple(float(v) for v in truth)
        run.sample("coords_dirty", scenario=case.scene, case=case.named(),
                   metrics={**textscore.named("raw", _scored(box, raw, taken.ring_px)),          # type: ignore[arg-type]
                            **textscore.named("production", _scored(box, mapped, taken.ring_px)),  # type: ignore[arg-type]
                            "commits": len(commits)},
                   sizes={"truth": list(truth), "ring_pixels": list(taken.ring_px),
                          "buffer_pixels": list(commits[-1]["source_size"])},
                   step=int(taken.drawn[index]["drawn"]), label=str(taken.drawn[index]["label"]))


# ------------------------------------------------------------------ where the text is
def _masked(capture: geometry.Capture, truth: geometry.Box) -> Optional[geometry.Box]:
    """Where the secret mask's projection puts *truth* (ring pixels): through the window's points."""
    from backend.vision.capture_geometry import CaptureGeometry

    place = CaptureGeometry(0, capture.origin_pt, capture.size_pt, capture.ring_px)
    box = place.to_pixels(geometry.ring_to_points(capture, truth))
    return _xywh(box) if box is not None else None


def _sides(expected: geometry.Box, found: geometry.Box) -> Dict[str, float]:
    return {"left": found[0] - expected[0], "top": found[1] - expected[1],
            "right": found[0] + found[2] - expected[0] - expected[2],
            "bottom": found[1] + found[3] - expected[1] - expected[3]}


def _text_row(run: rows.Run, case: Case, capture: geometry.Capture, step: Mapping[str, Any], frame: np.ndarray) -> None:
    lines, _ms = vision.read(vision.request(str(settings.get("phase0", "coords", "level"))), frame)
    read = {textscore.squeezed(line.text): geometry.unit_to_ring(capture, line.box) for line in lines}
    texts = level2.scaled_texts(step["boxes"], capture.ring_px[0] / (capture.size_pt[0] * float(step["scale"])))
    errors: List[float] = []
    mask_errors: List[float] = []
    sides: Dict[str, List[float]] = {}
    for text, box in texts:
        truth = tuple(float(v) for v in box)
        masked = _masked(capture, truth)                              # type: ignore[arg-type]
        mask_errors.extend([geometry.corner_errors(truth, masked)["max"]] if masked else [])   # type: ignore[arg-type]
        found = read.get(textscore.squeezed(text))
        if found is not None:
            errors.append(geometry.corner_errors(truth, found)["max"])                         # type: ignore[arg-type]
            for side, off in _sides(truth, found).items():                                     # type: ignore[arg-type]
                sides.setdefault(side, []).append(off)
    quantiles, per_point = settings.numbers("phase0", "quantiles"), capture.per_point[0]
    run.sample("coords_text", scenario=case.scene, case=case.named(), step=int(step["drawn"]), label=str(step["label"]),
               metrics={**textscore.named("corner_error_px", textscore.spread(errors, quantiles)),
                        **textscore.named("corner_error_pt", textscore.spread([e / per_point for e in errors], quantiles)),
                        **textscore.named("mask_error_px", textscore.spread(mask_errors, quantiles)),
                        **{f"offset_px.{side}": round(textscore.quantile(offs, 0.5), 2) for side, offs in sides.items()},
                        "texts": len(texts), "texts_found": len(errors)},
               outcome="ok" if errors else "no_text_matched")


async def _case(run: rows.Run, case: Case, seed: int) -> None:
    taken = await _taken(case, seed)
    capture = _capture(taken)
    if capture is None:
        run.sample("coords_window", scenario=case.scene, case=case.named(), outcome="window_not_listed")
        return
    _window_row(run, case, taken, capture)
    _dirty_rows(run, case, taken)
    for index in level2.chosen(len(taken.drawn), int(settings.number("phase0", "coords", "pictures"))):
        if taken.frames[index] is not None:
            step = {**taken.drawn[index], "scale": taken.ready["scale"]}
            await asyncio.to_thread(_text_row, run, case, capture, step, taken.frames[index])


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, os_reader: Any) -> None:
    for case in cases:
        guards.check_ready(os_reader)
        await _case(run, case, seed)


__all__: List[str] = ["CAPTURES", "Case", "Taken", "Watch", "describe", "plan", "run_cases"]
