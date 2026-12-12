"""Part 5 PR 3 (2026-11-16): no screenshot loop JARVIS was not asked for,
app switches from the desktop watch only, and no image or phrase-list work
on the event loop.

The live session it answers: with the ambient policy at "context" (no
continuous capture, nothing spoken unasked), the kernel started its own
screen analyzer because the vision cortex was (rightly) off -- 236 full
screenshots, one every ~3.9 s -- and narrated "You switched to unknown app":
it read ``payload["app"]`` of an event that says ``app_name``, and the
analyzer guessed the app from each screenshot by asking for the frontmost
app, "Unknown" when the ask failed. The image check decoded each 5K frame on
the loop (1.09 s), and the phrase-list rebuild ran on it too (0.64 s)."""
from __future__ import annotations

import asyncio
import gc
import inspect
import threading
from typing import Any, Dict, List

import pytest

from backend.core import ambient_context
from backend.core import desktop_watch as dw


@pytest.fixture(autouse=True)
def _fresh_watch():
    dw.reset_for_tests()
    yield
    dw.reset_for_tests()


class _Handler:
    """The analyzer's vision handler: frames on demand, no model."""

    def __init__(self) -> None:
        self.captures = 0
        self.describes = 0

    async def capture_screen(self):
        from PIL import Image
        self.captures += 1
        return Image.new("RGB", (64, 64), color=(min(255, 30 * self.captures), 20, 10))

    async def describe_screen(self, params):
        self.describes += 1
        return {"success": True, "description": f"screen #{self.describes}", "data": {}}


def _analyzer():
    pytest.importorskip("psutil")
    from backend.vision.continuous_screen_analyzer import MemoryAwareScreenAnalyzer

    handler = _Handler()
    analyzer = MemoryAwareScreenAnalyzer(handler)

    async def memory_ok(_mb):
        return True, None
    analyzer._check_analysis_memory = memory_ok        # type: ignore[method-assign]
    analyzer.config["cache_duration_seconds"] = 1e-6
    return analyzer, handler


def _heard(analyzer, kind: str) -> List[Dict[str, Any]]:
    got: List[Dict[str, Any]] = []

    async def on(data):
        got.append(data)
    analyzer._test_refs = getattr(analyzer, "_test_refs", []) + [on]   # _CallbackSet holds it weakly
    analyzer.register_callback(kind, on)
    return got


async def _switch(frm: str, to: str, *, bundle: str = "com.example.to", window: str = "Doc 1") -> None:
    """macOS says *to* is in front now (the watcher's event), delivered to
    every subscriber the way the watch delivers it."""
    watch = dw.get_desktop_watch()
    before = dw.DesktopState(app=frm, pid=1, bundle="com.example.from")
    after = dw.DesktopState(app=to, pid=2, bundle=bundle, window=window, window_id=7)
    watch.state = after
    watch._deliver(dw.DesktopEvent(dw.APP_ACTIVATED, after, before))
    await asyncio.sleep(0)
    while watch._delivering:
        await asyncio.gather(*list(watch._delivering))


# -- app switches: the desktop watch's, never polled --------------------------------


def test_an_app_switch_is_the_desktop_watchs_with_one_payload(monkeypatch):
    monkeypatch.setattr(ambient_context, "_protected", lambda bundle: False)
    analyzer, _ = _analyzer()
    heard = _heard(analyzer, "app_changed")

    async def go():
        await _switch("Safari", "Terminal")
    asyncio.run(go())
    assert len(heard) == 1
    event = heard[0]
    assert event["app_name"] == "Terminal" and event["previous_app"] == "Safari"
    assert event["analysis_source"] == "desktop_watch" and event["window_title"] == "Doc 1"
    assert event["bundle"] == "com.example.to" and event["pid"] == 2


def test_frames_never_ask_which_app_is_in_front_and_never_say_unknown(monkeypatch):
    import backend.ghost_hands.running_apps as running_apps

    def asked():
        raise AssertionError("the app in front was polled")
    monkeypatch.setattr(running_apps, "frontmost", asked)
    analyzer, handler = _analyzer()
    switches = _heard(analyzer, "app_changed")
    changes = _heard(analyzer, "content_changed")

    async def go():
        for _ in range(4):
            await analyzer._capture_and_analyze()
    asyncio.run(go())
    assert handler.captures == 4
    assert switches == []                                       # frames are not app switches
    assert all("unknown" not in str(c.get("app") or "").lower() for c in changes)
    assert not hasattr(analyzer, "_quick_screen_analysis") and not hasattr(analyzer, "_get_focused_app_local")


def test_a_protected_apps_window_title_is_not_passed_on(monkeypatch):
    monkeypatch.setattr(ambient_context, "_protected", lambda bundle: bundle == "com.example.vault")
    analyzer, _ = _analyzer()
    heard = _heard(analyzer, "app_changed")

    async def go():
        await _switch("Safari", "Vault", bundle="com.example.vault", window="bank login")
    asyncio.run(go())
    assert heard[0]["app_name"] == "Vault" and heard[0]["window_title"] == ""


def test_the_app_in_front_when_it_is_made_is_known_without_a_switch():
    watch = dw.get_desktop_watch()
    watch.state = dw.DesktopState(app="Xcode", pid=3)
    analyzer, _ = _analyzer()
    assert analyzer.current_screen_state["quick_app"] == "Xcode"


def test_a_switch_asks_the_model_again_and_its_description_settles_it():
    analyzer, handler = _analyzer()

    async def go():
        await analyzer._capture_and_analyze()                   # first frame: described
        first = handler.describes
        analyzer.current_screen_state["timestamp"] = 10 ** 12  # the interval is not the reason
        await _switch("Safari", "Terminal")
        assert analyzer._needs_full_analysis(None) is True
        await analyzer._capture_and_analyze()
        assert handler.describes == first + 1                   # the switch re-described it
        assert analyzer._needs_full_analysis(None) is False     # and that settled it
    asyncio.run(go())


def test_a_dropped_analyzer_stops_hearing_the_desktop():
    analyzer, _ = _analyzer()
    watch = dw.get_desktop_watch()
    assert len(watch._subscribers) == 1
    del analyzer
    gc.collect()

    async def go():
        await _switch("Safari", "Terminal")
    asyncio.run(go())
    assert watch._subscribers == []


# -- the analyzer's own screenshot loop asks the ambient policy ------------------------


@pytest.mark.parametrize("mode,runs", [("context", False), ("continuous", True), ("typo", False)])
def test_the_analyzers_own_capture_loop_runs_only_by_the_ambient_policy(monkeypatch, mode, runs):
    monkeypatch.setenv("JARVIS_AMBIENT_MODE", mode)
    analyzer, _ = _analyzer()

    async def go():
        started = await analyzer.start_monitoring()
        running = analyzer.is_monitoring and analyzer._monitoring_task is not None
        await analyzer.stop_monitoring()
        return started, running
    assert asyncio.run(go()) == (runs, runs)


def test_the_kernel_no_longer_runs_a_screen_analyzer_of_its_own():
    import unified_supervisor as us
    src = inspect.getsource(us.JarvisSystemKernel)
    for gone in ("_activate_screen_observation", "_connect_screen_narration", "ScreenNarrationBridge",
                 "You switched to", "MemoryAwareScreenAnalyzer(", "_screen_analyzer"):
        assert gone not in src, gone
    publish = inspect.getsource(us.JarvisSystemKernel._publish_visual_pipeline_state)
    assert '"_vision_cortex"' in publish and "unprompted_speech_allowed()" in publish


def test_the_vision_cortex_says_when_it_has_no_perception():
    """No Ferrari Engine and a "context" policy: the cortex does not claim
    the analyzer's capture as its fallback."""
    src = inspect.getsource(__import__("backend.vision.realtime.vision_cortex", fromlist=["x"]).VisionCortex)
    assert "if await self._analyzer.start_monitoring():" in src


# -- off the event loop ------------------------------------------------------------------


def test_the_phrase_list_is_built_and_digested_off_the_loop():
    from backend.voice.asr_context import AsrContextRegistry, InstalledApp

    threads: List[str] = []

    def aliases():
        threads.append(threading.current_thread().name)
        return [["visual studio code", "vs code"]]

    sent: List[Any] = []

    async def send(phrases, digest):
        sent.append((phrases, digest))
        return True

    async def inventory():
        return [InstalledApp("Visual Studio Code", "/Applications/Visual Studio Code.app")], []

    async def go():
        reg = AsrContextRegistry(send, inventory=inventory, agents=lambda: ["jarvis"], aliases=aliases)
        loop_thread = threading.current_thread().name
        await reg.handle("status", {"asr_context": {"max_phrases": 10, "digest": None}})
        await asyncio.sleep(0)
        await reg.wait_idle()
        return loop_thread
    loop_thread = asyncio.run(go())
    assert threads and all(t != loop_thread for t in threads), threads
    phrases, digest = sent[-1]
    from backend.voice.asr_context import digest_of
    assert "vs code" in phrases and digest == digest_of(phrases)


def test_an_alias_table_is_parsed_once_per_version_of_its_file(tmp_path, monkeypatch):
    from backend.voice import asr_context as ac

    parsed: List[Any] = []
    real = ac._parse_literal

    def counting(path, owner, name):
        parsed.append(path)
        return real(path, owner, name)
    monkeypatch.setattr(ac, "_parse_literal", counting)
    f = tmp_path / "m.py"
    f.write_text("class A:\n    T = {'a': ['b']}\n")
    assert ac._literal_from_source(f, "A", "T") == {"a": ["b"]}
    assert ac._literal_from_source(f, "A", "T") == {"a": ["b"]}
    assert len(parsed) == 1
    f.write_text("class A:\n    T = {'a': ['b', 'c']}\n")            # edited: read again
    assert ac._literal_from_source(f, "A", "T") == {"a": ["b", "c"]}
    assert len(parsed) == 2


def test_a_captured_png_is_decoded_off_the_loop_and_outlives_its_file(tmp_path):
    from PIL import Image
    from backend.vision.claude_vision_analyzer_main import _decoded_png

    path = tmp_path / "shot.png"
    Image.new("RGB", (32, 16), color=(1, 2, 3)).save(path)
    image = _decoded_png(str(path))
    path.unlink()
    from PIL import ImageFile
    assert not isinstance(image, ImageFile.ImageFile)            # its pixels in memory, not a file to read
    assert image.size == (32, 16) and image.getpixel((0, 0)) == (1, 2, 3)


def test_a_capture_is_checked_off_the_loop(monkeypatch):
    from PIL import Image
    import backend.vision.claude_vision_analyzer_main as cvm

    analyzer = object.__new__(cvm.ClaudeVisionAnalyzer)
    analyzer._capture_circuit_open = False
    analyzer._capture_circuit_open_since = 0.0
    analyzer._capture_consecutive_failures = 0
    analyzer._capture_permission_denied = False
    analyzer._capture_last_permission_check = 0.0
    analyzer._CAPTURE_CIRCUIT_THRESHOLD = 5
    analyzer._CAPTURE_CIRCUIT_PROBE_INTERVAL = 60.0

    class _Cfg:
        prefer_video_over_screenshots = False
    analyzer.config = _Cfg()
    frame = Image.new("RGB", (8, 8), color=(9, 9, 9))
    frame.putpixel((0, 0), (200, 0, 0))
    threads: List[str] = []

    async def capture():
        return frame
    real = cvm.ClaudeVisionAnalyzer._validate_captured_image

    def validate(self, image):
        threads.append(threading.current_thread().name)
        return real(self, image)
    monkeypatch.setattr(analyzer, "_capture_macos_screencapture", capture, raising=False)
    monkeypatch.setattr(analyzer, "_capture_pil_imagegrab", capture, raising=False)
    monkeypatch.setattr(cvm.ClaudeVisionAnalyzer, "_validate_captured_image", validate)

    async def go():
        return await analyzer.capture_screen(), threading.current_thread().name
    got, loop_thread = asyncio.run(go())
    assert got is frame
    assert threads and all(t != loop_thread for t in threads), threads


def test_the_agi_os_monitor_asks_the_policy_before_building_or_probing(monkeypatch):
    """Under "context" the AGI OS screen monitor builds no vision analyzer
    and takes no probe screenshot -- it asked the policy first."""
    import sys
    from backend.agi_os.agi_os_coordinator import AGIOSCoordinator

    monkeypatch.setenv("JARVIS_AMBIENT_MODE", "context")
    for name in ("vision.claude_vision_analyzer_main", "vision.continuous_screen_analyzer"):
        monkeypatch.setitem(sys.modules, name, None)            # building either would raise ImportError

    coordinator = AGIOSCoordinator()
    coordinator._config["enable_proactive_monitoring"] = True
    asyncio.run(coordinator._init_screen_analyzer())
    status = coordinator._component_status["screen_analyzer"]
    assert status.available is False and "ambient policy" in (status.error or "")
    assert coordinator._screen_analyzer is None
