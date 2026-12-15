"""testwindow -- the harness's side of the test window: start it, play a scene, hear what was drawn.

The window runs as a small app of its own (``sight_bench.window.bundle_id``).
The capture scope names applications by bundle id and captures none it
cannot name (``backend.vision.capture_scope``), and a bare Python process
has no bundle id: so the window's process is started through an app bundle
made here (an ``Info.plist`` and a link to this interpreter), which is what
gives a process its identity on macOS. Nothing is installed: the bundle
lives in the benchmark's cache folder.
"""
from __future__ import annotations

try:
    from backend.core import state_dirs
except ModuleNotFoundError:  # imported with only backend/ on sys.path (as core.*)
    from core import state_dirs  # type: ignore[no-redef]

import asyncio
import collections
import json
import os
import plistlib
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import scenes, settings
from .settings import Refused

_REPO = Path(__file__).resolve().parents[3]


def layout() -> scenes.Layout:
    """The test window's layout, from the policy."""
    return scenes.Layout(settings.number("window", "width_pt"), settings.number("window", "height_pt"),
                         tuple(sorted(settings.numbers("window", "font_pt"))))


def theme(name: str) -> str:
    known = settings.names("window", "themes")
    if name not in known:
        raise Refused(f"sight_bench.window.themes has no theme {name!r} (it has: {', '.join(known)})")
    return name


def app_bundle(into: Optional[Path] = None) -> Path:
    """The test window's app bundle, made if missing or stale; returns its executable."""

    bundle_id = str(settings.get("window", "bundle_id"))
    root = (into or state_dirs.get().ensure("cache", "bench", "sight")) / "SightBenchWindow.app" / "Contents"
    executable = root / "MacOS" / "sight-bench-window"
    info = {"CFBundleIdentifier": bundle_id, "CFBundleName": "JARVIS Sight Benchmark",
            "CFBundleExecutable": executable.name, "CFBundlePackageType": "APPL", "LSUIElement": True}
    plist = root / "Info.plist"
    executable.parent.mkdir(parents=True, exist_ok=True)
    if not plist.exists() or plistlib.loads(plist.read_bytes()) != info:
        plist.write_bytes(plistlib.dumps(info))
    if not executable.is_symlink() or os.readlink(executable) != sys.executable:
        executable.unlink(missing_ok=True)
        executable.symlink_to(sys.executable)
    return executable


def window_command() -> tuple:
    """(argv, env) that start the window's process with this interpreter's own modules."""
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(entry for entry in sys.path if entry)}
    return [str(app_bundle()), "-m", "scripts.benchmarks.sight.window"], env


def granted() -> List[str]:
    """What a benchmark's stream is granted beside the policy's allow list
    (``capture_scope.may_be_seen``): the test window's own app, for that
    stream's lifetime, and nothing else."""
    return [str(settings.get("window", "bundle_id"))]


class TestWindow:
    """One scene in the test window. ``async with``: the window is on screen
    inside, gone after. :meth:`play` runs the scene and returns what was drawn."""

    __test__ = False                                     # not a test class, whatever its name starts with

    def __init__(self, steps: List[scenes.Step], *, seconds: float, theme_name: str,
                 window_layout: Optional[scenes.Layout] = None) -> None:
        self.steps, self.seconds = steps, float(seconds)
        self.theme, self.layout = theme(theme_name), window_layout or layout()
        self.ready: Dict[str, Any] = {}
        self.drawn: List[Dict[str, Any]] = []
        self.done: Dict[str, Any] = {}
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._errors: "collections.deque[str]" = collections.deque(maxlen=20)
        self._hearing: Optional["asyncio.Task[None]"] = None

    async def __aenter__(self) -> "TestWindow":
        argv, env = window_command()
        self._proc = await asyncio.create_subprocess_exec(
            *argv, cwd=str(_REPO), env=env, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        self._hearing = asyncio.ensure_future(self._hear_errors(self._proc))
        spec = {"steps": [step.as_dict() for step in self.steps], "seconds": self.seconds, "theme": self.theme,
                "width_pt": self.layout.width_pt, "height_pt": self.layout.height_pt}
        await self._send(json.dumps(spec, separators=(",", ":")))
        try:
            line = await asyncio.wait_for(self._line(), settings.number("window", "ready_timeout_s"))
        except (asyncio.TimeoutError, Refused) as exc:
            await self.__aexit__(None, None, None)
            raise Refused(f"the test window did not come up: {exc or 'timed out'}") from exc
        self.ready = line["ready"]
        return self

    async def __aexit__(self, *exc: Any) -> None:
        proc, self._proc = self._proc, None
        try:
            if proc is not None and proc.returncode is None:
                proc.stdin.close()                       # end of file: the window leaves
                await asyncio.wait_for(proc.wait(), settings.number("window", "ready_timeout_s"))
        except (asyncio.TimeoutError, OSError):
            proc.kill()
            await proc.wait()
        finally:
            if self._hearing is not None:
                self._hearing.cancel()

    async def _hear_errors(self, proc: "asyncio.subprocess.Process") -> None:
        """What the window's process says on stderr, the last lines kept: why it ended, if it does."""
        assert proc.stderr is not None
        async for raw in proc.stderr:
            self._errors.append(raw.decode(errors="replace").rstrip())

    async def _ended(self) -> Refused:
        assert self._proc is not None
        code = await self._proc.wait()
        if self._hearing is not None:
            await asyncio.wait({self._hearing})          # every line it said before it ended
        said = " | ".join(self._errors) or "it said nothing"
        return Refused(f"the test window's process ended (exit {code}): {said}")

    async def _send(self, text: str) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        self._proc.stdin.write(text.encode() + b"\n")
        await self._proc.stdin.drain()

    async def _line(self) -> Dict[str, Any]:
        assert self._proc is not None and self._proc.stdout is not None
        raw = await self._proc.stdout.readline()
        if not raw:
            raise await self._ended()
        return json.loads(raw)

    async def play(self) -> List[Dict[str, Any]]:
        """Run the scene to its end. Returns every step drawn: its index, when, and its boxes."""
        await self._send("go")
        while not self.done:
            line = await asyncio.wait_for(self._line(), self.seconds + settings.number("window", "ready_timeout_s"))
            if "drawn" in line:
                self.drawn.append(line)
            self.done = line.get("done") or {}
        return self.drawn
