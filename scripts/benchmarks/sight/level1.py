"""level1 -- notice: how fast, and at what cost, does Python learn that the screen changed?

Two kinds of case, both on the test window (or the display, when allowed):

``notice``
    The PRODUCTION pipeline (``FramePipeline``, as a live session makes it:
    the policy's capture rate, its ring, its frame-gate thread, its motion
    gate) with one subscriber. Nothing of the pipeline is changed; its own
    calls are timed where they run (:class:`GateProbe`). Rows:

    ``take``     one frame the pipeline copied out of the ring: the ring's
                 word (``ring_word_ms``), the copy (``copy_ms``, bytes), the
                 motion gate on it (``gate_ms``: dHash and mean luminance),
                 and whether it was kept.
    ``noticed``  one step of the scene: from the moment the window drew it
                 to the moment a subscriber was handed a frame captured
                 after it (``notice_ms``), and Python's share of that
                 (``ring_to_handed_ms``). When the frame says when it is
                 displayed: ``glass_to_notice_ns``, how long after it was
                 on the glass it was handed over (never negative), and its
                 signed ``compositor_lead_ns`` (``clock``).
    ``notice``   the case: frames handed per second, takes, the frame-gate
                 thread's CPU, and how late the event loop ran meanwhile.

``accuracy``
    The ring's own word on "changed" against the pixels. On each wake the
    newest frame is copied and compared with the last one copied: did the
    pixels differ, did a commit in between say so, and do the regions it
    named cover the pixels that differ. Where the ring's word is right,
    the copy and the hash above are work done for nothing. Not timed.

    A difference of no more than ``sight_bench.noise_levels`` in every
    channel is NOISE, not a change: about a second after a window stops
    changing, the capture source delivers it once more with scattered
    pixels one level off (measured 2026-12-11: 1,371 pixels of a 960 x 600
    window, at most 2 levels). Such a frame is its own outcome.
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import numpy as np

from . import clock, guards, level0, rows, scenes, settings, testwindow
from .settings import Refused

GATE_THREAD = "frame-gate"                   # FramePipeline._off_loop's worker (its thread_name_prefix)
PROBED = ("_take_frame", "_ring_changed", "_should_process")
Box = Tuple[int, int, int, int]


@dataclass(frozen=True)
class Case:
    kind: str                                # notice | accuracy
    scene: str
    skip_idle: bool
    theme: str
    scene_settings: Mapping[str, Any]

    def named(self) -> Dict[str, Any]:
        said: Dict[str, Any] = {"kind": self.kind, "skip_idle": self.skip_idle, "theme": self.theme}
        if "frames_per_s" in self.scene_settings:
            said["scene_fps"] = self.scene_settings["frames_per_s"]
        return said


def plan(scene_names: Sequence[str], theme: str) -> List[Case]:
    """Each scene (and pace) noticed with idle frames skipped and not, then checked for accuracy."""
    variants = [(name, variant) for name in scene_names for variant in level0._scene_variants(name)]
    look = testwindow.theme(theme)
    noticed = [Case("notice", name, skip, look, variant)
               for name, variant in variants for skip in settings.flags("capture", "skip_idle_frames")]
    return noticed + [Case("accuracy", name, False, look, variant) for name, variant in variants]


class GateProbe:
    """Times the production gate where it runs: every ``_take_frame`` of one pipeline, and inside it
    the ring's word, the copy and the motion gate. One take at a time (the pipeline's one worker)."""

    def __init__(self, pipeline: Any) -> None:
        missing = [name for name in PROBED if not callable(getattr(pipeline, name, None))]
        if missing:
            raise Refused(f"the production pipeline has no {', '.join(missing)}: this probe is out of date")
        self.takes: List[Dict[str, Any]] = []
        self._now: Dict[str, Any] = {}
        self._readers: List[Any] = []
        self._take = pipeline._take_frame
        pipeline._take_frame = self._taking
        self._pipeline = pipeline
        self._time(pipeline, "_ring_changed", "ring_word_ms")
        self._time(pipeline, "_should_process", "gate_ms")

    def capture(self) -> Dict[str, Any]:
        """What the stream was asked for and what its ring bore: the rate keeper's
        status (``asked_fps`` its last rate) and the ring's health (``ring_*``)."""
        keeper = getattr(self._pipeline, "rate_keeper", None)
        status = keeper.status() if keeper is not None else {}
        health = self._pipeline.ring_health.status()
        return {"asked_fps": status.get("fps"), "rate_mode": status.get("mode"),
                "rate_changes": status.get("changes"), **{f"ring_{k}": v for k, v in health.items()}}

    def _time(self, obj: Any, method: str, key: str) -> None:
        inner = getattr(obj, method)

        def timed(*args: Any, **kwargs: Any) -> Any:
            started = time.perf_counter_ns()
            try:
                return inner(*args, **kwargs)
            finally:
                self._now[key] = round((time.perf_counter_ns() - started) / 1e6, 4)
        setattr(obj, method, timed)

    def _taking(self, reader: Any) -> Any:
        if not any(one is reader for one in self._readers):
            self._readers.append(reader)
            self._time(reader, "read_latest", "copy_ms")
        self._now = {}
        started = time.perf_counter_ns()
        frame, keep = self._take(reader)
        took = dict(self._now, take_ms=round((time.perf_counter_ns() - started) / 1e6, 4),
                    copied=frame is not None, kept=bool(keep))
        if frame is not None:
            took["bytes"] = int(frame.data.nbytes)
            info = getattr(reader, "last_info", None) or {}
            took["capture_ns"] = int(info.get("capture_ns") or 0)
            took["display_time_ns"] = int(info.get("display_time_ns") or 0)
        self.takes.append(took)
        return frame, keep


class LoopLag:
    """How late the event loop runs a timer, sampled for as long as it is on."""

    def __init__(self, every_s: float) -> None:
        self._every = every_s
        self.late_ms: List[float] = []
        self._task: Optional["asyncio.Task[None]"] = None

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        while True:
            due = loop.time() + self._every
            await asyncio.sleep(self._every)
            self.late_ms.append(max(0.0, (loop.time() - due) * 1000))

    def __enter__(self) -> "LoopLag":
        self._task = asyncio.ensure_future(self._run())
        return self

    def __exit__(self, *exc: Any) -> None:
        if self._task is not None:
            self._task.cancel()


def gate_thread_cpu_ns(os_reader: Any) -> Optional[int]:
    """CPU this process's frame-gate thread(s) have used; None when none is named so."""
    found = [t.cpu_ns for t in os_reader.threads(os.getpid()) or [] if t.name.startswith(GATE_THREAD)]
    return sum(found) if found else None


def _quantiles(values: Sequence[float], name: str) -> Dict[str, float]:
    from backend.core.sovereign_observer.report import quantile

    if not values:
        return {}
    return {f"{name}_p50": round(quantile(values, 0.5), 3), f"{name}_p95": round(quantile(values, 0.95), 3),
            f"{name}_max": round(max(values), 3)}


def handed_frames(takes: Sequence[Mapping[str, Any]], handed_ns: Sequence[int]) -> List[Tuple[int, int]]:
    """``(captured, handed)`` per frame a subscriber got: the kept takes and the hand-overs, in order."""
    kept = [int(take["capture_ns"]) for take in takes if take["kept"]]
    return list(zip(kept, handed_ns))


def pipeline_on(window_id: int, **options: Any) -> Any:
    """The production pipeline as a live session makes it, on *window_id* (0: the display). Beside
    the policy's allow list it is granted the test window's own app and nothing else."""
    from backend.vision.realtime.frame_pipeline import FramePipeline

    return FramePipeline(use_sck=True, motion_detect=True, window_id=window_id,
                         granted_apps=testwindow.granted(), **options)


def delivered(takes: Sequence[Mapping[str, Any]]) -> List[int]:
    """When each new frame the window server delivered was captured, in order -- kept by the
    motion gate or not: what the screen gave, before anything chose among it."""
    return sorted(int(take["capture_ns"]) for take in takes if take["copied"] and take.get("capture_ns"))


def displayed(takes: Sequence[Mapping[str, Any]]) -> Dict[int, int]:
    """When each kept frame is on the glass, by when it was captured (a frame whose source did
    not say is left out)."""
    return {int(take["capture_ns"]): int(take["display_time_ns"])
            for take in takes if take["kept"] and take.get("display_time_ns")}


def _noticed(step: Mapping[str, Any], got: Tuple[int, int], shown: Mapping[int, int]) -> Dict[str, Any]:
    """What a ``noticed`` row measures: from the step drawn, from the ring, and from the glass."""
    captured, at = got
    took: Dict[str, Any] = {"notice_ms": round((at - step["t_ns"]) / 1e6, 3),
                            "ring_to_handed_ms": round((at - captured) / 1e6, 3)}
    lead = clock.lead_ns(captured, shown.get(captured, 0))
    if lead is not None:
        took.update(clock.glass(shown[captured], notice=at), compositor_lead_ns=lead)
    return took


def _noticed_rows(run: rows.Run, case: Any, drawn: Sequence[Mapping[str, Any]],
                  handed: Sequence[Tuple[int, int]], shown: Optional[Mapping[int, int]] = None,
                  screen: Sequence[int] = ()) -> None:
    """Per step: the first frame handed over that was captured after it was drawn, and the first
    the window server delivered after it (``delivered_ns``; 0: none -- the run's validity reads it).
    (*case*: any level's -- its scene and what it is called; *shown*: :func:`displayed`; *screen*:
    :func:`delivered`.)"""
    for step in drawn:
        got = next(((captured, at) for captured, at in handed if captured >= step["t_ns"]), None)
        took = _noticed(step, got, shown or {}) if got else {}
        run.sample("noticed", scenario=case.scene, case=case.named(), metrics=took,
                   stages={"drawn_ns": int(step["t_ns"]), "capture_ns": got[0] if got else 0,
                           "handed_ns": got[1] if got else 0,
                           "delivered_ns": next((at for at in screen if at >= step["t_ns"]), 0)},
                   outcome="ok" if got else "not_noticed", step=int(step["drawn"]), label=step["label"])


def _take_rows(run: rows.Run, case: Case, takes: Sequence[Mapping[str, Any]]) -> None:
    for take in takes:
        if not take["copied"]:
            continue
        metrics = {key: take[key] for key in ("ring_word_ms", "copy_ms", "gate_ms", "take_ms") if key in take}
        run.sample("take", scenario=case.scene, case=case.named(), metrics=metrics, sizes={"bytes": take["bytes"]},
                   outcome="kept" if take["kept"] else "dropped")


async def _first_frame(pipeline: Any, first: asyncio.Event) -> None:
    """The pipeline's first frame handed over, or :class:`Refused` saying why there is none."""
    waiting = asyncio.ensure_future(first.wait())
    capture = getattr(pipeline, "_capture_task", None)
    try:
        await asyncio.wait({waiting, capture} if capture is not None else {waiting},
                           timeout=settings.number("capture", "start_timeout_s"),
                           return_when=asyncio.FIRST_COMPLETED)
    finally:
        waiting.cancel()
    if first.is_set():
        return
    raise Refused(f"the production pipeline handed over no frame: "
                  f"{pipeline.failure or 'none within capture.start_timeout_s'}")


def _notice_row(run: rows.Run, case: Case, seconds: float, probe: GateProbe, handed: int, lag: LoopLag,
                cpu_ns: Optional[int]) -> None:
    copied = [take for take in probe.takes if take["copied"]]
    run.sample("notice", scenario=case.scene, case=case.named(), seconds=round(seconds, 3), metrics={
        **probe.capture(), "handed_per_s": round(handed / seconds, 2),
        "takes": len(probe.takes), "copied": len(copied), "kept": sum(1 for take in copied if take["kept"]),
        "copied_bytes_per_s": round(sum(take["bytes"] for take in copied) / seconds),
        "gate_thread_cpu_ms_per_s": round(cpu_ns / 1e6 / seconds, 2) if cpu_ns is not None else "not_found",
        **_quantiles(lag.late_ms, "loop_late_ms")})


async def notice_case(run: rows.Run, case: Case, *, seed: int, target: str, os_reader: Any) -> None:
    """One ``notice`` case: the production pipeline on the test window, its gate timed where it runs."""
    seconds = float(case.scene_settings["seconds"])
    steps = scenes.build(case.scene, testwindow.layout(), case.scene_settings, seed)
    handed_ns: List[int] = []
    first = asyncio.Event()
    async with testwindow.TestWindow(steps, seconds=seconds, theme_name=case.theme) as window:
        pipeline = pipeline_on(int(window.ready["window_id"]) if target == "window" else 0,
                               skip_idle_frames=case.skip_idle)
        probe = GateProbe(pipeline)
        pipeline.subscribe(lambda frame, number, stamp: (handed_ns.append(time.monotonic_ns()), first.set()))
        await pipeline.start()
        try:
            await _first_frame(pipeline, first)
            started, cpu_before = time.monotonic(), gate_thread_cpu_ns(os_reader)
            with LoopLag(settings.number("notice", "loop_probe_ms") / 1000) as lag:
                drawn = await window.play()
            elapsed, cpu_after = time.monotonic() - started, gate_thread_cpu_ns(os_reader)
        finally:
            await pipeline.stop()
    cpu = cpu_after - (cpu_before or 0) if cpu_after is not None else None
    _noticed_rows(run, case, drawn, handed_frames(probe.takes, handed_ns), displayed(probe.takes),
                  delivered(probe.takes))
    _take_rows(run, case, probe.takes)
    _notice_row(run, case, elapsed, probe, len(handed_ns), lag, cpu)


def level_diff(before: np.ndarray, after: np.ndarray) -> np.ndarray:
    """Per pixel, the most any channel differs by (0-255)."""
    return np.abs(before.astype(np.int16) - after.astype(np.int16)).max(axis=2)


def diff_box(before: np.ndarray, after: np.ndarray, above: int = 0) -> Optional[Box]:
    """(x, y, w, h) of the smallest box holding every pixel that differs by more than *above*
    levels in some channel; None when none does."""
    differs = level_diff(before, after) > above
    ys, xs = np.flatnonzero(differs.any(axis=1)), np.flatnonzero(differs.any(axis=0))
    if ys.size == 0:
        return None
    return int(xs[0]), int(ys[0]), int(xs[-1] - xs[0] + 1), int(ys[-1] - ys[0] + 1)


def ring_rects(change: Mapping[str, Any]) -> List[Tuple[float, float, float, float]]:
    """A commit's dirty regions in the RING's pixels (they are said in the delivered buffer's)."""
    (width, height), (source_w, source_h) = change["size"], change["source_size"]
    sx = width / source_w if source_w else 1.0
    sy = height / source_h if source_h else 1.0
    return [(x * sx, y * sy, w * sx, h * sy) for x, y, w, h in change["dirty"]]


def covers(dirty: Sequence[Sequence[float]], box: Box, slack: float = 1.0) -> bool:
    """Whether the regions' bounds hold *box* (to within *slack* pixels: a scaled edge is not whole)."""
    if not dirty:
        return False
    left, top = min(r[0] for r in dirty), min(r[1] for r in dirty)
    right, bottom = max(r[0] + r[2] for r in dirty), max(r[1] + r[3] for r in dirty)
    x, y, w, h = box
    return left - slack <= x and top - slack <= y and x + w <= right + slack and y + h <= bottom + slack


def judge(before: np.ndarray, after: np.ndarray, between: Sequence[Mapping[str, Any]], lapped: bool,
          noise: int = 0) -> Dict[str, Any]:
    """Two frames copied one after the other, and what the commits between them said. A
    difference of at most *noise* levels is not a change (``noise_only``)."""
    peak = int(level_diff(before, after).max())
    box = diff_box(before, after, noise) if peak > noise else None
    dirty = [rect for change in between for rect in ring_rects(change)]
    localized = bool(between) and all(c["dirty_given"] and not c["dirty_overflow"] for c in between)
    return {"differs": box is not None, "said_changed": any(c["changed"] for c in between), "lapped": lapped,
            "noise_only": 0 < peak <= noise, "peak_levels": peak,
            "localized": localized, "covered": covers(dirty, box) if box is not None and localized else None,
            "frame_area": after.shape[0] * after.shape[1], "diff_area": box[2] * box[3] if box else 0,
            "dirty_area": round(sum(r[2] * r[3] for r in dirty))}


def verdict(found: Mapping[str, Any]) -> str:
    if found["lapped"]:
        return "lapped"
    if found.get("noise_only"):
        return "noise_and_said" if found["said_changed"] else "noise_not_said"
    return {(True, True): "changed_and_said", (True, False): "changed_not_said",
            (False, True): "said_not_changed", (False, False): "unchanged_and_not_said"}[
        (bool(found["differs"]), bool(found["said_changed"]))]


class Comparer:
    """On each delivery: the newest frame against the last one copied, and the ring's word between.
    It asks to be woken by EVERY delivery (``probe``), not only by the ones the ring calls a change:
    a change the ring did not say is what it looks for."""

    def __init__(self, reader: Any, noise: int = 0) -> None:
        self._reader, self._after, self._noise = reader, int(reader.counter()), noise
        self._last: Optional[np.ndarray] = None
        self.found: List[Dict[str, Any]] = []
        self._fd = int(reader.wake_fd())

    def start(self) -> None:
        asyncio.get_running_loop().add_reader(self._fd, self.compare)
        self._reader.probe()

    def stop(self) -> None:
        asyncio.get_running_loop().remove_reader(self._fd)
        self._take()                                         # what was committed since the last wake

    def compare(self) -> None:
        self._reader.ack_wake()
        self._reader.probe()                                 # the next delivery too, changed or not
        self._take()

    def _take(self) -> None:
        got = self._reader.read_latest(self._after, False)
        said = self._reader.changes_since(self._after)       # asked after the copy: it holds the frame copied
        if got is None or not said:
            return
        frame, info = got
        between = [c for c in said["changes"] if c["counter"] <= info["counter"]]
        self._after = int(info["counter"])
        if self._last is not None and self._last.shape == frame.shape:
            self.found.append(judge(self._last, frame, between, bool(said["lapped"]), self._noise))
        self._last = frame


def _accuracy_rows(run: rows.Run, case: Case, found: Sequence[Mapping[str, Any]]) -> None:
    for one in found:
        metrics = {"diff_fraction": round(one["diff_area"] / one["frame_area"], 5),
                   "dirty_fraction": round(one["dirty_area"] / one["frame_area"], 5), "peak_levels": one["peak_levels"]}
        if one["covered"] is not None:
            metrics["dirty_covers_diff"] = int(one["covered"])
        run.sample("accuracy", scenario=case.scene, case=case.named(), metrics=metrics, outcome=verdict(one),
                   localized=bool(one["localized"]))


async def accuracy_case(run: rows.Run, case: Case, *, seed: int, target: str, os_reader: Any) -> None:
    """One ``accuracy`` case: the ring's word on what changed, against the pixels, at the highest rate."""
    ext = await level0.extension()
    seconds = float(case.scene_settings["seconds"])
    steps = scenes.build(case.scene, testwindow.layout(), case.scene_settings, seed)
    stream_case = level0.Case(case.scene, int(max(settings.numbers("capture", "fps"))), False, case.theme, {})
    async with testwindow.TestWindow(steps, seconds=seconds, theme_name=case.theme) as window:
        window_id = int(window.ready["window_id"]) if target == "window" else 0
        stream, reader = await asyncio.to_thread(level0._start, ext, window_id, stream_case)
        try:
            comparer = Comparer(reader, int(settings.number("noise_levels")))
            comparer.start()
            await window.play()
            comparer.stop()
        finally:
            await asyncio.to_thread(stream.stop)
    _accuracy_rows(run, case, comparer.found)


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, target: str, os_reader: Any) -> None:
    """Every case in turn. Before each: the run must still be alone and the screen showing
    (``guards.check_ready``); the memory recorder is told."""
    from . import observe

    for case in cases:
        guards.check_ready(os_reader)
        observe.mark(f"{case.kind}.{case.scene}.{'skip' if case.skip_idle else 'all'}")
        runner = notice_case if case.kind == "notice" else accuracy_case
        await runner(run, case, seed=seed, target=target, os_reader=os_reader)


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    return [{"scene": case.scene, **case.named(), "seconds": case.scene_settings.get("seconds")} for case in cases]


__all__ = ["Case", "Comparer", "GateProbe", "LoopLag", "covers", "describe", "diff_box", "displayed",
           "handed_frames", "judge", "pipeline_on",
           "plan", "ring_rects", "run_cases", "verdict"]
