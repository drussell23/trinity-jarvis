"""level0 -- capture: what rate can this Mac hold, and what does each rate cost when nothing reads the frames?

One case is one scene captured at one rate with ``skip_idle_frames`` on or
off. The stream is the production one, made with its capture scope
(``capture_scope.scoped_stream``), writing the production frame ring; the
harness only listens to the ring's wake and reads what each commit SAID
(``changes_since``: no pixel is copied while a case is timed).

Rows of a case (``what``):

``frame``    one committed frame: when it was displayed and when it reached
             the ring, on the ring's one clock. ``compositor_lead_ns`` (and
             ``display_to_ring_ms``, the same in ms) is signed: the capture
             source stamps the refresh a frame is shown at, and a frame can
             arrive before it. Its outcome says whether that sat inside the
             bound the display's live refresh gives (``clock``).
``drawn``    one step of the scene: when the window drew it, and how long
             until the first changed frame after it was in the ring.
``capture``  the case as a whole: the display's live refresh and the rate
             envelope the policy locks (``active_target_fps``, never above
             that refresh, and ``active_floor_fps``), frames asked for and
             delivered, changed
             commits, beats and the longest gap between them, the ring's
             frame in pixels and bytes, bytes written per second, and what
             it cost (CPU, wake-ups and footprint of the harness, the test
             window and the processes the policy names; the thermal state).
"""
from __future__ import annotations

import asyncio
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

from . import clock, guards, rows, scenes, settings, testwindow
from .settings import Refused

_MB = 1024 * 1024


@dataclass(frozen=True)
class Case:
    scene: str
    fps: int
    skip_idle: bool
    theme: str
    scene_settings: Mapping[str, Any]

    def named(self) -> Dict[str, Any]:
        said: Dict[str, Any] = {"fps": self.fps, "skip_idle": self.skip_idle, "theme": self.theme}
        if "frames_per_s" in self.scene_settings:
            said["scene_fps"] = self.scene_settings["frames_per_s"]
        return said


def _scene_variants(name: str) -> List[Dict[str, Any]]:
    """A scene's settings, once per pace when it names several (video: 30 and 60)."""
    base = settings.scene(name)
    paces = base.get("frames_per_s")
    if isinstance(paces, list):
        return [{**base, "frames_per_s": pace} for pace in paces]
    return [base]


def plan(scene_names: Sequence[str], rates: Sequence[float], theme: str) -> List[Case]:
    """Every case of a run: each scene (and pace) x each rate x skip_idle on and off."""
    return [Case(name, int(fps), skip, testwindow.theme(theme), variant)
            for name in scene_names for variant in _scene_variants(name)
            for fps in rates for skip in settings.flags("capture", "skip_idle_frames")]


async def extension() -> Any:
    """The capture extension, loaded the one way JARVIS loads it (``capture_extension``): rebuilt
    off the loop when its sources changed, never a build older than them, and a rebuild after it
    was loaded said at once. A direct import would measure whatever build is on disk, and would
    also hide a later rebuild from ``capture_extension``'s own check. :class:`Refused` says why
    it cannot be had."""
    from backend.vision import capture_extension

    try:
        return await capture_extension.ensure_loaded()
    except capture_extension.Unavailable as exc:
        raise Refused(exc.reason) from exc


class Costs:
    """CPU, wake-ups and footprint of some processes, between two readings."""

    def __init__(self, reader: Any, pids: Mapping[str, Optional[int]]) -> None:
        self._reader, self._pids = reader, dict(pids)
        self._at, self._before = time.monotonic(), self._read()

    @classmethod
    def of(cls, reader: Any, own: Mapping[str, int]) -> "Costs":
        """*own* (name -> pid), and the processes the policy names, found by executable name."""
        wanted = set(settings.names("costs", "processes"))
        found: Dict[str, Optional[int]] = {name: None for name in wanted}
        for pid in reader.all_pids():
            name = os.path.basename(reader.exe_path(pid))
            if name in wanted and found[name] is None:
                found[name] = pid
        return cls(reader, {**found, **own})

    def _read(self) -> Dict[str, Any]:
        return {name: self._reader.usage(pid) if pid is not None else None for name, pid in self._pids.items()}

    def metrics(self) -> Dict[str, Any]:
        """Per process: CPU ms per second, wake-ups per second, footprint; ``unreadable``
        for one this user may not read (the window server), ``not_running`` for one not found."""
        elapsed, after = max(1e-9, time.monotonic() - self._at), self._read()
        out: Dict[str, Any] = {}
        for name, pid in self._pids.items():
            was, now = self._before[name], after[name]
            if was is None or now is None:
                out[f"cost.{name}"] = "not_running" if pid is None else "unreadable"
                continue
            out[f"cpu_ms_per_s.{name}"] = round((now.cpu_ns - was.cpu_ns) / 1e6 / elapsed, 2)
            out[f"wakeups_per_s.{name}"] = round((now.wakeups - was.wakeups) / elapsed, 1)
            out[f"footprint_mb.{name}"] = round(now.footprint / _MB, 1)
        return out


class RingListener:
    """Hears every commit of a ring through its wake, and keeps what each said."""

    def __init__(self, reader: Any) -> None:
        self._reader, self._after = reader, int(reader.counter())
        self.frames: List[Dict[str, Any]] = []
        self.lapped = 0
        self._fd = int(reader.wake_fd())
        if self._fd < 0:
            raise Refused(f"the ring has no wake for this process: {reader.last_error}")

    def start(self) -> None:
        asyncio.get_running_loop().add_reader(self._fd, self._woken)

    def stop(self) -> None:
        asyncio.get_running_loop().remove_reader(self._fd)
        self._take()                                     # what was committed since the last wake

    def _woken(self) -> None:
        self._reader.ack_wake()
        self._take()

    def _take(self) -> None:
        got = self._reader.changes_since(self._after)
        if not got:
            return
        self.lapped += 1 if got["lapped"] else 0
        self.frames.extend(got["changes"])
        self._after = int(got["counter"])


def _stream_config(ext: Any, case: Case, name: str, scale: Optional[float] = None) -> Any:
    config = ext.StreamConfig()
    if scale is not None:
        config.resolution_scale = scale                  # the ring's pixels per point (live sight: the default)
    config.target_fps = case.fps
    config.output_format = "raw"
    config.use_gpu_acceleration = True
    config.skip_idle_frames = case.skip_idle
    config.shm_name = name
    return config


def _start(ext: Any, window_id: int, case: Case, scale: Optional[float] = None) -> Any:
    """The production stream, scoped (the policy's allow list and the test window's own app), started
    (blocking). Raises :class:`Refused` saying why not."""
    from backend.vision import capture_scope

    config = _stream_config(ext, case, f"/jsb.{os.getpid()}.{time.monotonic_ns() % 1_000_000}", scale)
    try:
        stream, _scope = capture_scope.scoped_stream(ext, window_id, config, testwindow.granted())
    except capture_scope.ScopeUnsettled as exc:
        raise Refused(f"the capture scope could not be decided: {exc}") from exc
    if not stream.start():
        raise Refused(f"the capture stream did not start: {stream.last_error()}")
    reader = ext.RingReader(config.shm_name)
    if not reader.open():
        stream.stop()
        raise Refused(f"the frame ring could not be read: {reader.last_error}")
    return stream, reader


def _counters(reader: Any) -> Dict[str, int]:
    return {"frames": int(reader.counter()), "changed": int(reader.content_seq()), "beats": int(reader.beat_count()),
            "quarantined": int(reader.quarantined())}


def _frame_rows(run: rows.Run, case: Case, frames: List[Dict[str, Any]], bounds: Tuple[int, int]) -> int:
    """A row per frame, judged against *bounds* (``clock.bounds_ns``); how many were outside them."""
    outside = 0
    for frame in frames:
        shown, arrived = int(frame.get("display_time_ns") or 0), int(frame["capture_ns"])
        lead = clock.lead_ns(arrived, shown)
        took = {"display_to_ring_ms": round(lead / 1e6, 3), "compositor_lead_ns": lead} if lead is not None else {}
        outcome = clock.delivered(lead, bounds)
        outside += outcome != clock.OK
        run.sample("frame", scenario=case.scene, case=case.named(), metrics=took, outcome=outcome,
                   stages={"display_ns": shown, "capture_ns": arrived},
                   counter=int(frame["counter"]), changed=bool(frame.get("changed")))
    return outside


def _drawn_rows(run: rows.Run, case: Case, drawn: List[Dict[str, Any]], frames: List[Dict[str, Any]]) -> None:
    changed = sorted(int(f["capture_ns"]) for f in frames if f.get("changed"))
    for step in drawn:
        after = next((at for at in changed if at >= step["t_ns"]), None)
        took = {"draw_to_ring_ms": round((after - step["t_ns"]) / 1e6, 3)} if after is not None else {}
        run.sample("drawn", scenario=case.scene, case=case.named(), metrics=took,
                   stages={"drawn_ns": int(step["t_ns"]), "capture_ns": after or 0},
                   outcome="ok" if after is not None else "not_captured", step=int(step["drawn"]), label=step["label"])


def _capture_row(run: rows.Run, case: Case, seconds: float, window: testwindow.TestWindow, reader: Any,
                 delta: Mapping[str, int], more: Mapping[str, Any]) -> None:
    frame_bytes = int(reader.frame_size)
    metrics = {"asked_fps": case.fps, "delivered_fps": round(delta["frames"] / seconds, 2),
               "changed_fps": round(delta["changed"] / seconds, 2), "beats_per_s": round(delta["beats"] / seconds, 2),
               "bytes_per_s": round(delta["frames"] * frame_bytes / seconds), "quarantined": delta["quarantined"],
               "steps_shown": window.done.get("shown"), "steps_skipped": window.done.get("skipped"), **more}
    run.sample("capture", scenario=case.scene, case=case.named(), metrics=metrics,
               sizes={"ring_pixels": [int(reader.width), int(reader.height)], "frame_bytes": frame_bytes,
                      "window_pixels": window.ready["pixels"], "window_scale": window.ready["scale"]},
               outcome="ok" if delta["frames"] or case.skip_idle else "nothing_delivered", seconds=round(seconds, 3))


async def run_case(run: rows.Run, case: Case, *, seed: int, target: str, os_reader: Any) -> None:
    """One case: the window up, the stream on it (or on the display), the scene played, the rows written."""
    ext = await extension()
    seconds = float(case.scene_settings["seconds"])
    steps = scenes.build(case.scene, testwindow.layout(), case.scene_settings, seed)
    async with testwindow.TestWindow(steps, seconds=seconds, theme_name=case.theme) as window:
        window_id = int(window.ready["window_id"]) if target == "window" else 0
        stream, reader = await asyncio.to_thread(_start, ext, window_id, case)
        try:
            listener = RingListener(reader)
            costs = Costs.of(os_reader, {"harness": os.getpid(), "test_window": int(window.ready["pid"])})
            before, started = _counters(reader), time.monotonic()
            reader.take_beat_gap_max_ns()                # the gap is counted from here
            listener.start()
            drawn = await window.play()
            listener.stop()
            elapsed, after = time.monotonic() - started, _counters(reader)
            more = {**costs.metrics(), "beat_gap_max_ms": round(reader.take_beat_gap_max_ns() / 1e6, 2),
                    "lapped_reads": listener.lapped, "early_frames": int(stream.get_stats().early_frames),
                    "thermal_state": os_reader.power()["thermal_state"]}
        finally:
            await asyncio.to_thread(stream.stop)
        hz = clock.refresh_hz(window.ready.get("refresh_hz"))
        outside = _frame_rows(run, case, listener.frames, clock.bounds_ns(clock.period_ns(hz)))
        _drawn_rows(run, case, drawn, listener.frames)
        _capture_row(run, case, elapsed, window, reader, {k: after[k] - before[k] for k in after},
                     {**more, "refresh_hz": hz, "frames_outside_delivery_bound": outside, **clock.envelope(hz)})


async def run_cases(run: rows.Run, cases: Sequence[Case], *, seed: int, target: str, os_reader: Any) -> None:
    """Every case in turn. Before each: the run must still be alone and the screen showing
    (``guards.check_ready``); the memory recorder is told."""
    from . import observe

    for case in cases:
        guards.check_ready(os_reader)
        observe.mark(f"{case.scene}.fps{case.fps}.{'skip' if case.skip_idle else 'all'}")
        await run_case(run, case, seed=seed, target=target, os_reader=os_reader)


def describe(cases: Sequence[Case]) -> List[Dict[str, Any]]:
    return [{"scene": case.scene, **case.named(), "seconds": case.scene_settings.get("seconds")} for case in cases]


__all__ = ["Case", "Costs", "RingListener", "describe", "extension", "plan", "run_case", "run_cases"]
