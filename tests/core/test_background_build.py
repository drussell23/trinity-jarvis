"""A product being rebuilt never stands between the user and the voice or the
face (PR 12).

2026-11-18: the first boot after JARVISKit/Package.swift changed rebuilt the
audio daemon and queued the HUD behind it for the one compiler; neither was
started until its rebuild finished, though a runnable build of each was on
disk -- no halo, no menu-bar item, no voice. And when the kernel was ended
without a teardown, the build went on compiling for nobody.

* ``owned_process.BackgroundBuild``: begun at once, awaited only with nothing
  runnable, and "a newer product has landed" only once the build finished.
* the face runs the build that is there and moves onto the new one;
* the daemon does too, but only between conversations;
* ``tethered_run``: a build whose owner is gone ends its own process group.
"""
from __future__ import annotations

import asyncio
import os
import plistlib
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, List, Optional

import pytest

from backend.core import native_build as nb
from backend.core.owned_process import BackgroundBuild


async def _until(cond: Any, budget_s: float = 5.0) -> bool:
    end = time.monotonic() + budget_s
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.01)
    return bool(cond())


def _past(path: Path, seconds: float = 3600.0) -> None:
    then = time.time() - seconds
    os.utime(path, (then, then))


# -- the policy ---------------------------------------------------------------------------------

def test_a_build_is_begun_once_and_waited_on_only_when_asked() -> None:
    calls: List[str] = []
    release = asyncio.Event

    async def go() -> None:
        gate = release()

        async def build() -> str:
            calls.append("build")
            await gate.wait()
            return "built"

        b = BackgroundBuild(build, lambda: None)
        b.begin()
        b.begin()
        await asyncio.sleep(0)
        assert calls == ["build"] and not b.finished           # begun once, not awaited
        gate.set()
        await b.wait()
        assert b.finished and calls == ["build"]

    asyncio.run(go())


def test_a_newer_product_counts_only_once_the_build_has_finished() -> None:
    stamp = {"now": 100.0}

    async def go() -> None:
        gate = asyncio.Event()

        async def build() -> None:
            await gate.wait()

        b = BackgroundBuild(build, lambda: stamp["now"])
        b.begin()
        stamp["now"] = 200.0                                   # written mid-build: maybe half a product
        await asyncio.sleep(0)
        assert not b.landed_since(100.0)
        gate.set()
        await b.wait()
        assert b.landed_since(100.0)
        assert not b.landed_since(200.0)                       # the one running is the new one
        assert not b.landed_since(None)                        # nothing known to be running

    asyncio.run(go())


def test_a_failed_or_cancelled_build_ends_the_wait_and_a_cancelled_waiter_is_cancelled() -> None:
    async def go() -> None:
        async def fails() -> None:
            raise RuntimeError("compiler error")

        b = BackgroundBuild(fails, lambda: None)
        await b.wait()                                         # its owner reports it; the wait ends
        assert b.finished

        async def forever() -> None:
            await asyncio.Event().wait()

        c = BackgroundBuild(forever, lambda: None)
        c.begin()
        await asyncio.sleep(0)
        c.cancel()
        await c.wait()                                         # the build was cancelled: not this wait
        assert c.finished

        d = BackgroundBuild(forever, lambda: None)
        waiter = asyncio.ensure_future(d.wait())
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert not d.finished                                  # the shield kept the build
        d.cancel()

    asyncio.run(go())


def test_an_unreadable_stamp_is_nothing_newer() -> None:
    async def go() -> None:
        async def build() -> None:
            return None

        def broken() -> Optional[float]:
            raise OSError("gone")

        b = BackgroundBuild(build, broken)
        await b.wait()
        assert b.stamp() is None and not b.landed_since(1.0)

    asyncio.run(go())


# -- the audio daemon ---------------------------------------------------------------------------

class _Topology:
    async def resolve(self, **_: Any) -> Any:
        from backend.core.host_topology import AudioEvidence, EngineEvidence, HostRole, TopologyReading
        return TopologyReading(HostRole.MAC_STANDALONE, "darwin", False,
                               AudioEvidence(True, 1, 1, source="test"), EngineEvidence(False))


class _Link:
    connected = False

    def __init__(self) -> None:
        import types
        self.stats = types.SimpleNamespace(connects=0)

    async def start(self) -> None: ...
    async def close(self) -> None: ...


def _fast_daemon(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {"JARVIS_AUDIOD_HEALTH_INTERVAL_S": "0.02", "JARVIS_AUDIOD_SUPERVISE_BACKOFF_BASE_S": "0.01",
                        "JARVIS_AUDIOD_SUPERVISE_BACKOFF_CAP_S": "0.02", "JARVIS_AUDIOD_STOP_GRACE_S": "0.3"}.items():
        monkeypatch.setenv(name, value)


def test_a_stale_daemon_runs_while_it_is_rebuilt_and_moves_only_between_conversations(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.audio import mac_audio_daemon as mad
    _fast_daemon(monkeypatch)
    binary = tmp_path / "jarvis-audiod"
    binary.write_text("#!/bin/sh\n")
    _past(binary)
    session = {"busy": ""}
    monkeypatch.setattr(mad, "voice_session_active", lambda: session["busy"])

    async def go() -> None:
        gate = asyncio.Event()
        procs: List[subprocess.Popen] = []

        async def build() -> nb.BuildResult:
            await gate.wait()
            binary.write_text("#!/bin/sh\n# rebuilt\n")         # lands newer than the one running
            return nb.BuildResult(True, True, "built")

        link = _Link()

        def spawn() -> subprocess.Popen:
            procs.append(subprocess.Popen(["sleep", "30"]))
            link.stats.connects += 1                          # the link authenticates to each new daemon
            return procs[-1]

        async def probe() -> bool:
            return bool(procs) and procs[-1].poll() is None

        sup = mad.AudioDaemonSupervisor(topology=_Topology(), spawn=spawn, probe=probe, link=link,
                                        binary=binary, offline=True, build=build)
        try:
            assert (await sup.start()).run
            assert await _until(lambda: len(procs) == 1)
            assert not sup._building.finished                 # started while the rebuild runs

            session["busy"] = "a reply is being spoken"
            gate.set()
            assert await _until(lambda: sup._building.finished)
            # The check ran with the new build there, and held it for the session...
            assert await _until(lambda: sup._move_waits == "a reply is being spoken")
            await asyncio.sleep(0.5)                          # ...longer than a stop would take
            assert len(procs) == 1 and procs[0].poll() is None  # never cut off mid-conversation

            session["busy"] = ""
            assert await _until(lambda: len(procs) == 2)
            assert procs[0].poll() is not None and procs[1].poll() is None
            await asyncio.sleep(0.2)
            assert len(procs) == 2                            # moved once, not on every check
        finally:
            await sup.stop()
            for p in procs:
                if p.poll() is None:
                    p.kill()
                p.wait()

    asyncio.run(go())


def test_an_adopted_daemon_is_not_moved(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """This supervisor's own daemon died and another one answered on the
    socket (adopted): a newer build is not this supervisor's cue to shut that
    one down -- while its own daemon, in the same state, is moved."""
    from backend.audio import mac_audio_daemon as mad
    _fast_daemon(monkeypatch)
    binary = tmp_path / "jarvis-audiod"
    binary.write_text("#!/bin/sh\n")
    _past(binary)
    monkeypatch.setattr(mad, "voice_session_active", lambda: "")

    class Link(_Link):
        connected = True

        def __init__(self) -> None:
            super().__init__()
            self.shut: List[str] = []

        async def shutdown_daemon(self, why: str) -> None:
            self.shut.append(why)

    async def moved(adopted: bool) -> Any:
        link = Link()

        async def build() -> nb.BuildResult:
            return nb.BuildResult(True, True, "built")

        spawned: List[subprocess.Popen] = []

        def spawn() -> subprocess.Popen:
            spawned.append(subprocess.Popen(["sleep", "30"]))
            link.stats.connects += 1
            return spawned[-1]

        async def probe() -> bool:
            return bool(spawned) and spawned[-1].poll() is None

        sup = mad.AudioDaemonSupervisor(topology=_Topology(), spawn=spawn, probe=probe, link=link,
                                        binary=binary, offline=True, build=build)
        sup.proc = subprocess.Popen(["sleep", "30"])
        try:
            sup._running_built = binary.stat().st_mtime
            sup.adopted = adopted
            binary.write_text("#!/bin/sh\n# rebuilt\n")
            _past(binary, -60)                                # landed newer than the one running
            await sup._building.wait()
            return await sup._move_to_new_build(), link.shut
        finally:
            for proc in [sup.proc, *spawned]:
                if proc is not None and proc.poll() is None:
                    proc.kill()
                    proc.wait()

    assert asyncio.run(moved(adopted=True)) == (False, [])
    assert asyncio.run(moved(adopted=False)) == (True, ["a newer build"])


# -- the face -----------------------------------------------------------------------------------

def _bundle(app: Path) -> Path:
    from backend.ui import hud_face as hf
    (app / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
    with open(app / "Contents" / "Info.plist", "wb") as fh:
        plistlib.dump({"CFBundleExecutable": "HUD", "CFBundleIdentifier": "t.hud", hf.ROLES_PLIST_KEY: [hf.ROLE]}, fh)
    exe = app / "Contents" / "MacOS" / "HUD"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    return exe


def test_a_stale_face_shows_while_it_is_rebuilt_and_moves_onto_the_new_build(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.ui import hud_face as hf
    for name, value in {"JARVIS_HUD_HEALTH_INTERVAL_S": "0.02", "JARVIS_HUD_SUPERVISE_BACKOFF_BASE_S": "0.01",
                        "JARVIS_HUD_SUPERVISE_BACKOFF_CAP_S": "0.02", "JARVIS_HUD_START_BUDGET_S": "0.3",
                        "JARVIS_HUD_STOP_GRACE_S": "0.3"}.items():
        monkeypatch.setenv(name, value)
    app = tmp_path / "HUD.app"
    exe = _bundle(app)
    _past(exe)

    async def go() -> None:
        gate = asyncio.Event()
        procs: List[subprocess.Popen] = []

        async def build() -> nb.BuildResult:
            await gate.wait()
            exe.write_text("#!/bin/sh\n# rebuilt\n")
            return nb.BuildResult(True, True, "built")

        def spawn(argv: List[str], env: dict) -> subprocess.Popen:
            procs.append(subprocess.Popen(["sleep", "30"]))
            return procs[-1]

        sup = hf.HUDFaceSupervisor(port=lambda: 8123, topology=_Topology(), find=lambda: hf.read_bundle(app),
                                   build=build, spawn=spawn,
                                   running=lambda bundle_id: [(p.pid, app) for p in procs if p.poll() is None],
                                   native_face=lambda: True, face_check=lambda copy: False)
        try:
            assert (await sup.start()).run
            assert await _until(lambda: len(procs) == 1)
            assert not sup._building.finished                 # the halo is up while the app rebuilds
            gate.set()
            assert await _until(lambda: len(procs) == 2)
            assert procs[0].poll() is not None and procs[1].poll() is None
            await asyncio.sleep(0.2)
            assert len(procs) == 2
        finally:
            await sup.stop()
            for p in procs:
                if p.poll() is None:
                    p.kill()
                p.wait()

    asyncio.run(go())


# -- a build whose owner is gone ends its own group ---------------------------------------------

def _tethered(argv: List[str], parent: int, log: Path) -> subprocess.Popen:
    from backend.core.ouroboros.cli.audio_daemon_reflex import spawn_detached
    from backend.core.owned_process import bound_to
    from backend.core.tethered_run import command
    proc = spawn_detached(command(argv), env=bound_to(parent=parent), log=log)
    assert proc is not None
    return proc


def _group(pgid: int) -> List[int]:
    out = subprocess.run(["ps", "-axo", "pid=,pgid="], capture_output=True, text=True).stdout.split("\n")
    return [int(a) for a, b in (line.split() for line in out if line.strip()) if int(b) == pgid]


def test_the_tethered_program_s_exit_code_is_the_tether_s(tmp_path: Path) -> None:
    proc = _tethered([sys.executable, "-c", "raise SystemExit(7)"], os.getpid(), tmp_path / "t.log")
    assert proc.wait(timeout=30) == 7


def test_a_tethered_tree_dies_with_its_killed_owner_on_every_platform(tmp_path: Path) -> None:
    """The property the POSIX group tests below pin, asked of the process TREE
    so it holds on Windows too (a kill-on-close Job Object there, no groups)."""
    psutil = pytest.importorskip("psutil")
    owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    grandchild = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)"
    proc = _tethered([sys.executable, "-c", grandchild], owner.pid, tmp_path / "t.log")
    tree: List = []
    try:
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            tree = [p for p in psutil.Process(proc.pid).children(recursive=True)
                    if "time.sleep(60)" in " ".join(p.cmdline())]
            if len(tree) >= 2:                                # the program and the child it started
                break
            time.sleep(0.1)
        assert len(tree) >= 2, tree
        owner.kill()                                          # no teardown: only the tether can notice
        owner.wait()
        assert proc.wait(timeout=30) is not None
        gone, alive = psutil.wait_procs(tree, timeout=10)
        assert alive == [], alive
    finally:
        for p in tree:
            try:
                p.kill()
            except psutil.Error:
                pass
        if owner.poll() is None:
            owner.kill()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups (Windows: the tree test above)")
def test_a_build_whose_owner_is_killed_ends_its_whole_group(tmp_path: Path) -> None:
    owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    proc = _tethered(["sh", "-c", "sleep 60 & sleep 60"], owner.pid, tmp_path / "t.log")
    try:
        deadline = time.monotonic() + 15
        while len(_group(proc.pid)) < 3 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert len(_group(proc.pid)) >= 3                     # tether, sh, and the build's own child
        owner.kill()                                          # no teardown: only the build's side can notice
        owner.wait()
        assert proc.wait(timeout=20) is not None
        deadline = time.monotonic() + 10
        while _group(proc.pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _group(proc.pid) == []
    finally:
        for pid in _group(proc.pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups and SIGTERM delivery")
def test_a_tether_told_to_stop_ends_the_build(tmp_path: Path) -> None:
    proc = _tethered(["sleep", "60"], os.getpid(), tmp_path / "t.log")
    try:
        deadline = time.monotonic() + 15
        while len(_group(proc.pid)) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        proc.send_signal(signal.SIGTERM)
        assert proc.wait(timeout=20) is not None
        deadline = time.monotonic() + 10
        while _group(proc.pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _group(proc.pid) == []
    finally:
        for pid in _group(proc.pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


def test_native_builds_run_tethered_to_the_kernel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core.ouroboros.cli import audio_daemon_reflex as reflex
    seen: dict = {}

    def spawn(argv: list, *, cwd: Any = None, env: Any = None, log: Any = None) -> Any:
        seen.update(argv=argv, env=env)
        return None

    monkeypatch.setattr(reflex, "spawn_detached", spawn)
    artifact = nb.Artifact(name="thing", title="the thing", product=lambda: None, sources=(tmp_path,),
                           command=("swift", "build"), cwd=tmp_path)
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path / "logs"))
    code, why = nb._run_build(artifact, 5.0, lambda: False)
    assert (code, why) == (None, "the build could not be started")
    assert seen["argv"][1].endswith("tethered_run.py") and seen["argv"][2] == "--"
    assert seen["argv"][-2:] == ["swift", "build"]
    assert seen["env"]["JARVIS_PARENT_PID"] == str(os.getpid())
