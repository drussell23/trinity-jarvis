"""Does jarvis-audiod keep hearing while the screen is locked and the display sleeps?

Runs the real daemon (the production VPIO graph) through JARVIS's own
supervisor and link, records every event it sends, and records the session's
lock / unlock / display-sleep / display-wake / system-sleep notifications on
the same clock. At the end it summarises per phase.

Nothing is installed, nothing needs sudo, nothing on the system is changed.
No audio is saved: a turn's level (dBFS) is computed from its raw voice sample
in memory and only the number is written.

The daemon is given the recogniser vocabulary the live voice loop gives it
(``backend.voice.asr_context.install``): without it the recogniser runs
unbiased, and what it hears is not what JARVIS hears (2026-11-19: the name came
out as "darmis" and "jar is" in a run without it). Each turn's wake-phrase
readings (``backend.voice.wake_evidence.readings``) are recorded beside it:
numbers, never words.

With JARVIS NOT running:
    python scripts/voice/locked_capture_probe.py                  # Ctrl-C to end
    python scripts/voice/locked_capture_probe.py --summarize F    # summarise a recording again
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import sys
import threading
import time
from array import array
from pathlib import Path
from typing import Any, Dict, List, Optional

REPO = next(p for p in Path(__file__).resolve().parents if (p / "backend" / "core" / "state_dirs.py").is_file())
sys.path.insert(0, str(REPO))

try:
    from backend.core.state_dirs import get as _state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    try:
        from core.state_dirs import get as _state_dirs  # type: ignore[no-redef]
    except ModuleNotFoundError:  # run as a file: the checkout this file is in
        import sys as _sys
        from pathlib import Path as _Path

        _sys.path.insert(0, str(next(p for p in _Path(__file__).resolve().parents
                                     if (p / "backend" / "core" / "state_dirs.py").is_file())))
        from backend.core.state_dirs import get as _state_dirs  # type: ignore[no-redef]

UNLOCKED, LOCKED = "unlocked", "locked"


class Recorder:
    def __init__(self, path: Path) -> None:
        self.path = path
        self._fh = path.open("a", buffering=1)
        self._lock = threading.Lock()

    def write(self, kind: str, **fields: Any) -> None:
        row = {"t": time.time(), "kind": kind, **fields}
        with self._lock:
            self._fh.write(json.dumps(row, default=str) + "\n")
        if kind not in ("heartbeat", "pong", "transcript_partial", "voice_sample_processed"):
            brief = {k: v for k, v in fields.items() if k not in ("payload",)}
            print(time.strftime("%H:%M:%S"), kind, json.dumps(brief, default=str)[:160], flush=True)

    def close(self) -> None:
        with self._lock:
            self._fh.close()


def _dbfs(binary: bytes, start: int) -> Optional[float]:
    a = array("f")
    a.frombytes(binary[: len(binary) - len(binary) % 4])
    if sys.byteorder != "little":
        a.byteswap()
    xs = a[max(0, int(start)):]
    if not xs:
        return None
    rms = math.sqrt(sum(x * x for x in xs) / len(xs))
    return round(20 * math.log10(rms), 1) if rms > 0 else float("-inf")


def _slim(kind: str, p: Dict[str, Any]) -> Dict[str, Any]:
    if kind == "status":
        g = p.get("graph") or {}
        return {"state": p.get("state"), "degraded": p.get("degraded"),
                "input_device": g.get("input_device"), "output_device": g.get("output_device"),
                "sample_rate": g.get("input_sample_rate") or g.get("sample_rate")}
    keep = ("utterance_id", "text", "lost_frames", "reason", "detail", "error", "speech_ms", "voiced_ms",
            "silent_ms", "allowance_ms", "trails_ms", "clean_ms", "message", "code")
    return {k: p[k] for k in keep if k in p}


async def _daemon(rec: Recorder, stop: asyncio.Event) -> None:
    from backend.audio.mac_audio_daemon import AudioDaemonSupervisor
    from backend.audio.mac_audio_link import AudioDaemonLink, daemon_config

    # A probe's turns are not the speaker's conversation: what they teach about
    # turn timing is not kept for live JARVIS (turns still merge as they do live).
    sup = AudioDaemonSupervisor(link=AudioDaemonLink(
        config=lambda: {**daemon_config(), "JARVIS_AUDIOD_TURN_TIMING_PERSIST": "false"}))

    def on_frame(f: Any) -> None:
        p = f.payload
        kind = f.type
        fields = _slim(kind, p)
        if kind == "voice_sample" and f.binary:
            fields["dbfs"] = _dbfs(f.binary, int(p.get("clean_from_sample") or 0))
        if kind == "turn_end":
            from backend.voice.wake_evidence import readings
            fields["bias_reported"] = isinstance(p.get("bias"), dict)
            fields["wake"] = readings(p.get("bias"))
        rec.write(kind, **fields)

    sup.link.on("*", on_frame)
    # The vocabulary the live voice loop sends: what JARVIS's recogniser hears with.
    from backend.voice.asr_context import install as install_asr_context
    install_asr_context(sup.link)
    d = await sup.start()
    rec.write("probe_decision", run=d.run, reason=d.reason)
    if not d.run:
        stop.set()
        return
    up = await sup.link.wait_connected(timeout=float(_args.attach_timeout))
    rec.write("probe_attached", ok=up)
    if up:
        await sup.link.request_status()
    try:
        await asyncio.wait_for(stop.wait(), timeout=float(_args.max_seconds))
    except asyncio.TimeoutError:
        rec.write("probe_bound_reached", seconds=_args.max_seconds)
    finally:
        await sup.stop()
        rec.write("probe_daemon_stopped")


def _observe_session(rec: Recorder) -> None:
    """Register for the session notifications; delivered on the main run loop."""
    import Foundation
    import AppKit
    import Quartz
    import objc

    d = Quartz.CGSessionCopyCurrentDictionary() or {}
    rec.write("session_initial", locked=bool(d.get("CGSSessionScreenIsLocked", False)),
              on_console=bool(d.get("kCGSSessionOnConsoleKey", False)))

    class Observer(Foundation.NSObject):
        def note_(self, n):  # noqa: N802 -- Objective-C selector
            rec.write("session", name=str(n.name()))

    obs = Observer.alloc().init()
    dnc = Foundation.NSDistributedNotificationCenter.defaultCenter()
    for name in ("com.apple.screenIsLocked", "com.apple.screenIsUnlocked",
                 "com.apple.screensaver.didstart", "com.apple.screensaver.didstop"):
        dnc.addObserver_selector_name_object_(obs, objc.selector(obs.note_, signature=b"v@:@"), name, None)
    wnc = AppKit.NSWorkspace.sharedWorkspace().notificationCenter()
    for name in (AppKit.NSWorkspaceScreensDidSleepNotification, AppKit.NSWorkspaceScreensDidWakeNotification,
                 AppKit.NSWorkspaceWillSleepNotification, AppKit.NSWorkspaceDidWakeNotification,
                 AppKit.NSWorkspaceSessionDidResignActiveNotification,
                 AppKit.NSWorkspaceSessionDidBecomeActiveNotification):
        wnc.addObserver_selector_name_object_(obs, objc.selector(obs.note_, signature=b"v@:@"), name, None)
    _keep.append(obs)


_keep: List[Any] = []
_args: argparse.Namespace


# --------------------------------------------------------------------------- summary


def _phase_name(locked: bool, asleep: bool, system_asleep: bool) -> str:
    if system_asleep:
        return "system asleep"
    return ("locked" if locked else "unlocked") + (", display asleep" if asleep else "")


def summarize(path: Path) -> str:
    rows = sorted((json.loads(l) for l in path.read_text().splitlines() if l.strip()), key=lambda r: r["t"])
    # Measured from the first heartbeat after the link attached: the retries
    # while the daemon was still starting are not silence from a running one.
    attached = next((r["t"] for r in rows if r["kind"] == "probe_attached" and r.get("ok")), None)
    first_hb = next((r["t"] for r in rows if r["kind"] == "heartbeat" and (attached is None or r["t"] >= attached)), None)
    if first_hb is not None:
        # State reports (the device, a lock) still count; only timing is measured from here.
        rows = [dict(r, t=max(r["t"], first_hb)) if r["kind"] == "status" else r
                for r in rows if r["t"] >= first_hb or r["kind"] in ("session_initial", "session", "status")]
        rows.sort(key=lambda r: r["t"])
    ended = next((r["t"] for r in rows if r["kind"] in ("probe_bound_reached", "probe_ending")), None)
    if ended is not None:
        rows = [r for r in rows if r["t"] <= ended]
    locked = asleep = sysasleep = False
    seen_lock = False
    segments: List[Dict[str, Any]] = []

    def open_segment(t: float) -> None:
        name = _phase_name(locked, asleep, sysasleep)
        if seen_lock and name == "unlocked":
            name = "unlocked (after)"
        elif name == "unlocked":
            name = "unlocked (before)"
        segments.append({"name": name, "start": t, "end": t, "rows": []})

    for r in rows:
        k = r["kind"]
        if k == "session_initial":
            locked = bool(r.get("locked"))
            seen_lock = seen_lock or locked
            open_segment(max(r["t"], first_hb or r["t"]))
            continue
        if not segments:
            open_segment(r["t"])
        if k == "session":
            n = r.get("name", "")
            before = (locked, asleep, sysasleep)
            if n.endswith("screenIsLocked"):
                locked = True; seen_lock = True
            elif n.endswith("screenIsUnlocked"):
                locked = False
            elif "ScreensDidSleep" in n:
                asleep = True
            elif "ScreensDidWake" in n:
                asleep = False
            elif "WillSleep" in n:
                sysasleep = True
            elif "DidWake" in n and "Screens" not in n:
                sysasleep = False
            if (locked, asleep, sysasleep) != before:
                segments[-1]["end"] = r["t"]
                open_segment(r["t"])
            segments[-1]["rows"].append(r)
            continue
        segments[-1]["rows"].append(r)
        segments[-1]["end"] = r["t"]

    hb_all = [r["t"] for r in rows if r["kind"] == "heartbeat"]
    intervals = [b - a for a, b in zip(hb_all, hb_all[1:])]
    typical = statistics.median(intervals) if intervals else None

    out = [f"recording: {path}", f"heartbeat interval (median, whole run): "
           f"{typical:.2f} s" if typical else "heartbeats: none received"]
    unlocked_levels: List[float] = []
    verdict: Dict[str, str] = {}
    for s in segments:
        rs = s["rows"]
        by = lambda k: [r for r in rs if r["kind"] == k]  # noqa: E731
        hb = [r["t"] for r in by("heartbeat")]
        edges = [s["start"]] + hb + [s["end"]]
        max_gap = max((b - a for a, b in zip(edges, edges[1:])), default=0.0)
        turns = [r for r in by("turn_end") if (r.get("text") or "").strip()]
        wake = [w for r in by("turn_end") for w in r.get("wake") or ()]
        levels = [r["dbfs"] for r in by("voice_sample") if isinstance(r.get("dbfs"), (int, float)) and r["dbfs"] != float("-inf")]
        if s["name"].startswith("unlocked"):
            unlocked_levels += levels
        devices = sorted({str(r.get("input_device")) for r in by("status") if r.get("input_device")})
        degraded = [r.get("degraded") for r in by("status") if r.get("degraded")]
        dur = s["end"] - s["start"]
        out += ["", f"== {s['name']}  ({dur:.0f} s, {time.strftime('%H:%M:%S', time.localtime(s['start']))}"
                    f"-{time.strftime('%H:%M:%S', time.localtime(s['end']))})",
                f"   heartbeats {len(hb)}, longest silence from the daemon {max_gap:.1f} s",
                f"   speech onsets {len(by('speech_start'))}, turns with words {len(turns)}",
                f"   wake-phrase readings: {sum(w['accepted'] for w in wake)} won, "
                f"{sum(not w['accepted'] for w in wake)} lost"
                + (f" (by {sorted(round(w['deficit_per_letter'], 2) for w in wake if not w['accepted'])} per letter)"
                   if any(not w['accepted'] for w in wake) else ""),
                f"   capture gaps {len(by('capture_gap'))} ({sum(int(r.get('lost_frames') or 0) for r in by('capture_gap'))} frames),"
                f" raw-tap stalls {len(by('raw_tap_stalled'))}, overloads {len(by('audio_overload'))},"
                f" link lost {len(by('link_down'))}, errors {len(by('error'))}",
                f"   input devices {devices or '-'}" + (f"; DEGRADED: {degraded}" if degraded else ""),
                f"   turn levels dBFS {levels or '-'}"]
        for t in turns[:8]:
            out.append(f"     heard: {t['text'][:90]!r}")
        if s["name"] not in ("unlocked (before)", "unlocked (after)", "system asleep") and dur > 0:
            # Every tolerance is read from the run itself: a silence is a
            # miss when it outlasts the daemon's own miss allowance.
            import os
            misses = int(os.environ.get("JARVIS_AUDIOD_HEARTBEAT_MISSES", "3") or 3)
            continuous = typical is not None and max_gap <= typical * misses and not by("link_down")
            heard = bool(turns)
            verdict[f"{s['name']} from {time.strftime('%H:%M:%S', time.localtime(s['start']))}"] = ("HEARS" if heard and continuous and not degraded else
                                  "NOT HEARD" if continuous else "DAEMON SILENT") + \
                                 f" (continuous={continuous}, turns={len(turns)}, degraded={bool(degraded)})"
    out += ["", "== verdict"]
    if not verdict:
        out.append("   no locked or display-asleep phase was recorded: lock the screen during the run")
    for k, v in verdict.items():
        out.append(f"   {k}: {v}")
    if unlocked_levels:
        out.append(f"   unlocked turn levels for comparison: median {statistics.median(unlocked_levels):.1f} dBFS")
    return "\n".join(out)


def main() -> int:
    global _args
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--summarize", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--max-seconds", type=float, default=900.0)
    ap.add_argument("--attach-timeout", type=float, default=120.0)
    _args = ap.parse_args()
    if _args.summarize:
        print(summarize(_args.summarize))
        return 0

    from backend.core.supervisor_singleton import is_supervisor_running
    running, state = is_supervisor_running()
    if running:
        print(f"JARVIS is running (pid {(state or {}).get('pid', '?')}); stop it first -- the probe must own the daemon.")
        return 2

    out = _args.out or (_state_dirs().log_dir / f"locked_capture_{time.strftime('%Y%m%d_%H%M%S')}.jsonl")
    out.parent.mkdir(parents=True, exist_ok=True)
    rec = Recorder(out)
    print(f"recording to {out}\nlock (Ctrl-Cmd-Q), speak, `pmset displaysleepnow`, speak, unlock, then Ctrl-C here.\n", flush=True)

    from PyObjCTools import AppHelper
    _observe_session(rec)
    loop = asyncio.new_event_loop()
    stop = asyncio.Event()

    def run() -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(_daemon(rec, stop))
        finally:
            AppHelper.callAfter(AppHelper.stopEventLoop)

    worker = threading.Thread(target=run, name="probe-daemon", daemon=False)
    worker.start()
    try:
        AppHelper.runConsoleEventLoop(installInterrupt=True)
    finally:
        rec.write("probe_ending")
        loop.call_soon_threadsafe(stop.set)
        worker.join()
        rec.close()
    print("\n" + summarize(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
