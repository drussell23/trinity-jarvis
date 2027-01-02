"""The kernel builds its native parts when their sources changed (backend.core.native_build).

No compiler runs here: an artifact's "build" is a shell command that writes
its product. Nothing is written outside ``tmp_path``.
"""
from __future__ import annotations

import asyncio
import os
import shutil
import sys
import time
from pathlib import Path
from typing import Any, List, Optional

import pytest

from backend.core import native_build as nb


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("JARVIS_NATIVE_BUILD_NICE", "0")
    monkeypatch.setenv(nb.PRIORITY_ENV, "normal")
    monkeypatch.setenv("JARVIS_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.delenv(nb.MODE_ENV, raising=False)
    monkeypatch.delenv(nb.FORBID_REBUILD_ENV, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(nb, "_REFUSED", {})
    monkeypatch.setattr(nb, "_TOOL_IDS", {})
    # The test artifacts' toolchain: one that names its version on every OS
    # (a host's ``sh`` does not -- dash has no --version -- and a tool that
    # says nothing makes every key unknown, so nothing would be kept).
    tools = tmp_path / "toolchain"
    tools.mkdir()
    (tools / "nbtool").write_text('#!/bin/sh\necho "nbtool 1.0"\n')
    (tools / "nbtool").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}{os.pathsep}{os.environ.get('PATH', '')}")
    nb.reset_builder()


def make(tmp_path: Path, *, script: str = "printf built > out/product && chmod +x out/product",
         tools: tuple = ("nbtool",)) -> nb.Artifact:
    src = tmp_path / "pkg" / "Sources"
    src.mkdir(parents=True, exist_ok=True)
    (tmp_path / "pkg" / "out").mkdir(exist_ok=True)
    (src / "main.swift").write_text("print(1)\n")
    (src / ".build").mkdir(exist_ok=True)
    (src / ".build" / "generated.swift").write_text("// a product, not a source\n")
    pkg = tmp_path / "pkg"

    def product() -> Optional[Path]:
        built = pkg / "out" / "product"
        return built if built.is_file() and os.access(built, os.X_OK) else None

    return nb.Artifact(name="thing", title="the thing", product=product, sources=(src,),
                       command=("sh", "-c", f"echo ran >> runs.txt; {script}"), cwd=pkg, tools=tools)


def runs(artifact: nb.Artifact) -> int:
    log = artifact.cwd / "runs.txt"
    return len(log.read_text().splitlines()) if log.exists() else 0


def test_a_missing_product_is_built_once_and_then_is_current(tmp_path: Path) -> None:
    artifact = make(tmp_path)
    assert nb.stale_reason(artifact) == "not built"
    first = asyncio.run(nb.ensure(artifact))
    assert first.ok and first.built and first.reason == "built" and first.log == nb.log_path(artifact)
    assert nb.stale_reason(artifact) == "" and nb.stamped(artifact) == nb.fingerprint(artifact)
    again = asyncio.run(nb.ensure(artifact))
    assert again.ok and not again.built and again.reason == "current"
    assert runs(artifact) == 1


def test_changed_sources_rebuild_and_touched_ones_do_not(tmp_path: Path) -> None:
    """The comparison is of CONTENT: a checkout or a stash rewrites
    modification times without changing a byte."""
    artifact = make(tmp_path)
    asyncio.run(nb.ensure(artifact))
    source = artifact.sources[0] / "main.swift"
    future = time.time() + 3600
    os.utime(source, (future, future))                              # newer, same bytes
    assert nb.stale_reason(artifact) == ""
    (artifact.sources[0] / ".build" / "generated.swift").write_text("// rebuilt\n")   # a product directory
    assert nb.stale_reason(artifact) == ""
    source.write_text("print(2)\n")
    assert nb.stale_reason(artifact) == "its sources changed since it was built"
    assert asyncio.run(nb.ensure(artifact)).built and runs(artifact) == 2
    (artifact.sources[0] / "extra.swift").write_text("// new file\n")
    assert asyncio.run(nb.ensure(artifact)).built
    (artifact.sources[0] / "extra.swift").unlink()                   # a deleted file is a change too
    assert asyncio.run(nb.ensure(artifact)).built and runs(artifact) == 4


def test_a_product_built_by_hand_is_built_once_to_record_its_sources(tmp_path: Path) -> None:
    artifact = make(tmp_path)
    product = artifact.cwd / "out" / "product"
    product.write_text("by hand")
    product.chmod(0o755)
    assert "outside the kernel" in nb.stale_reason(artifact)
    assert asyncio.run(nb.ensure(artifact)).built and nb.stale_reason(artifact) == ""


def test_a_failed_build_is_said_and_never_replaces_what_was_there(tmp_path: Path,
                                                                 caplog: pytest.LogCaptureFixture) -> None:
    artifact = make(tmp_path)
    asyncio.run(nb.ensure(artifact))
    was = nb.stamped(artifact)
    (artifact.sources[0] / "main.swift").write_text("does not compile\n")
    broken = nb.Artifact(**{**artifact.__dict__, "command": ("sh", "-c", "echo boom >&2; exit 3")})
    with caplog.at_level("INFO"):
        result = asyncio.run(nb.ensure(broken))
    assert result.ok and not result.built and result.reason == "build failed: exit 3"   # the old product still runs
    assert nb.stamped(broken) == was and nb.stale_reason(broken)                        # and is still known stale
    assert "boom" in nb.log_path(broken).read_text()
    told = [(r.getMessage(), getattr(r, "console_tone", "")) for r in caplog.records if r.name == "jarvis.console"]
    assert ("building the thing: its sources changed since it was built", "note") in told
    assert ("Building the thing failed: exit 3", "failed") in told
    # With nothing built before, a failure leaves nothing to run.
    fresh = make(tmp_path / "fresh", script="exit 1")
    assert asyncio.run(nb.ensure(fresh)).ok is False


def test_nothing_is_written_into_the_source_tree(tmp_path: Path) -> None:
    """The fingerprint sits beside the product and the lock in the runtime
    lock directory: a build never leaves an untracked file among the sources."""
    artifact = make(tmp_path)
    assert artifact.stamp_path() is None                            # no product: nowhere to record yet
    before = sorted(p.name for p in artifact.cwd.iterdir())
    asyncio.run(nb.ensure(artifact))
    assert sorted(p.name for p in artifact.cwd.iterdir()) == sorted(before + ["runs.txt"])
    assert artifact.stamp_path().parent == artifact.product().parent
    assert list((tmp_path / "locks").glob(f"{artifact.lock_name()}*"))
    other = nb.Artifact(**{**artifact.__dict__, "cwd": tmp_path / "elsewhere"})
    assert other.lock_name() != artifact.lock_name()                # one lock per checkout


def test_a_build_that_leaves_no_product_is_a_failure(tmp_path: Path) -> None:
    result = asyncio.run(nb.ensure(make(tmp_path, script="true")))
    assert not result.ok and result.reason == "build failed: the build left no product"


def test_concurrent_callers_share_one_build(tmp_path: Path) -> None:
    artifact = make(tmp_path, script="sleep 0.3; printf built > out/product && chmod +x out/product")

    async def go() -> List[nb.BuildResult]:
        return list(await asyncio.gather(*(nb.ensure(artifact) for _ in range(4))))

    results = asyncio.run(go())
    assert all(r.ok for r in results) and runs(artifact) == 1


def test_a_build_past_its_deadline_is_ended_with_its_whole_group(tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_NATIVE_BUILD_TIMEOUT_S", "1")
    artifact = make(tmp_path, script="sleep 30 & echo $! > child.pid; wait")
    began = time.monotonic()
    result = asyncio.run(nb.ensure(artifact))
    assert not result.ok and "exceeded 1s" in result.reason and time.monotonic() - began < 15
    child = int((artifact.cwd / "child.pid").read_text())
    for _ in range(100):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        os.kill(child, 9)
        pytest.fail("the build's child outlived the build")


def test_a_cancelled_owner_ends_its_build(tmp_path: Path) -> None:
    """The kernel stopping cancels the owner's task; the compiler must not go on."""
    artifact = make(tmp_path, script="sleep 30 & echo $! > child.pid; wait")

    async def go() -> None:
        task = asyncio.ensure_future(nb.ensure(artifact))
        for _ in range(200):
            if (artifact.cwd / "child.pid").exists():
                break
            await asyncio.sleep(0.02)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await asyncio.sleep(1.5)                                   # the worker's next check

    asyncio.run(go())
    child = int((artifact.cwd / "child.pid").read_text())
    for _ in range(100):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            return
        time.sleep(0.05)
    os.kill(child, 9)
    pytest.fail("a cancelled build went on compiling")


def test_what_cannot_be_built_is_a_reason_and_nothing_runs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    artifact = make(tmp_path)
    monkeypatch.setenv(nb.MODE_ENV, "off")
    assert nb.can_build(artifact) == f"{nb.MODE_ENV}=off"
    result = asyncio.run(nb.ensure(artifact))
    assert not result.ok and "not built; not built here" in result.reason and runs(artifact) == 0
    monkeypatch.setenv(nb.MODE_ENV, "sometimes")                    # a typo is off
    assert nb.can_build(artifact).endswith("=off")
    monkeypatch.delenv(nb.MODE_ENV)
    no_tool = nb.Artifact(**{**artifact.__dict__, "tools": ("definitely-not-a-compiler",)})
    assert "definitely-not-a-compiler not found" in nb.can_build(no_tool)
    no_module = nb.Artifact(**{**artifact.__dict__, "modules": ("definitely_not_a_build_module",)})
    assert "definitely_not_a_build_module not found" in nb.can_build(no_module)
    assert nb.can_build(nb.Artifact(**{**artifact.__dict__, "modules": ("json",)})) == ""
    monkeypatch.setattr(sys, "platform", "linux")
    assert "on the Mac" in nb.can_build(artifact)


def test_one_compiler_at_a_time_across_artifacts(tmp_path: Path) -> None:
    """2026-11-14: the daemon and the HUD compiled at once during the boot --
    CPU 99.7%, memory critical, event-loop stalls up to 6.4 s."""
    overlap = tmp_path / "overlap.log"
    script = (f"echo start >> {overlap}; sleep 0.4; echo end >> {overlap}; "
              "printf built > out/product && chmod +x out/product")
    first = make(tmp_path / "a", script=script)
    second = nb.Artifact(**{**make(tmp_path / "b", script=script).__dict__, "name": "other"})

    async def go() -> None:
        results = await asyncio.gather(nb.ensure(first), nb.ensure(second))
        assert all(r.built for r in results)

    asyncio.run(go())
    assert overlap.read_text().split() == ["start", "end", "start", "end"]       # never two at once


def test_the_job_count_follows_the_machine_and_the_operator(monkeypatch: pytest.MonkeyPatch) -> None:
    import psutil
    monkeypatch.delenv("JARVIS_NATIVE_BUILD_JOBS", raising=False)
    monkeypatch.setattr(os, "cpu_count", lambda: 8)

    class Mem:
        available = 3 * 1024 ** 3

    monkeypatch.setattr(psutil, "virtual_memory", lambda: Mem())
    monkeypatch.setattr(psutil, "cpu_percent", lambda interval=None: 25.0)
    monkeypatch.setenv("JARVIS_NATIVE_BUILD_JOB_MEMORY_GB", "1")
    assert nb.build_jobs() == 3                                     # memory holds 3; 6 cores are free
    monkeypatch.setattr(psutil, "cpu_percent", lambda interval=None: 75.0)
    assert nb.build_jobs() == 2                                     # 2 cores free
    monkeypatch.setattr(psutil, "cpu_percent", lambda interval=None: 100.0)
    assert nb.build_jobs() == 1                                     # never none
    monkeypatch.setenv("JARVIS_NATIVE_BUILD_JOBS", "5")
    assert nb.build_jobs() == 5
    monkeypatch.setenv("JARVIS_NATIVE_BUILD_JOBS", "many")
    assert nb.build_jobs() == 1                                     # logged, measured instead


def test_the_job_count_reaches_each_build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_NATIVE_BUILD_JOBS", "3")
    daemon, hud = nb.audio_daemon(), nb.hud()
    argv, _ = daemon.invocation(3)
    assert argv[-2:] == ["-j", "3"]
    argv, env = hud.invocation(3)
    assert env["JARVIS_HUD_BUILD_JOBS"] == "3" and "-j" not in argv
    script = (nb.repo_root() / "scripts" / "hud" / "build_hud.sh").read_text()
    assert '-jobs "$JARVIS_HUD_BUILD_JOBS"' in script


def test_the_compiler_runs_at_background_priority(monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil as _shutil
    monkeypatch.delenv(nb.PRIORITY_ENV, raising=False)
    monkeypatch.setenv("JARVIS_NATIVE_BUILD_NICE", "10")
    real = _shutil.which
    monkeypatch.setattr(nb.shutil, "which", lambda name: "/usr/sbin/taskpolicy" if name == "taskpolicy" else real(name))
    assert nb.priority_prefix() == ["taskpolicy", "-b"]
    monkeypatch.setattr(nb.shutil, "which", lambda name: None if name == "taskpolicy" else "/usr/bin/nice")
    assert nb.priority_prefix() == ["nice", "-n", "10"]             # no taskpolicy: nice
    monkeypatch.setenv(nb.PRIORITY_ENV, "normal")
    assert nb.priority_prefix() == []
    monkeypatch.setenv(nb.PRIORITY_ENV, "turbo")
    assert nb.priority() == "background"                            # a typo: the default, logged


def test_the_kernels_artifacts_are_the_native_parts() -> None:
    daemon, hud = nb.audio_daemon(), nb.hud()
    assert daemon.command[:2] == ("swift", "build") and daemon.cwd.name == "JARVISKit"
    assert "--only-use-versions-from-resolved-file" in daemon.command      # builds what is pinned, never resolves
    resolved = daemon.cwd / "Package.resolved"
    assert resolved in nb.source_files(daemon)                           # a changed pin is a changed source
    assert resolved.is_file() and '"pins"' in resolved.read_text()        # tracked, so every machine has it
    assert any(p.name == "TurnTiming.swift" for p in nb.source_files(daemon))
    assert any(p.name == "ort_session.mm" for p in nb.source_files(daemon))       # the vendored ONNX Runtime API
    assert not any(".build" in p.parts for p in nb.source_files(daemon))
    sight = nb.sight_daemon()                           # the screen stream's owner, its engine compiled into it
    assert "--only-use-versions-from-resolved-file" in sight.command and resolved in nb.source_files(sight)
    names = {p.name for p in nb.source_files(sight)}
    assert {"fast_capture_stream.mm", "capture_filter_gate.h", "SightService.swift", "Wire.swift", "Info.plist"} <= names
    assert "TurnTiming.swift" not in names and "ort_session.mm" not in names      # an audio change never rebuilds it
    assert hud.command == ("bash", str(nb.repo_root() / "scripts" / "hud" / "build_hud.sh"))   # the one HUD build
    names = {p.name for p in nb.source_files(hud)}
    assert {"JARVISHUDApp.swift", "Info.plist", "project.pbxproj", "build_hud.sh"} <= names
    capture = nb.capture_stream()                       # the screen capture extension (Ghost Workspace part 1)
    assert capture.command[0] == "bash" and capture.cwd.name == "native_extensions"
    dsp = nb.dsp_core()                                 # the audio DSP extension (Rust, through maturin)
    assert dsp.command[0] == "bash" and dsp.cwd.name == "native_extensions" and dsp.tools == ("cargo", "maturin")
    assert set(nb.ARTIFACTS) == {daemon.name, sight.name, hud.name, capture.name, dsp.name}
    assert nb.main(["nonesuch"]) == 64


def test_no_declared_source_is_something_a_build_writes() -> None:
    """A source the build itself writes makes the record stale the moment the
    build ends (2026-11-14: Package.resolved, git-ignored and written by
    `swift build`, rebuilt the daemon on the run after its first build).
    Here a build's outputs are exactly what git ignores."""
    import subprocess
    for make_artifact in nb.ARTIFACTS.values():
        artifact = make_artifact()
        files = [str(p) for p in nb.source_files(artifact)]
        assert files
        ignored = subprocess.run(["git", "check-ignore", "--stdin"], input="\n".join(files), text=True,
                                 capture_output=True, cwd=str(nb.repo_root())).stdout.split()
        assert not ignored, f"{artifact.name} declares build outputs as sources: {ignored}"


# -- with nothing to run meanwhile, the owners build before they start --------------------------

def test_an_audio_daemon_with_no_binary_is_built_before_it_is_started(tmp_path: Path) -> None:
    from backend.audio import mac_audio_daemon as mad
    from backend.core.host_topology import AudioEvidence, EngineEvidence, HostRole, TopologyReading

    class Topology:
        async def resolve(self, **_: Any) -> TopologyReading:
            return TopologyReading(HostRole.MAC_STANDALONE, "darwin", False,
                                   AudioEvidence(True, 1, 1, source="test"), EngineEvidence(False))

    order: List[str] = []

    async def build() -> nb.BuildResult:
        order.append("build")
        await asyncio.sleep(0.05)
        (tmp_path / "jarvis-audiod").write_text("#!/bin/sh\n")
        order.append("built")
        return nb.BuildResult(True, True, "built")

    class Proc:
        pid = 4242

        def poll(self) -> Optional[int]:
            return None

    def spawn() -> Proc:
        order.append("spawn")
        return Proc()

    class Link:
        connected = False

        async def start(self) -> None: ...
        async def close(self) -> None: ...

    async def probe() -> bool:
        return "spawn" in order

    async def go() -> None:
        sup = mad.AudioDaemonSupervisor(topology=Topology(), spawn=spawn, probe=probe, link=Link(),
                                        binary=tmp_path / "jarvis-audiod", offline=True, build=build)
        decision = await sup.start()
        assert decision.run                                      # the boot is not held: start() returned
        for _ in range(300):
            if "spawn" in order:
                break
            await asyncio.sleep(0.01)
        await sup.stop()
        assert order[:3] == ["build", "built", "spawn"] and sup.build_result.built

    asyncio.run(go())


def test_a_hud_that_is_not_built_is_built_then_started_and_the_web_app_does_not_stand_in(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import plistlib
    from backend.core import ui_face
    from backend.core.host_topology import AudioEvidence, EngineEvidence, HostRole, TopologyReading
    from backend.ui import hud_face as hf

    class Topology:
        async def resolve(self, **_: Any) -> TopologyReading:
            return TopologyReading(HostRole.MAC_STANDALONE, "darwin", False,
                                   AudioEvidence(True, 1, 1, source="test"), EngineEvidence(False))

    app = tmp_path / "HUD.app"
    spawned: List[List[str]] = []

    def find() -> Optional[hf.AppBundle]:
        return hf.read_bundle(app)

    async def build() -> nb.BuildResult:
        (app / "Contents" / "MacOS").mkdir(parents=True)
        with open(app / "Contents" / "Info.plist", "wb") as fh:
            plistlib.dump({"CFBundleExecutable": "HUD", "CFBundleIdentifier": "t.hud",
                           hf.ROLES_PLIST_KEY: [hf.ROLE]}, fh)
        exe = app / "Contents" / "MacOS" / "HUD"
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o755)
        return nb.BuildResult(True, True, "built")

    import subprocess

    def spawn(argv: List[str], env: dict) -> Any:
        spawned.append(argv)
        return subprocess.Popen(["sleep", "30"])

    for name, value in {"JARVIS_HUD_HEALTH_INTERVAL_S": "0.05", "JARVIS_HUD_SUPERVISE_BACKOFF_BASE_S": "0.01",
                        "JARVIS_HUD_SUPERVISE_BACKOFF_CAP_S": "0.02", "JARVIS_HUD_START_BUDGET_S": "0.3",
                        "JARVIS_HUD_STOP_GRACE_S": "0.5"}.items():
        monkeypatch.setenv(name, value)

    async def go() -> None:
        procs: List[Any] = []
        sup = hf.HUDFaceSupervisor(port=lambda: 8123, topology=Topology(), find=find, build=build,
                                   spawn=lambda argv, env: procs.append(spawn(argv, env)) or procs[-1],
                                   running=lambda bundle_id: [(p.pid, app) for p in procs if p.poll() is None],
                                   native_face=lambda: True, face_check=lambda copy: True)
        decision = await sup.start()
        assert decision.run and "building it first" in decision.reason       # not built is no longer "no face"
        try:
            for _ in range(300):
                if spawned:
                    break
                await asyncio.sleep(0.01)
            assert spawned == [[str(app / "Contents" / "MacOS" / "HUD")]] and sup.build_result.built
        finally:
            await sup.stop()
            for p in procs:
                p.kill()
                p.wait()

    asyncio.run(go())

    # ...and the face decision: an unbuilt HUD the kernel can build is not "unavailable".
    monkeypatch.setenv("JARVIS_HUD_APP", str(tmp_path / "missing.app"))
    monkeypatch.setattr(nb, "can_build", lambda artifact: "")
    assert ui_face.native_unavailable() == ""
    monkeypatch.setattr(nb, "can_build", lambda artifact: "xcodebuild not found")
    assert "not built here: xcodebuild not found" in ui_face.native_unavailable()


# -- a signed bundle is sealed: the record of its sources is kept beside it --------------------------

def _bundled(tmp_path: Path, script: str) -> nb.Artifact:
    """An artifact whose product is the executable INSIDE an app bundle."""
    plain = make(tmp_path, script=script)
    macos = plain.cwd / "out" / "Thing.app" / "Contents" / "MacOS"

    def product() -> Optional[Path]:
        built = macos / "thing"
        return built if built.is_file() and os.access(built, os.X_OK) else None

    import dataclasses
    return dataclasses.replace(plain, product=product)


_BUILD_BUNDLE = ("mkdir -p out/Thing.app/Contents/MacOS && "
                 # what codesign does: an unsigned file inside the bundle fails the signing
                 "test -z \"$(find out/Thing.app -name '.*.sha256')\" && "
                 "printf built > out/Thing.app/Contents/MacOS/thing && chmod +x out/Thing.app/Contents/MacOS/thing")


def test_the_record_of_a_bundles_sources_is_kept_beside_the_bundle_never_inside(tmp_path: Path) -> None:
    """2026-11-16: the HUD's first rebuild failed at CodeSign ("code object is
    not signed at all ... In subcomponent: Contents/MacOS/.jarvis-hud.sources.sha256")
    and left an unsigned app that macOS killed at every launch."""
    artifact = _bundled(tmp_path, _BUILD_BUNDLE)
    assert asyncio.run(nb.ensure(artifact)).built
    bundle = artifact.cwd / "out" / "Thing.app"
    assert artifact.stamp_path() == bundle.parent / ".thing.sources.sha256" and artifact.stamp_path().is_file()
    assert [p for p in bundle.rglob("*") if p.is_file()] == [bundle / "Contents" / "MacOS" / "thing"]
    # ...so a REbuild (its sources changed) signs: nothing of the kernel's is inside.
    (artifact.sources[0] / "main.swift").write_text("print(2)\n")
    again = asyncio.run(nb.ensure(artifact))
    assert again.built and nb.stale_reason(artifact) == ""


def test_a_record_an_earlier_kernel_left_inside_the_bundle_is_removed_before_the_build(tmp_path: Path) -> None:
    artifact = _bundled(tmp_path, _BUILD_BUNDLE)
    assert asyncio.run(nb.ensure(artifact)).built
    inside = artifact.cwd / "out" / "Thing.app" / "Contents" / "MacOS" / ".thing.sources.sha256"
    inside.write_text("left by the kernel that kept it beside the executable\n")
    artifact.stamp_path().unlink()                        # that kernel never wrote the one beside the bundle
    assert artifact.stray_stamps() == [inside]
    assert nb.stale_reason(artifact) == "built outside the kernel, sources not recorded"
    rebuilt = asyncio.run(nb.ensure(artifact))
    assert rebuilt.built and not inside.exists() and nb.stale_reason(artifact) == ""


def test_a_product_in_no_bundle_keeps_its_record_beside_it(tmp_path: Path) -> None:
    artifact = make(tmp_path)
    assert asyncio.run(nb.ensure(artifact)).built
    assert artifact.stamp_path() == artifact.cwd / "out" / ".thing.sources.sha256" and artifact.stray_stamps() == []
    assert nb.sealed_root(Path("/a/B.framework/Versions/A/C.app/Contents/MacOS/c")) == Path("/a/B.framework")


# -- the product cache ------------------------------------------------------------------
#    2026-11-19: every fresh worktree compiled, for ~10 minutes, a daemon this
#    machine had already built from byte-identical sources.

def cached(tmp_path: Path, tree: str = "a", *, monkeypatch: pytest.MonkeyPatch) -> nb.Artifact:
    """A tree whose build leaves a product, a resource bundle the product names,
    and link-time leftovers it also names but never loads."""
    monkeypatch.setenv("JARVIS_NATIVE_CACHE_DIR", str(tmp_path / "cache"))
    root = tmp_path / tree
    script = ("mkdir -p out/Res.bundle && printf res > out/Res.bundle/data && printf obj > out/Res.o && "
              "printf arc > out/Res.a && printf 'Res.bundle Res.o Res.a' > out/product && chmod +x out/product")
    base = make(root, script=script)
    return nb.Artifact(**{**base.__dict__, "expected": lambda: base.cwd / "out" / "product"})


def test_a_tree_with_the_same_sources_restores_instead_of_building(tmp_path: Path, monkeypatch) -> None:
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    assert asyncio.run(nb.ensure(first)).built and runs(first) == 1
    second = cached(tmp_path, "b", monkeypatch=monkeypatch)            # another worktree, same sources
    result = asyncio.run(nb.ensure(second))
    assert result.ok and not result.built and result.reason.startswith("restored from the build cache")
    assert runs(second) == 0 and nb.stale_reason(second) == ""
    out = second.cwd / "out"
    assert (out / "product").read_bytes() == (first.cwd / "out" / "product").read_bytes()
    assert (out / "Res.bundle" / "data").read_text() == "res"               # what it loads by name came with it
    assert not (out / "Res.o").exists() and not (out / "Res.a").exists()   # link-time inputs did not
    assert os.access(out / "product", os.X_OK)


def test_a_cache_that_lost_its_modes_in_transit_restores_them(tmp_path: Path, monkeypatch) -> None:
    """A GitHub artifact keeps bytes, not modes: the kept files arrive 0644.
    The manifest's recorded modes make the restored product executable again
    (the shards' jarvis-audiod "was placed, but its product is not found")."""
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    asyncio.run(nb.ensure(first))
    entry = next(d for d in (tmp_path / "cache" / "thing").iterdir() if not d.name.startswith("."))
    modes = _manifest(tmp_path)["modes"]
    assert modes["product"] & 0o111 and not modes["Res.bundle/data"] & 0o111
    for f in entry.rglob("*"):
        if f.is_file() and f.name != "manifest.json":
            f.chmod(0o644)
    second = cached(tmp_path, "b", monkeypatch=monkeypatch)
    result = asyncio.run(nb.ensure(second))
    assert result.ok and not result.built and runs(second) == 0
    out = second.cwd / "out"
    assert os.access(out / "product", os.X_OK)
    assert {rel: (out / rel).stat().st_mode & 0o7777 for rel in modes} == modes


def test_an_entry_kept_before_modes_were_recorded_keeps_the_modes_it_has(tmp_path: Path, monkeypatch) -> None:
    import json
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    asyncio.run(nb.ensure(first))
    entry = next(d for d in (tmp_path / "cache" / "thing").iterdir() if not d.name.startswith("."))
    manifest = json.loads((entry / "manifest.json").read_text())
    manifest.pop("modes")
    (entry / "manifest.json").write_text(json.dumps(manifest))
    second = cached(tmp_path, "b", monkeypatch=monkeypatch)
    assert asyncio.run(nb.ensure(second)).reason.startswith("restored from the build cache")
    assert os.access(second.cwd / "out" / "product", os.X_OK)


def test_changed_sources_or_another_toolchain_are_built_not_restored(tmp_path: Path, monkeypatch) -> None:
    asyncio.run(nb.ensure(cached(tmp_path, "a", monkeypatch=monkeypatch)))
    edited = cached(tmp_path, "b", monkeypatch=monkeypatch)
    (edited.cwd / "Sources" / "main.swift").write_text("print(2)\n")
    assert asyncio.run(nb.ensure(edited)).built
    other = cached(tmp_path, "c", monkeypatch=monkeypatch)
    monkeypatch.setattr(nb, "tool_identity", lambda tool: f"{tool} 99.0")
    assert asyncio.run(nb.ensure(other)).built


def test_the_key_is_the_same_in_another_tree_and_names_the_toolchain(tmp_path: Path, monkeypatch) -> None:
    a, b = cached(tmp_path, "a", monkeypatch=monkeypatch), cached(tmp_path, "b", monkeypatch=monkeypatch)
    ka, kb = nb.cache_key(a, nb.fingerprint(a)), nb.cache_key(b, nb.fingerprint(b))
    assert ka and ka == kb
    monkeypatch.setattr(nb, "tool_identity", lambda tool: "")
    assert nb.cache_key(a, nb.fingerprint(a)) == ""                     # an unknown toolchain is never cached


def test_a_cached_product_that_does_not_match_its_digests_is_built_instead(tmp_path: Path, monkeypatch) -> None:
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    asyncio.run(nb.ensure(first))
    entry = next((tmp_path / "cache" / first.name).iterdir())
    (entry / "product").write_bytes(b"tampered")
    second = cached(tmp_path, "b", monkeypatch=monkeypatch)
    assert asyncio.run(nb.ensure(second)).built                          # never restored from a bad entry
    assert (entry / "product").read_bytes() != b"tampered"               # ...which the good build replaced


def test_a_tree_already_current_offers_its_product(tmp_path: Path, monkeypatch) -> None:
    """A product built before the cache existed (a checkout's) seeds it, so the
    next worktree restores it."""
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    monkeypatch.setenv("JARVIS_NATIVE_CACHE_KEEP", "0")
    asyncio.run(nb.ensure(first))                                       # built; the cache is off
    assert not (tmp_path / "cache").exists()
    monkeypatch.setenv("JARVIS_NATIVE_CACHE_KEEP", "3")
    assert asyncio.run(nb.ensure(first)).reason == "current"            # ...offered now
    assert asyncio.run(nb.ensure(cached(tmp_path, "b", monkeypatch=monkeypatch))).reason.startswith("restored")


def test_a_product_the_cache_already_holds_never_asks_the_toolchain(tmp_path: Path, monkeypatch) -> None:
    """2026-12-06 11:02:51: a daemon already current and signed still ran
    ``swift --version`` at every boot, only to name a key for a product the
    cache already held. The same bytes are the same product."""
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    asyncio.run(nb.ensure(first))                                       # built and kept
    restored = cached(tmp_path, "b", monkeypatch=monkeypatch)
    asyncio.run(nb.ensure(restored))                                    # restored from it

    def asked(tool):
        raise AssertionError(f"asked {tool} for its version")
    monkeypatch.setattr(nb, "tool_identity", asked)
    for tree in (first, restored):
        assert nb.offer_to_cache(tree, nb.fingerprint(tree)) is True
        assert asyncio.run(nb.ensure(tree)).reason == "current"
    assert len([d for d in (tmp_path / "cache" / "thing").iterdir() if not d.name.startswith(".")]) == 1


def _entries(tmp_path: Path) -> list:
    return sorted(d.name for d in (tmp_path / "cache" / "thing").iterdir() if not d.name.startswith("."))


def test_the_same_sources_with_other_bytes_are_kept_under_their_toolchain(tmp_path: Path, monkeypatch) -> None:
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    asyncio.run(nb.ensure(first))
    (first.cwd / "out" / "product").write_bytes(b"Res.bundle Res.o Res.a -- another compiler's bytes")
    monkeypatch.setattr(nb, "tool_identity", lambda tool: f"{tool} 99.0")
    assert nb.offer_to_cache(first, nb.fingerprint(first)) is True
    assert len(_entries(tmp_path)) == 2                                  # not taken for the entry it is not


def test_an_unknown_toolchain_keeps_nothing(tmp_path: Path, monkeypatch) -> None:
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    asyncio.run(nb.ensure(first))
    before = _entries(tmp_path)
    (first.cwd / "out" / "product").write_bytes(b"Res.bundle Res.o Res.a -- unnamed toolchain")
    monkeypatch.setattr(nb, "tool_identity", lambda tool: "")
    assert nb.offer_to_cache(first, nb.fingerprint(first)) is False
    assert _entries(tmp_path) == before


def test_an_entry_under_the_same_key_is_left_as_it_is(tmp_path: Path, monkeypatch, caplog) -> None:
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    asyncio.run(nb.ensure(first))
    (first.cwd / "out" / "product").write_bytes(b"Res.bundle Res.o Res.a -- rebuilt, not reproducible")
    caplog.set_level("INFO", logger=nb.logger.name)
    caplog.clear()                                                       # the first build's own "kept"
    assert nb.offer_to_cache(first, nb.fingerprint(first)) is True
    assert "kept in the build cache" not in caplog.text and len(_entries(tmp_path)) == 1


def test_a_product_older_than_its_sources_is_never_kept_for_them(tmp_path: Path, monkeypatch) -> None:
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    asyncio.run(nb.ensure(first))
    (first.cwd / "Sources" / "main.swift").write_text("print(2)\n")       # the product no longer matches them
    assert nb.offer_to_cache(first, nb.fingerprint(first)) is False
    assert len(_entries(tmp_path)) == 1                                  # nothing filed under the new sources


def test_an_entry_being_written_or_unreadable_is_not_the_product(tmp_path: Path, monkeypatch) -> None:
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    asyncio.run(nb.ensure(first))
    home = tmp_path / "cache" / "thing"
    (home / ".incoming-x").mkdir()
    (home / "junk").mkdir()
    (home / "junk" / "manifest.json").write_text("[1, 2]")             # not a manifest
    (home / "half").mkdir()
    (home / "half" / "manifest.json").write_text("{half")
    entries, current = nb.closure(first.product()), nb.fingerprint(first)
    assert nb._held(home, entries, current) is True                       # the real entry still counts
    assert nb._held(home, entries, "other sources") is False              # same bytes, other sources: its own entry
    assert nb._held(tmp_path / "nowhere", entries, current) is False
    for d in list(home.iterdir()):
        if d.name not in (".incoming-x", "junk", "half"):
            shutil.rmtree(d)
    assert nb._held(home, entries, current) is False


def test_the_cache_keeps_the_newest_per_artifact(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_NATIVE_CACHE_KEEP", "2")
    for i in range(4):
        tree = cached(tmp_path, f"t{i}", monkeypatch=monkeypatch)
        (tree.cwd / "Sources" / "main.swift").write_text(f"print({i})\n")
        asyncio.run(nb.ensure(tree))
    assert len([d for d in (tmp_path / "cache" / "thing").iterdir() if not d.name.startswith(".")]) == 2


def test_an_artifact_with_no_expected_place_is_never_cached(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("JARVIS_NATIVE_CACHE_DIR", str(tmp_path / "cache"))
    plain = make(tmp_path / "a")
    asyncio.run(nb.ensure(plain))
    assert not (tmp_path / "cache").exists()
    assert nb.hud().expected is None and nb.audio_daemon().expected is not None


def test_a_product_in_a_signed_bundle_is_cached_whole(tmp_path: Path) -> None:
    exe = tmp_path / "Thing.app" / "Contents" / "MacOS" / "Thing"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"x")
    assert nb.closure(exe) == [tmp_path / "Thing.app"]


def test_the_test_session_uses_the_machines_cache_found_without_writing(tmp_path: Path) -> None:
    from backend.core import state_dirs as sd
    env = {"HOME": str(tmp_path), "JARVIS_LAYOUT_FILE": str(tmp_path / "layout.json")}
    assert sd.peek(env, home=tmp_path) is None                          # undecided: nothing is pinned to answer
    assert not (tmp_path / "layout.json").exists()
    decided = sd.resolve(env, home=tmp_path)
    assert sd.peek(env, home=tmp_path).cache_dir == decided.cache_dir
    explicit = sd.peek({"JARVIS_HOME": str(tmp_path / "j")}, home=tmp_path)
    assert explicit is not None and str(explicit.cache_dir).startswith(str(tmp_path / "j"))



def _owner_authority(monkeypatch: pytest.MonkeyPatch, section: dict) -> None:
    from backend.core import policy_file
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: dict(section) if name == "owner_authority" else real(name))


def test_an_artifact_only_the_operator_builds_is_never_built_restored_or_cached(tmp_path: Path,
                                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    artifact = make(tmp_path)
    _owner_authority(monkeypatch, {"operator_built_artifacts": ["thing"]})
    assert nb.can_build(artifact) == "the operator builds and signs it (owner_authority.operator_built_artifacts)"
    monkeypatch.setattr(nb, "cache_root", lambda: pytest.fail("the cache was read"))
    monkeypatch.setattr(nb, "cache_keep", lambda: 4)                           # a cache that would otherwise be read
    placed = nb.Artifact(**{**artifact.__dict__, "expected": lambda: tmp_path / "pkg" / "out" / "product"})
    assert nb.restore_from_cache(placed, "any") == ""
    result = asyncio.run(nb.ensure(artifact))
    assert not result.ok and "the operator builds and signs it" in result.reason and runs(artifact) == 0


def test_the_operator_built_list_comes_from_the_policy(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert "jarvis-owner-authority" in nb.operator_built()                     # the shipped policy
    assert "jarvis-owner-authority" not in nb.ARTIFACTS                        # nothing here builds it
    for broken in ({}, {"operator_built_artifacts": "thing"}, {"operator_built_artifacts": None}):
        _owner_authority(monkeypatch, broken)
        assert nb.operator_built() == ()
        assert nb.can_build(make(tmp_path)) == ""                              # a mistyped list refuses nothing else
    _owner_authority(monkeypatch, {"operator_built_artifacts": ["other"]})
    assert nb.can_build(make(tmp_path)) == ""


# -- prebuilt only ----------------------------------------------------------------------
#    2026-12-12: the first file of every macOS CI shard spent its whole 900 s
#    compiling a daemon the run's native job had already built, and said
#    nothing of why the shard's key missed it.

def _forbid(monkeypatch: pytest.MonkeyPatch, names: str = "thing") -> None:
    monkeypatch.setenv(nb.FORBID_REBUILD_ENV, names)


def _manifest(tmp_path: Path) -> dict:
    import json
    entry = next(d for d in (tmp_path / "cache" / "thing").iterdir() if not d.name.startswith("."))
    return json.loads((entry / "manifest.json").read_text())


def test_each_kept_product_records_the_parts_of_its_key(tmp_path: Path, monkeypatch) -> None:
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    asyncio.run(nb.ensure(first))
    manifest = _manifest(tmp_path)
    assert manifest["parts"] == nb.key_parts(first, nb.fingerprint(first))
    assert manifest["key"] == nb.key_of(manifest["parts"]) == nb.cache_key(first, nb.fingerprint(first))


def test_a_forbidden_rebuild_names_the_part_that_differs_at_once(tmp_path: Path, monkeypatch) -> None:
    asyncio.run(nb.ensure(cached(tmp_path, "a", monkeypatch=monkeypatch)))
    other = cached(tmp_path, "b", monkeypatch=monkeypatch)
    monkeypatch.setattr(nb, "tool_identity", lambda tool: f"{tool} 99.0")        # another toolchain here
    _forbid(monkeypatch)
    began = time.monotonic()
    result = asyncio.run(nb.ensure(other))
    assert time.monotonic() - began < 1.0
    assert not result.ok and not result.built and runs(other) == 0
    assert result.reason.startswith("MissingPrebuiltArtifactError: ")
    assert "differs in: tools.nbtool (here " in result.reason and "99.0" not in result.reason


def test_a_part_this_machine_cannot_name_is_said(tmp_path: Path, monkeypatch) -> None:
    asyncio.run(nb.ensure(cached(tmp_path, "a", monkeypatch=monkeypatch)))
    other = cached(tmp_path, "b", monkeypatch=monkeypatch)
    monkeypatch.setattr(nb, "tool_identity", lambda tool: "")                   # the tool said nothing
    _forbid(monkeypatch, "1")
    result = asyncio.run(nb.ensure(other))
    assert "cannot name its key part(s): tools.nbtool" in result.reason and runs(other) == 0


def test_an_entry_kept_before_parts_were_recorded_is_said(tmp_path: Path, monkeypatch) -> None:
    import json
    asyncio.run(nb.ensure(cached(tmp_path, "a", monkeypatch=monkeypatch)))
    entry = next(d for d in (tmp_path / "cache" / "thing").iterdir() if not d.name.startswith("."))
    manifest = _manifest(tmp_path)
    del manifest["parts"]
    (entry / "manifest.json").write_text(json.dumps(manifest))
    other = cached(tmp_path, "b", monkeypatch=monkeypatch)
    (other.cwd / "Sources" / "main.swift").write_text("print(2)\n")                # other sources: no entry
    _forbid(monkeypatch)
    assert "1 kept before key parts were recorded" in asyncio.run(nb.ensure(other)).reason


def test_an_entry_kept_without_parts_gets_them_from_the_machine_it_restores_on(tmp_path: Path, monkeypatch) -> None:
    """A restore under the same key proves the parts that made it: the entry
    records them, so the next machine that misses it can say what differs."""
    import json
    first = cached(tmp_path, "a", monkeypatch=monkeypatch)
    asyncio.run(nb.ensure(first))
    entry = next(d for d in (tmp_path / "cache" / "thing").iterdir() if not d.name.startswith("."))
    manifest = _manifest(tmp_path)
    del manifest["parts"]
    (entry / "manifest.json").write_text(json.dumps(manifest))
    second = cached(tmp_path, "b", monkeypatch=monkeypatch)
    assert asyncio.run(nb.ensure(second)).reason.startswith("restored from the build cache")
    assert _manifest(tmp_path)["parts"] == nb.key_parts(second, nb.fingerprint(second))
    assert [p.name for p in entry.iterdir() if p.name.startswith(".")] == []        # written whole, nothing left


def _refused(tmp_path: Path, monkeypatch, spoil) -> str:
    """Keep a product, *spoil* the second tree's restore, forbid its rebuild:
    the reason the forbidden rebuild gives."""
    asyncio.run(nb.ensure(cached(tmp_path, "a", monkeypatch=monkeypatch)))
    other = cached(tmp_path, "b", monkeypatch=monkeypatch)
    spoil(other)
    _forbid(monkeypatch)
    result = asyncio.run(nb.ensure(other))
    assert not result.built and runs(other) == 0 and result.reason.startswith("MissingPrebuiltArtifactError")
    assert "; the last restore here: " in result.reason
    return result.reason


def test_a_kept_file_that_changed_is_named(tmp_path: Path, monkeypatch) -> None:
    def spoil(_):
        entry = next(d for d in (tmp_path / "cache" / "thing").iterdir() if not d.name.startswith("."))
        name = sorted(_manifest(tmp_path)["files"])[0]
        (entry / name).write_bytes(b"other bytes")
        spoil.name = name
    reason = _refused(tmp_path, monkeypatch, spoil)
    assert f"its files do not match their digests: {spoil.name} is changed" in reason
    assert reason.count("holds no product") == 1                 # the refused entry was removed, and that is said


def _kept_entry(tmp_path: Path) -> Path:
    return next(d for d in (tmp_path / "cache" / "thing").iterdir() if not d.name.startswith("."))


def _rewrite_manifest(tmp_path: Path, **changes) -> None:
    import json
    path = _kept_entry(tmp_path) / "manifest.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))


def test_a_kept_file_that_is_gone_is_named_missing(tmp_path: Path, monkeypatch) -> None:
    def gone(_):
        (_kept_entry(tmp_path) / sorted(_manifest(tmp_path)["files"])[0]).unlink()
    reason = _refused(tmp_path, monkeypatch, gone)
    assert "its files do not match their digests: " in reason and reason.endswith(" is missing")


def test_a_kept_file_the_manifest_does_not_list_is_named(tmp_path: Path, monkeypatch) -> None:
    def added(_):
        listed = _kept_entry(tmp_path) / sorted(_manifest(tmp_path)["files"])[0]
        (listed.parent / "planted").write_bytes(b"x")
    reason = _refused(tmp_path, monkeypatch, added)
    assert "its files do not match their digests: " in reason and reason.endswith("/planted is not listed")


@pytest.mark.parametrize("field", ["schema", "key", "sources"])
def test_a_manifest_that_records_another_schema_key_or_sources_is_refused(tmp_path: Path, monkeypatch, field) -> None:
    def spoil(_):
        _rewrite_manifest(tmp_path, **{field: "something else"})
    assert f"its manifest records another {field}" in _refused(tmp_path, monkeypatch, spoil)


def test_a_manifest_that_lists_no_entries_is_refused(tmp_path: Path, monkeypatch) -> None:
    def spoil(_):
        _rewrite_manifest(tmp_path, entries=[])
    assert "its files do not match their digests: it lists no entries" in _refused(tmp_path, monkeypatch, spoil)


def test_a_product_not_found_where_it_was_placed_is_refused(tmp_path: Path, monkeypatch) -> None:
    """2026-12-12: GitHub's artifacts dropped file modes; the restored daemon was placed but was not a product."""
    def spoil(artifact):
        object.__setattr__(artifact, "product", lambda: None)            # placed, yet not where it was placed
    assert "it was placed, but its product is not found where it was placed" in \
        _refused(tmp_path, monkeypatch, spoil)


def test_a_product_with_no_place_here_is_refused(tmp_path: Path, monkeypatch) -> None:
    def spoil(artifact):
        object.__setattr__(artifact, "expected", lambda: None)
    assert "its product has no expected place here" in _refused(tmp_path, monkeypatch, spoil)


def test_a_restore_that_places_a_product_still_not_current_says_why(tmp_path: Path, monkeypatch) -> None:
    def spoil(_):
        monkeypatch.setattr(nb, "stale_reason", lambda artifact, current=None: "its sources changed since it was built")
    reason = _refused(tmp_path, monkeypatch, spoil)
    assert "has this key but did not restore; the last restore here: it was placed, but is still not current: " \
           "its sources changed" in reason


def test_a_restore_that_fails_names_its_error(tmp_path: Path, monkeypatch) -> None:
    def spoil(_):
        def refused(*args):
            raise PermissionError("read-only folder")
        monkeypatch.setattr(nb, "_place", refused)
    assert "restoring failed: PermissionError: read-only folder" in _refused(tmp_path, monkeypatch, spoil)


def test_a_forbidden_product_still_restores(tmp_path: Path, monkeypatch) -> None:
    asyncio.run(nb.ensure(cached(tmp_path, "a", monkeypatch=monkeypatch)))
    _forbid(monkeypatch)
    result = asyncio.run(nb.ensure(cached(tmp_path, "b", monkeypatch=monkeypatch)))
    assert result.ok and result.reason.startswith("restored from the build cache")


@pytest.mark.parametrize("value, forbidden", [("", False), ("0", False), ("off", False), ("1", True),
                                              ("other,thing", True), ("other", False)])
def test_only_the_products_named_are_forbidden(monkeypatch, value: str, forbidden: bool) -> None:
    monkeypatch.setenv(nb.FORBID_REBUILD_ENV, value)
    assert nb.rebuild_forbidden("thing") is forbidden


def test_a_build_under_way_is_known_by_its_artifact_until_it_ends(tmp_path, monkeypatch):
    artifact, other = make(tmp_path), nb.hud()
    seen = []

    async def go():
        async def building(_artifact):
            seen.append((nb.building(artifact), nb.building(other)))
            return nb.BuildResult(True, True, "built")
        monkeypatch.setattr(nb.get_builder(), "_ensure", building)
        seen.append(nb.building(artifact))
        await nb.ensure(artifact)
        seen.append(nb.building(artifact))
    asyncio.run(go())
    assert seen == [False, (True, False), False]
