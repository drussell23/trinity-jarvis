"""Which face a boot shows (backend.core.ui_face), and the supervisor's
readiness as that face's colours (backend.api.readiness_face).

No app is started and no stream is opened: the readiness authority is a fresh
instance per test, the event stream a stand-in.
"""
from __future__ import annotations

import asyncio
import json
import plistlib
import sys
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.api import readiness_face as rf
from backend.api.progressive_hydration import SYSTEM_DEGRADED, SYSTEM_HYDRATING, SYSTEM_READY, lifecycle_event
from backend.core import env_bootstrap, ui_face
from backend.core.progressive_readiness import ProgressiveReadiness, ReadinessTier
from backend.ui import hud_face as hf


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (ui_face.FACE_ENV, "JARVIS_SERVICE_MODE", "JARVIS_FRONTEND_AUTOLAUNCH", rf.READY_TIER_ENV,
                 "JARVIS_HUD_APP", "JARVIS_HUD_DERIVED_DATA"):
        monkeypatch.delenv(name, raising=False)
    ui_face._warned.clear()
    rf.reset_readiness_face()


def _face_build(tmp_path: Path, roles: List[str]) -> Path:
    app = tmp_path / "HUD.app"
    (app / "Contents" / "MacOS").mkdir(parents=True)
    with open(app / "Contents" / "Info.plist", "wb") as fh:
        plistlib.dump({"CFBundleExecutable": "HUD", "CFBundleIdentifier": "t.hud", hf.ROLES_PLIST_KEY: roles}, fh)
    exe = app / "Contents" / "MacOS" / "HUD"
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    return app


# -- which face ---------------------------------------------------------------

def test_unset_the_mac_shows_the_native_hud_and_elsewhere_the_web_app(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert ui_face.faces(["unified_supervisor.py"]) == {ui_face.NATIVE}
    monkeypatch.setattr(sys, "platform", "linux")
    assert ui_face.faces(["unified_supervisor.py"]) == {ui_face.WEB}


def test_a_service_or_headless_boot_shows_no_face_unless_the_operator_says(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    assert ui_face.faces(["unified_supervisor.py", "--headless"]) == frozenset()
    monkeypatch.setenv("JARVIS_SERVICE_MODE", "true")
    assert ui_face.faces([]) == frozenset()
    monkeypatch.setenv(ui_face.FACE_ENV, "native")                     # the operator's word, either way
    assert ui_face.faces([]) == {ui_face.NATIVE}


@pytest.mark.parametrize("word,faces", [("native", {"native"}), ("WEB", {"web"}), ("both", {"native", "web"}),
                                        ("none", set())])
def test_the_operator_chooses(monkeypatch: pytest.MonkeyPatch, word: str, faces: set) -> None:
    monkeypatch.setenv(ui_face.FACE_ENV, word)
    assert ui_face.faces(["x"]) == frozenset(faces)


def test_a_typo_is_the_platforms_face_said_once(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv(ui_face.FACE_ENV, "hudd")
    with caplog.at_level("WARNING", logger="JARVIS.UIFace"):
        assert ui_face.faces(["x"]) == {ui_face.NATIVE}
        assert ui_face.faces(["x"]) == {ui_face.NATIVE}
    assert sum("is not a face" in r.message for r in caplog.records) == 1


def test_the_web_app_stands_in_for_a_hud_that_cannot_be_shown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A HUD that is not built (or is an older build) is the kernel's to
    build (backend.core.native_build): only one it CANNOT build here is
    unavailable, and then the web app stands in."""
    from backend.core import native_build
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("JARVIS_HUD_APP", str(tmp_path / "missing.app"))
    monkeypatch.setattr(native_build, "can_build", lambda artifact: "xcodebuild not found")
    assert "not built" in ui_face.native_unavailable() and "xcodebuild not found" in ui_face.native_unavailable()
    assert ui_face.native_face(["x"]) and ui_face.web_face(["x"])      # never faceless by accident
    monkeypatch.setenv("JARVIS_HUD_APP", str(_face_build(tmp_path / "old", ["standalone"])))
    assert "older build" in ui_face.native_unavailable() and ui_face.web_face(["x"])
    monkeypatch.setattr(native_build, "can_build", lambda artifact: "")
    assert ui_face.native_unavailable() == "" and not ui_face.web_face(["x"])   # it will be built: no stand-in
    monkeypatch.setenv("JARVIS_HUD_APP", str(_face_build(tmp_path / "face", ["face"])))
    assert ui_face.native_unavailable() == "" and not ui_face.web_face(["x"])
    monkeypatch.setattr(sys, "platform", "linux")
    assert "only on a Mac" in ui_face.native_unavailable()


def test_the_web_apps_launch_follows_the_face_and_the_operator_still_wins(monkeypatch: pytest.MonkeyPatch,
                                                                          tmp_path: Path) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sys, "argv", ["unified_supervisor.py"])
    monkeypatch.setenv("JARVIS_HUD_APP", str(_face_build(tmp_path, ["face"])))
    assert env_bootstrap.frontend_autolaunch_enabled() is False          # the HUD is the face
    assert env_bootstrap.frontend_optional() is True
    monkeypatch.setenv(ui_face.FACE_ENV, "both")
    assert env_bootstrap.frontend_autolaunch_enabled() is True
    monkeypatch.setenv("JARVIS_FRONTEND_AUTOLAUNCH", "false")
    assert env_bootstrap.frontend_autolaunch_enabled() is False


def test_the_kernel_opens_the_loading_page_only_for_the_web_face() -> None:
    kernel = (hf.repo_root() / "unified_supervisor.py").read_text(encoding="utf-8")
    phase0 = kernel[kernel.index("async def _phase_loading_experience"):]
    phase0 = phase0[:phase0.index("loading_port = self.config.loading_server_port")]
    assert "_service_boot = not _web_face()" in phase0 and "presents_ui" not in phase0


def test_a_boot_without_a_loading_page_is_not_a_dead_loading_server() -> None:
    """The native face's boot has no loading page on purpose; the broadcast
    gate is told so, instead of warning "loading server not alive"."""
    kernel = (hf.repo_root() / "unified_supervisor.py").read_text(encoding="utf-8")
    phase0 = kernel[kernel.index("async def _phase_loading_experience"):]
    service_branch = phase0[phase0.index("if _service_boot:"):phase0.index("loading_port = self.config.loading_server_port")]
    assert "self._loading_server_retired = True" in service_branch
    gate = kernel[kernel.index("No loading page on purpose"):]
    assert gate.index('getattr(self, "_loading_server_retired", False)') < gate.index("_is_loading_server_alive()")


# -- readiness as the face's colours ----------------------------------------------

async def _boot(pr: ProgressiveReadiness, *resolved: str, failed: tuple = ()) -> None:
    for n in resolved:
        await pr.mark_resolved(n)
    for n in failed:
        await pr.mark_failed(n, "boom")


def test_an_empty_dag_says_nothing() -> None:
    """A process whose boot the supervisor does not drive keeps its own source."""
    pr = ProgressiveReadiness()
    assert rf.lifecycle(pr) is None and rf.payload(pr) is None


def test_booting_ready_and_degraded() -> None:
    async def go() -> None:
        pr = ProgressiveReadiness()
        pr.mark_running("backend")
        kind, msg, tier = rf.lifecycle(pr)
        assert kind == SYSTEM_HYDRATING and msg == "backend" and tier == "booting"
        await _boot(pr, "clean_slate", "backend", "intelligence")
        assert rf.lifecycle(pr)[:2] == (SYSTEM_READY, "ready")
        # A tier also advances on failure: that is degraded, naming what failed.
        pr2 = ProgressiveReadiness()
        await _boot(pr2, "clean_slate", "backend", failed=("intelligence",))
        assert pr2.tier == ReadinessTier.ACTIVE_LOCAL
        assert rf.lifecycle(pr2)[:2] == (SYSTEM_DEGRADED, "intelligence failed")

    asyncio.run(go())


def test_the_ready_tier_is_configuration(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        pr = ProgressiveReadiness()
        await _boot(pr, "clean_slate", "backend", "intelligence")
        monkeypatch.setenv(rf.READY_TIER_ENV, "active_full")
        assert rf.lifecycle(pr)[0] == SYSTEM_HYDRATING                  # not yet the tier asked for
        monkeypatch.setenv(rf.READY_TIER_ENV, "NOT_A_TIER")
        with caplog.at_level("WARNING", logger="JARVIS.ReadinessFace"):
            assert rf.lifecycle(pr)[0] == SYSTEM_READY
        assert any("not a readiness tier" in r.message for r in caplog.records)

    asyncio.run(go())


def test_the_payload_is_the_lifecycle_frame_the_hud_decodes() -> None:
    async def go() -> None:
        pr = ProgressiveReadiness()
        await _boot(pr, "clean_slate", "backend", failed=("intelligence",))
        p = rf.payload(pr)
        # The JARVISKit DaemonEvent contract, with the lifecycle discriminator.
        assert p["lifecycle"] == SYSTEM_DEGRADED and p["narration_text"] == "intelligence failed"
        assert p["narration_priority"] == "high" and p["source_brain"] == "supervisor"
        # One event shape for every lifecycle source.
        assert lifecycle_event(SYSTEM_READY, state="ready", op_id="x")["narration_text"] == SYSTEM_READY

    asyncio.run(go())


def test_a_face_that_connects_is_told_where_the_boot_stands(monkeypatch: pytest.MonkeyPatch) -> None:
    async def go() -> None:
        pr = ProgressiveReadiness()
        await _boot(pr, "clean_slate", "backend", "intelligence")
        from backend.core import progressive_readiness as prm
        monkeypatch.setattr(prm, "get_readiness", lambda: pr)
        (frame,) = rf.cold_frames()
        # The canonical JARVISKit frame, with no id: (never moves the cursor).
        assert frame.startswith("event:daemon\n") and "id:" not in frame.split("data:", 1)[0]
        data = json.loads(frame.split("data:", 1)[1])
        assert data["lifecycle"] == SYSTEM_READY

    asyncio.run(go())


def test_each_change_is_published_once_onto_the_faces_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: List[Dict[str, Any]] = []

    class Stream:
        async def broadcast_event(self, channel: str, payload: Dict[str, Any]) -> int:
            sent.append({"channel": channel, **payload})
            return 1

    async def go() -> None:
        pr = ProgressiveReadiness()
        from backend.core import event_stream, progressive_readiness as prm
        monkeypatch.setattr(prm, "get_readiness", lambda: pr)
        monkeypatch.setattr(event_stream, "get_event_stream_if_initialized", lambda: Stream())
        pub = rf.install_readiness_face()
        assert rf.install_readiness_face() is pub and pr._state_listeners.count(pub._changed) == 1
        pr.mark_running("backend")
        await _boot(pr, "clean_slate")
        await _boot(pr, "backend", "intelligence")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        kinds = [s["lifecycle"] for s in sent]
        assert kinds[0] == SYSTEM_HYDRATING and kinds[-1] == SYSTEM_READY
        assert all(s["channel"] == "governance" for s in sent)
        n = len(sent)
        await pr.mark_resolved("resources")                              # nothing the face shows changed
        await asyncio.sleep(0)
        assert len(sent) == n and pub.stats["published"] == n

    asyncio.run(go())
