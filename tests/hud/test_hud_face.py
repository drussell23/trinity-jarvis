"""The supervisor's ownership of the HUD as JARVIS's face: whether, how, health, stop.

The real app is never started: the bundle is a directory with an Info.plist
built here, the spawner and the "is a copy running" probe are injected, and a
real child process (``sleep`` / ``sh``) stands in where an exit code or a
signal matters. Nothing is written outside ``tmp_path``.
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
from typing import Any, Callable, Dict, List, Optional

import pytest

from backend.core import owned_process
from backend.core.host_topology import AudioEvidence, EngineEvidence, HostRole, TopologyReading
from backend.ui import hud_face as hf

BUNDLE_ID = "test.jarvis.hud"


class FakeTopology:
    def __init__(self, role: HostRole) -> None:
        self.reading = TopologyReading(role, "darwin" if "mac" in role.value else "linux", role is HostRole.WSL_ENGINE,
                                       AudioEvidence(True, 1, 1, source="test"), EngineEvidence(False))

    async def resolve(self, **_: Any) -> TopologyReading:
        return self.reading


def make_app(root: Path, *, roles: Optional[List[str]] = None, name: str = "HUD", config: str = "Release",
             bundle_id: str = BUNDLE_ID) -> Path:
    app = root / config / f"{name}.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    info: Dict[str, Any] = {"CFBundleExecutable": name, "CFBundleIdentifier": bundle_id}
    if roles is not None:
        info[hf.ROLES_PLIST_KEY] = roles
    with open(app / "Contents" / "Info.plist", "wb") as fh:
        plistlib.dump(info, fh)
    exe = app / "Contents" / "MacOS" / name
    exe.write_text("#!/bin/sh\nexit 0\n")
    exe.chmod(0o755)
    return app


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name, value in {"JARVIS_HUD_HEALTH_INTERVAL_S": "0.05", "JARVIS_HUD_SUPERVISE_BACKOFF_BASE_S": "0.01",
                        "JARVIS_HUD_SUPERVISE_BACKOFF_CAP_S": "0.02", "JARVIS_HUD_STOP_GRACE_S": "0.5",
                        "JARVIS_HUD_START_BUDGET_S": "0.5", "JARVIS_HUD_START_FIRST_PAUSE_S": "0.01",
                        "JARVIS_LOG_DIR": str(tmp_path / "logs")}.items():
        monkeypatch.setenv(name, value)
    for name in ("JARVIS_UI_FACE", "JARVIS_HUD_APP", "JARVIS_HUD_DERIVED_DATA", hf.BACKEND_URL_ENV,
                 hf.RECONNECT_CAP_ENV, "JARVIS_HUD_BACKEND_HOST"):
        monkeypatch.delenv(name, raising=False)
    hf.reset_hud_face()


class Harness:
    """A supervisor whose app, spawner and system probe are stand-ins."""

    def __init__(self, tmp_path: Path, *, argv: Optional[List[str]] = None, roles: Optional[List[str]] = None,
                 role: HostRole = HostRole.MAC_STANDALONE, native_face: bool = True, built: bool = True) -> None:
        self.app = make_app(tmp_path / "Products", roles=["face"] if roles is None else roles)
        self.argv = argv or ["sleep", "30"]
        self.spawned: List[Dict[str, Any]] = []
        self.procs: List[subprocess.Popen] = []
        # Copies somebody else started: (pid, is it a face build).
        self.others: List[tuple] = []
        self.alive_pids: set = set()
        self.port = 8123
        bundle = hf.read_bundle(self.app) if built else None
        self.sup = hf.HUDFaceSupervisor(port=lambda: self.port, topology=FakeTopology(role), spawn=self.spawn,
                                        running=self.running, find=lambda: bundle,
                                        native_face=lambda: native_face, face_check=self.face_check,
                                        alive=lambda pid: pid in self.alive_pids)

    def spawn(self, argv: List[str], env: Dict[str, str]) -> subprocess.Popen:
        self.spawned.append({"argv": argv, "env": env})
        proc = subprocess.Popen(self.argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        self.procs.append(proc)
        return proc

    def running(self, bundle_id: str) -> List[tuple]:
        assert bundle_id == BUNDLE_ID                 # asked by the identifier the BUILT app declares
        ours = [(p.pid, self.app) for p in self.procs if p.poll() is None]
        return [(pid, Path(f"/elsewhere/{pid}.app")) for pid, _ in self.others] + ours

    def face_check(self, copy: tuple) -> bool:
        for pid, face in self.others:
            if pid == copy[0]:
                return face
        return True

    def cleanup(self) -> None:
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()


async def _until(cond: Callable[[], bool], budget_s: float = 5.0) -> bool:
    end = time.monotonic() + budget_s
    while time.monotonic() < end:
        if cond():
            return True
        await asyncio.sleep(0.01)
    return cond()


# -- whether ---------------------------------------------------------------

@pytest.mark.parametrize("role,run", [(HostRole.MAC_STANDALONE, True), (HostRole.MAC_BODY_WITH_REMOTE_ENGINE, True),
                                      (HostRole.WSL_ENGINE, False), (HostRole.LINUX_HOST, False)])
def test_the_face_is_shown_only_on_the_mac(tmp_path: Path, role: HostRole, run: bool) -> None:
    d = asyncio.run(Harness(tmp_path, role=role).sup.decide())
    assert d.run is run, d.reason
    if not run:
        assert "only on the Mac" in d.reason


def test_the_hud_starts_only_when_it_is_this_boots_face(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whether is one answer (backend.core.ui_face), asked, not re-derived."""
    h = Harness(tmp_path, native_face=False)
    d = asyncio.run(h.sup.start())
    assert not d.run and "not this boot's face" in d.reason and not h.spawned
    # Unset, the supervisor asks ui_face itself: JARVIS_UI_FACE=web leaves the HUD out.
    monkeypatch.setenv("JARVIS_UI_FACE", "web")
    sup = hf.HUDFaceSupervisor(port=lambda: 1, topology=FakeTopology(HostRole.MAC_STANDALONE))
    assert sup._chosen() is False
    monkeypatch.setenv("JARVIS_UI_FACE", "both")
    assert sup._chosen() is True


def test_an_unbuilt_app_a_supervisor_cannot_build_is_a_reason_that_names_the_build(tmp_path: Path) -> None:
    h = Harness(tmp_path, built=False)
    d = asyncio.run(h.sup.start())
    assert not d.run and "not built" in d.reason and hf.BUILD_COMMAND in d.reason
    assert not h.spawned and (hf.repo_root() / hf.BUILD_COMMAND).is_file()


def test_an_older_build_is_not_started(tmp_path: Path) -> None:
    """It opened the microphone and started a backend of its own."""
    for roles in ([], ["standalone"]):
        h = Harness(tmp_path / str(len(roles)), roles=roles)
        d = asyncio.run(h.sup.start())
        assert not d.run and "older build" in d.reason and "microphone" in d.reason and not h.spawned
        assert hf.bundle_problem(hf.read_bundle(h.app)) in d.reason
    assert hf.bundle_problem(None).startswith("the HUD app is not built")
    assert hf.bundle_problem(hf.read_bundle(Harness(tmp_path / "face").app)) == ""


# -- which app ---------------------------------------------------------------

def test_the_newest_build_that_declares_hud_roles_is_found(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    products = tmp_path / "DD" / "Build" / "Products"
    old = make_app(products, roles=["standalone", "face"], config="Debug")
    new = make_app(products, roles=["standalone", "face"], config="Release")
    make_app(products, roles=None, name="Other", config="Release")      # not a HUD: declares no roles
    past = time.time() - 3600
    os.utime(old / "Contents" / "MacOS" / "HUD", (past, past))
    monkeypatch.setenv("JARVIS_HUD_DERIVED_DATA", str(tmp_path / "DD"))
    found = hf.find_app()
    assert found is not None and found.path == new and found.bundle_id == BUNDLE_ID and "face" in found.roles
    os.utime(new / "Contents" / "MacOS" / "HUD", (past - 60, past - 60))
    assert hf.find_app().path == old
    # The operator's own app wins, whatever it declares (the decision judges it).
    monkeypatch.setenv("JARVIS_HUD_APP", str(products / "Release" / "Other.app"))
    assert hf.find_app().roles == ()
    monkeypatch.setenv("JARVIS_HUD_APP", str(tmp_path / "missing.app"))
    assert hf.find_app() is None


# (Whether a build is current -- its sources against what it was built from --
# is backend.core.native_build's: tests/core/test_native_build.py.)


# -- how ---------------------------------------------------------------------

def test_the_app_is_started_as_a_face_with_its_own_small_environment(tmp_path: Path,
                                                                      monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOME_PROVIDER_API_KEY", "sk-not-for-the-app")
    monkeypatch.setenv("JARVIS_AUDIOD_MODE", "on")

    async def go() -> None:
        h = Harness(tmp_path)
        try:
            assert (await h.sup.start()).run
            assert await _until(lambda: len(h.spawned) == 1 and h.sup.snapshot()["pid"] is not None)
            call = h.spawned[0]
            assert call["argv"] == [str(h.app / "Contents" / "MacOS" / "HUD")]      # the bundle's own executable
            env = call["env"]
            assert env[hf.BACKEND_URL_ENV] == "http://127.0.0.1:8123"                # the port the kernel bound
            assert float(env[hf.RECONNECT_CAP_ENV]) == hf.reconnect_cap_s()
            assert env.get("HOME") == os.environ.get("HOME") and "PATH" in env
            # Not the kernel's environment: no key, and nothing else of JARVIS's.
            assert "SOME_PROVIDER_API_KEY" not in env and "JARVIS_AUDIOD_MODE" not in env
            assert sorted(k for k in env if k.startswith("JARVIS_")) == sorted(
                [hf.BACKEND_URL_ENV, hf.RECONNECT_CAP_ENV])
            assert h.sup.snapshot()["backend"] == "http://127.0.0.1:8123"
        finally:
            await h.sup.stop()
            h.cleanup()

    asyncio.run(go())


def test_the_operators_backend_address_wins(monkeypatch: pytest.MonkeyPatch) -> None:
    assert hf.backend_url(0) == ""                                   # no port yet: nowhere to point it
    monkeypatch.setenv("JARVIS_HUD_BACKEND_HOST", "localhost")
    assert hf.backend_url(9001) == "http://localhost:9001"
    monkeypatch.setenv(hf.BACKEND_URL_ENV, "http://127.0.0.1:7777")
    assert hf.backend_url(9001) == "http://127.0.0.1:7777" and hf.backend_url(0) == "http://127.0.0.1:7777"


def test_nothing_is_started_until_the_backend_has_a_port(tmp_path: Path) -> None:
    async def go() -> None:
        h = Harness(tmp_path)
        h.port = 0
        try:
            await h.sup.start()
            await asyncio.sleep(0.3)
            assert not h.spawned
            h.port = 8200
            assert await _until(lambda: len(h.spawned) == 1)
            assert h.spawned[0]["env"][hf.BACKEND_URL_ENV].endswith(":8200")
        finally:
            await h.sup.stop()
            h.cleanup()

    asyncio.run(go())


def test_a_backend_that_moves_gets_its_face_restarted_against_it(tmp_path: Path) -> None:
    async def go() -> None:
        h = Harness(tmp_path)
        try:
            await h.sup.start()
            assert await _until(lambda: len(h.spawned) == 1 and h.sup.snapshot()["pid"] is not None)
            first = h.procs[0]
            h.port = 8456
            assert await _until(lambda: len(h.spawned) == 2)
            assert first.poll() is not None                                           # the old one was stopped
            assert h.spawned[1]["env"][hf.BACKEND_URL_ENV] == "http://127.0.0.1:8456"
        finally:
            await h.sup.stop()
            h.cleanup()

    asyncio.run(go())


# -- single owner ---------------------------------------------------------------

def test_a_face_already_running_is_adopted_not_duplicated_and_never_signalled(tmp_path: Path) -> None:
    async def go() -> None:
        other = subprocess.Popen(["sleep", "30"])
        h = Harness(tmp_path)
        h.others = [(other.pid, True)]
        h.alive_pids.add(other.pid)
        try:
            await h.sup.start()
            assert await _until(lambda: h.sup.snapshot()["adopted"] == other.pid)
            await asyncio.sleep(0.2)
            assert not h.spawned
            await h.sup.stop()
            assert other.poll() is None                               # not ours: left running
            # ...and when it leaves while we watch, the face is started.
            h2 = Harness(tmp_path / "again")
            h2.others = [(other.pid, True)]
            h2.alive_pids.add(other.pid)
            await h2.sup.start()
            assert await _until(lambda: h2.sup.snapshot()["adopted"] == other.pid)
            h2.others = []
            h2.alive_pids.clear()
            assert await _until(lambda: len(h2.spawned) == 1)
            await h2.sup.stop()
            h2.cleanup()
        finally:
            other.kill()
            other.wait()
            h.cleanup()

    asyncio.run(go())


def test_an_older_copy_running_is_not_adopted_the_face_is_started(tmp_path: Path) -> None:
    """An older build holds a microphone and a backend of its own: adopting it
    would keep both. The face is started (and closes it as it starts)."""
    async def go() -> None:
        h = Harness(tmp_path)
        h.others = [(424242, False)]
        try:
            await h.sup.start()
            assert await _until(lambda: len(h.spawned) == 1 and h.sup.snapshot()["pid"] is not None)
            assert h.sup.snapshot()["adopted"] is None
        finally:
            await h.sup.stop()
            h.cleanup()

    asyncio.run(go())


# -- health ---------------------------------------------------------------------

def test_a_face_that_dies_is_restarted_and_a_crash_loop_is_parked(tmp_path: Path,
                                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_HUD_CRASH_LOOP_LIMIT", "3")

    async def go() -> None:
        h = Harness(tmp_path, argv=["sh", "-c", "exit 3"])
        try:
            await h.sup.start()
            assert await _until(lambda: "crash loop" in h.sup.parked)
            n = len(h.spawned)
            assert n == 3 and h.sup.last_exit == 3
            await asyncio.sleep(0.3)
            assert len(h.spawned) == n                                 # parked: no restart storm
            # A rebuild is the cause changing: tried again.
            future = time.time() + 60
            os.utime(h.sup.bundle.executable, (future, future))
            h.sup._restarts.starts.clear()
            assert await _until(lambda: len(h.spawned) > n)
        finally:
            await h.sup.stop()
            h.cleanup()

    asyncio.run(go())


def test_a_face_quit_from_its_own_menu_is_left_closed(tmp_path: Path) -> None:
    async def go() -> None:
        h = Harness(tmp_path, argv=["sh", "-c", "sleep 0.2; exit 0"])
        try:
            await h.sup.start()
            assert await _until(lambda: "closed" in h.sup.parked)
            await asyncio.sleep(0.3)
            assert len(h.spawned) == 1 and h.sup.last_exit == 0
        finally:
            await h.sup.stop()
            h.cleanup()

    asyncio.run(go())


# -- stop -----------------------------------------------------------------------

def test_stop_terminates_the_face_it_started(tmp_path: Path) -> None:
    async def go() -> None:
        h = Harness(tmp_path)
        try:
            await h.sup.start()
            assert await _until(lambda: h.sup.snapshot()["pid"] is not None)
            await h.sup.stop()
            assert h.procs[0].poll() == -signal.SIGTERM and h.sup.decision.reason == "stopped"
        finally:
            h.cleanup()

    asyncio.run(go())


def test_a_process_that_ignores_sigterm_is_killed_after_the_grace_period() -> None:
    async def go() -> None:
        stubborn = subprocess.Popen([sys.executable, "-c",
                                     "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
                                     "print('ready', flush=True); time.sleep(30)"], stdout=subprocess.PIPE)
        try:
            assert stubborn.stdout.readline().strip() == b"ready"
            began = time.monotonic()
            code = await owned_process.stop_process(stubborn, grace_s=0.3)
            assert code == -signal.SIGKILL and 0.3 <= time.monotonic() - began < 3
        finally:
            stubborn.kill()
            stubborn.wait()
            stubborn.stdout.close()

    asyncio.run(go())


def test_a_process_asked_to_leave_gets_the_grace_period_before_any_signal() -> None:
    async def go() -> None:
        leaving = subprocess.Popen(["sh", "-c", "sleep 0.1; exit 7"])
        assert await owned_process.stop_process(leaving, grace_s=2, asked=True) == 7
        assert await owned_process.stop_process(None, grace_s=1) is None
        assert await owned_process.stop_process(leaving, grace_s=1) == 7        # already gone: nothing is signalled

    asyncio.run(go())


# -- the kernel's hooks, and what was retired --------------------------------------

def test_the_kernel_starts_and_stops_the_face_and_the_dead_launcher_is_gone() -> None:
    """Started at the head of Phase 0 (before the loading page is decided),
    stopped in shutdown."""
    root = hf.repo_root()
    kernel = (root / "unified_supervisor.py").read_text(encoding="utf-8")
    assert "from backend.ui.hud_face import supervisor_boot" in kernel
    assert "lambda: self.config.backend_port" in kernel
    phase0 = kernel[kernel.index("async def _phase_loading_experience"):]
    assert phase0.index("await self._boot_body_services()") < phase0.index("_web_face()")
    boot = kernel[kernel.index("async def _boot_body_services"):kernel.index("async def _stop_body_services")]
    assert "supervisor_boot as _hud_face_boot" in boot
    assert "from backend.ui.hud_face import supervisor_shutdown" in kernel
    assert not (root / "backend" / "ui" / "macos_launcher.py").exists()
    # Nothing that starts JARVIS reaches for it: the kernel is the one entry
    # point (the legacy start_system.py is deleted; test_no_legacy_launcher_import).
    assert "macos_launcher" not in kernel


def test_the_app_is_the_face_and_opens_none_of_the_supervisors_senses() -> None:
    """The build declares the face (what the launcher reads); the app's sources
    hold no microphone, synthesiser, speech recogniser, screen capture or child
    process, and it asks for no microphone permission. Those are the
    supervisor's (jarvis-audiod, the vision stack, the kernel)."""
    apple = hf.apple_root()
    hud = apple / "JARVISHUD"
    with open(hud / "Info.plist", "rb") as fh:
        info = plistlib.load(fh)
    assert info[hf.ROLES_PLIST_KEY] == [hf.ROLE]
    assert "NSMicrophoneUsageDescription" not in info and "NSSpeechRecognitionUsageDescription" not in info
    with open(hud / "JARVISHUD.entitlements", "rb") as fh:
        assert "com.apple.security.device.audio-input" not in plistlib.load(fh)
    # Nor do the build settings ask for them: Xcode merges generated keys
    # (INFOPLIST_KEY_*) into the built app's Info.plist even when the source
    # plist omits them -- the built HUD declared both until 2026-11-20.
    asks = ("INFOPLIST_KEY_NSMicrophoneUsageDescription", "INFOPLIST_KEY_NSSpeechRecognitionUsageDescription")
    spec = (apple / "project.yml").read_text(encoding="utf-8")
    hud_spec = spec[spec.index("\n  JARVISHUD:"):spec.index("\nschemes:")]
    assert not [k for k in asks if k in hud_spec] and "com.apple.security.device.audio-input" not in hud_spec
    project = (apple / "JARVIS-Apple.xcodeproj" / "project.pbxproj").read_text(encoding="utf-8")
    hud_configs = [c for c in project.split("isa = XCBuildConfiguration;")[1:]
                   if "INFOPLIST_FILE = JARVISHUD/Info.plist;" in c.split("name =")[0]]
    assert len(hud_configs) == 2                                  # Debug and Release
    assert not [k for c in hud_configs for k in asks if k in c.split("name =")[0]]
    tracked = subprocess.run(["git", "ls-files", "JARVISHUD"], cwd=apple, capture_output=True, text=True,
                             check=True).stdout.split()
    sources = [apple / f for f in tracked if f.endswith(".swift")]
    assert sources
    senses = ("AVAudioEngine", "AVSpeechSynthesizer", "SFSpeechRecognizer", "ScreenCaptureKit", "SCStream",
              "CGWindowListCreateImage", "Process()")
    for src in sources:
        text = src.read_text(encoding="utf-8")
        assert not [w for w in senses if w in text], src
    link = (hud / "Services" / "SupervisorLink.swift").read_text(encoding="utf-8")
    assert f'"{hf.BACKEND_URL_ENV}"' in link and f'"{hf.RECONNECT_CAP_ENV}"' in link
