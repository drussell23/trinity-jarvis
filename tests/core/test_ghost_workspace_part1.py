"""Ghost Workspace, Part 1: JARVIS's own display, read live and seen by itself.

The operator's plan (2026-11-15): JARVIS works on its ghost display without
disturbing the user's screen. This part is what everything after it stands on:

* every ``yabai -m`` message goes over the one client (no process per query);
* the ghost display's geometry is read, never assumed, and a point off it is
  an error, never clamped onto it;
* the ghost display is put in the mode configured (1920x1080 at 1x, the
  operator's choice) and CONFIRMED from what macOS reports;
* the capture extension streams a display chosen by id into its own ring;
* the record of windows moved to the ghost display survives asleep screens;
* Secure Event Input and the locked screen are read before anything is typed.

Every test fakes yabai, macOS and BetterDisplay: none touches the real desktop.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import types
from pathlib import Path
from typing import Any, Dict, List, Optional

import pytest

from backend.core import desktop_truth as dt
from backend.core import ghost_geometry as gg
from backend.core.desktop_watch import DesktopState, apply
from tests.core.test_desktop_truth import FakeYabai, Watch, ask_with, ok

ROOT = Path(__file__).resolve().parents[2]


# -- one yabai transport ------------------------------------------------------------------------------

def test_a_yabai_message_is_answered_over_the_client_as_the_process_its_callers_read(monkeypatch):
    async def never(*a, **k):
        raise AssertionError("a process was spawned for a yabai message")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", never)
    monkeypatch.setattr(asyncio, "create_subprocess_shell", never)

    async def run():
        fake = FakeYabai({("query", "--spaces"): b'[{"index":1}]\n', ("query", "--displays"): b"[\n",
                          ("window", "--focus", "7"): b""})
        await fake.start()
        monkeypatch.setenv("JARVIS_YABAI_SOCKET", fake.path)
        try:
            listed = await dt.yabai_message_process("yabai", "-m", "query", "--spaces",
                                                    stdout=asyncio.subprocess.PIPE)
            out, err = await listed.communicate()
            asleep = await dt.yabai_message_process("/opt/homebrew/bin/yabai", "-m", "query", "--displays")
            a_out, a_err = await asleep.communicate()
            refused = await dt.yabai_message_process("yabai -m query --nonsense")      # the shell form
            refused_code = await refused.wait()
            focused = await dt.yabai_message_process("yabai", "-m", "window", "--focus", "7")
            focused_code = await focused.wait()
            ran = await asyncio.to_thread(dt.yabai_message_run, ["yabai", "-m", "query", "--spaces"], text=True)
        finally:
            await fake.stop()
        return (listed.returncode, out, err), (asleep.returncode, a_out, a_err), refused_code, focused_code, ran

    listed, asleep, refused_code, focused_code, ran = asyncio.run(run())
    assert listed == (0, b'[{"index":1}]\n', b"")
    assert asleep[0] == 1 and asleep[1] == b"" and b"screens are asleep" in asleep[2]     # never a "[" to parse
    assert refused_code == 1 and focused_code == 0
    assert ran.returncode == 0 and ran.stdout == '[{"index":1}]\n'


def test_only_a_yabai_message_is_one():
    assert dt.message_args(["/usr/local/bin/yabai", "-m", "query", "--windows"]) == ("query", "--windows")
    assert dt.message_args("yabai -m space --focus 3") == ("space", "--focus", "3")
    assert dt.message_args(("yabai -m query --spaces",)) == ("query", "--spaces")        # create_subprocess_shell's
    for not_a_message in (["yabai", "--version"], ["yabai", "--restart-service"], ["launchctl", "list"], "yabai",
                          "yabai -m query --spaces 2>/dev/null", "yabai -m query --windows | jq ."):
        with pytest.raises(ValueError):
            dt.message_args(not_a_message)


_LAUNCHERS = {"create_subprocess_exec", "Popen", "check_output", "check_call", "call", "run",
              "run_bounded", "run_bounded_async", "create_subprocess_exec_safe"}


def _process_launches_of_a_yabai_message(path: Path) -> List[int]:
    """Lines where a process is still launched to send yabai a message: a
    launcher whose command line starts with yabai (a literal or any name for
    its binary) followed by ``-m`` -- or by arguments spread in from a list
    (``yabai_path, *args``), which is how the ones a literal check missed did
    it (2026-11-16: the actuator, the spatial bridge, a bounded spaces query)."""
    tree = ast.parse(path.read_text())
    found = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "")
        if name == "create_subprocess_shell" and node.args and isinstance(node.args[0], (ast.Constant, ast.JoinedStr)):
            if "yabai -m" in ast.unparse(node.args[0]):
                found.append(node.lineno)
            continue
        if name not in _LAUNCHERS:
            continue
        argv = list(node.args)
        if argv and isinstance(argv[0], ast.List):
            argv = argv[0].elts
        if not argv or "yabai" not in ast.unparse(argv[0]).lower():
            continue
        if isinstance(argv[0], ast.BinOp):            # ["yabai"] + command.split()
            found.append(node.lineno)
            continue
        rest = argv[1:]
        if (rest and isinstance(rest[0], ast.Constant) and rest[0].value == "-m") \
                or any(isinstance(a, ast.Starred) for a in rest):
            found.append(node.lineno)
    return found


CONVERTED = ("backend/vision/yabai_space_detector.py", "backend/vision/ghost_persistence_manager.py",
             "backend/intelligence/yabai_spatial_intelligence.py",
             "backend/context_intelligence/managers/window_capture_manager.py",
             "backend/context_intelligence/managers/multi_monitor_manager.py", "backend/system/app_library.py",
             "backend/intelligence/enhanced_sai_orchestrator.py",
             "backend/context_intelligence/managers/system_state_manager.py",
             "backend/context_intelligence/executors/action_executor.py", "backend/vision/multi_monitor_detector.py",
             "backend/vision/macos_video_capture_advanced.py", "backend/ghost_hands/orchestrator.py",
             "backend/display/advanced_display_monitor.py",
             "backend/core/computer_use_bridge.py", "backend/ghost_hands/yabai_aware_actuator.py")


@pytest.mark.parametrize("rel", CONVERTED)
def test_no_process_is_launched_to_send_yabai_a_message(rel):
    assert _process_launches_of_a_yabai_message(ROOT / rel) == []


# -- the ghost display's geometry ----------------------------------------------------------------------

def _truth(scale=1.0, ghost=True):
    displays = [dt.Display(id=1, name="Built-in Retina Display", is_ghost=False, main=True,
                           frame=(0, 0, 1440, 900), visible=(0, 25, 1440, 875), index=1, scale=2.0)]
    if ghost:
        displays.append(dt.Display(id=21, name="JARVIS GHOST", is_ghost=True, main=False,
                                   frame=(1440, 0, 1920, 1080), visible=(1440, 0, 1920, 1080), index=2, scale=scale))
    return dt.DesktopTruth(displays=tuple(displays))


def test_the_ghost_geometry_is_read_from_the_truth():
    geo = gg.from_truth(_truth())
    assert (geo.display_id, geo.frame, geo.size, geo.scale) == (21, (1440, 0, 1920, 1080), (1920, 1080), 1.0)
    assert gg.from_truth(_truth(ghost=False)) is None and gg.from_truth(None) is None


def test_a_point_off_the_ghost_display_is_an_error_never_clamped():
    geo = gg.from_truth(_truth())
    assert geo.to_global(0, 0) == (1440.0, 0.0) and geo.to_global(1919, 1079) == (3359.0, 1079.0)
    for local in ((-1, 0), (1920, 0), (0, 1080), (2000, 50)):
        with pytest.raises(gg.OutsideGhost):
            geo.to_global(*local)
    with pytest.raises(gg.OutsideGhost):
        geo.require_inside(100, 100)                       # on the user's screen
    assert geo.require_inside(1500, 10) == (1500.0, 10.0)


def test_a_capture_pixel_maps_by_the_captures_own_size_not_an_assumed_scale():
    geo = gg.from_truth(_truth())
    assert geo.from_capture(1920, 1080, 3840, 2160) == (1440 + 960.0, 540.0)    # a 2x capture
    assert geo.from_capture(960, 540, 1920, 1080) == (1440 + 960.0, 540.0)      # a 1x capture
    assert geo.from_capture(480, 270, 960, 540) == (1440 + 960.0, 540.0)        # a downsampled frame
    with pytest.raises(gg.OutsideGhost):
        geo.from_capture(1920, 10, 1920, 1080)
    with pytest.raises(gg.OutsideGhost):
        geo.from_capture(0, 0, 0, 0)


def test_the_backing_scale_comes_from_the_watcher_and_is_never_assumed():
    st, _ = apply(None, {"event": "state", "displays": [
        {"id": 1, "name": "Built-in", "main": True, "frame": [0, 0, 1440, 900], "scale": 2.0},
        {"id": 21, "name": "JARVIS GHOST", "main": False, "frame": [1440, 0, 1920, 1080]}]})
    assert [d["scale"] for d in st.displays] == [2.0, None]                   # not said -> unknown, not 1 or 2
    src = (ROOT / "backend/ghost_hands/desktop_watcher.py").read_text()
    assert "backingScaleFactor()" in src

    displays = ({"id": 21, "name": "JARVIS GHOST", "main": False, "frame": (1440, 0, 1920, 1080),
                 "visible": (1440, 0, 1920, 1080), "scale": 1.0},)
    source = dt.DesktopTruthSource(
        ask=ask_with({"--displays": ok([{"id": 21, "index": 2, "spaces": [6]}]),
                      "--spaces": ok([{"index": 6, "display": 2, "is-visible": True}]), "--windows": ok([])}),
        watch=Watch(DesktopState(displays=displays)))
    truth = asyncio.run(source.truth())
    assert truth.displays[0].scale == 1.0


# -- the ghost display's mode -------------------------------------------------------------------------

class _Ran:
    def __init__(self, out=b"", err=b"", code=0):
        self.stdout, self.stderr, self.returncode = out, err, code


def _phantom(monkeypatch, readings: List[Any], answers: Optional[Dict[str, _Ran]] = None):
    from backend.system import phantom_hardware_manager as phm
    mgr = phm.PhantomHardwareManager.__new__(phm.PhantomHardwareManager)
    mgr.preferred_resolution, mgr.preferred_hidpi = "1920x1080", False
    mgr.ghost_display_name, mgr._cached_cli_path = "JARVIS GHOST", "/fake/betterdisplaycli"
    from backend.system.ghost_display_reconciler import GhostDisplay
    mgr._ghost_display_info = types.SimpleNamespace(
        resolution="1920x1080", screen=GhostDisplay(tag_id="153", display_tag_id="209", name="JARVIS GHOST"))
    mgr._stats = {"resolution_changes": 0}
    calls: List[tuple] = []

    async def exec_(*argv, timeout):
        calls.append(argv)
        return (answers or {}).get(argv[1], _Ran(b"done"))
    mgr._exec = exec_
    left = list(readings)

    async def current(timeout=None):
        return left.pop(0) if len(left) > 1 else left[0]
    monkeypatch.setattr(gg, "current", current)
    monkeypatch.setattr(dt, "get_desktop_truth", lambda: types.SimpleNamespace(invalidate=lambda: None))
    monkeypatch.setenv("JARVIS_GHOST_MODE_CONFIRM_S", "0.5")
    return mgr, calls


def _geo(w, h, scale):
    return gg.GhostGeometry(display_id=21, name="JARVIS GHOST", frame=(1440, 0, w, h), visible=(1440, 0, w, h),
                            scale=scale)


def test_the_ghost_display_is_put_in_the_mode_configured_and_confirmed_from_macos(monkeypatch):
    five_k, wanted = _geo(2560, 1440, 2.0), _geo(1920, 1080, 1.0)
    mgr, calls = _phantom(monkeypatch, [five_k, five_k, wanted])
    assert asyncio.run(mgr.apply_display_mode_async()) is True
    sets = [c[1:] for c in calls if c[1] == "set"]
    # Named by tag, each to its own object -- never left for BetterDisplay to pick (2026-11-16).
    assert ("set", "-tagID=153", "-virtualScreenHiDPI=off") in sets
    assert ("set", "-tagID=209", "-resolution=1920x1080", "-hiDPI=off") in sets
    assert mgr._stats["resolution_changes"] == 1                              # counted once confirmed


def test_already_in_that_mode_by_macoss_reading_nothing_is_set(monkeypatch):
    mgr, calls = _phantom(monkeypatch, [_geo(1920, 1080, 1.0)])
    assert asyncio.run(mgr.apply_display_mode_async()) is True and calls == []


def test_a_refused_or_unconfirmed_mode_is_said_as_such(monkeypatch):
    five_k = _geo(2560, 1440, 2.0)
    mgr, _ = _phantom(monkeypatch, [five_k], {"set": _Ran(b"Failed.")})
    assert asyncio.run(mgr.apply_display_mode_async()) is False
    mgr, _ = _phantom(monkeypatch, [five_k])                                  # set "worked", macOS never changed
    assert asyncio.run(mgr.apply_display_mode_async()) is False
    assert mgr._ghost_display_info.resolution == "1920x1080"                 # untouched: not recorded as applied
    assert mgr._stats["resolution_changes"] == 0


def test_the_mode_is_applied_after_connecting_and_judged_by_what_is_measured():
    from backend.system import phantom_hardware_manager as phm
    src = inspect.getsource(phm.PhantomHardwareManager)
    # One attach (made, found, restored, reconnected): connected, listed by macOS, THEN put in its mode.
    attach = inspect.getsource(phm.PhantomHardwareManager._attach_async)
    assert attach.index("_set_connected_async(cli, True)") < attach.index("self._attached_reading, budget_s") \
        < attach.index("self.apply_display_mode_async(cli)")
    assert src.count("self.apply_display_mode_async(cli)") == 1 and "_connect_virtual_display_async" not in src
    # The runtime path (the display pressure controller) and the boot path are one setter.
    resolution = inspect.getsource(phm.PhantomHardwareManager.set_resolution_async)
    assert "self._set_mode_async(resolution" in resolution
    assert "self._set_mode_async(self.preferred_resolution" in inspect.getsource(
        phm.PhantomHardwareManager.apply_display_mode_async)


# -- seeing the ghost display -------------------------------------------------------------------------

def test_each_stream_has_its_own_ring():
    from backend.vision.shm_frame_reader import SHM_NAME, ring_name
    assert ring_name() == SHM_NAME == b"/jarvis_frame_bridge"               # the main display: unchanged
    assert ring_name(21) == b"/jarvis_frame_bridge.21"
    assert ring_name(0, 4242) == b"/jarvis_frame_bridge.w4242"
    assert len({ring_name(), ring_name(21), ring_name(0, 21)}) == 3
    with pytest.raises(ValueError):
        ring_name(10 ** 12)

    from backend.vision.realtime.frame_pipeline import FramePipeline
    assert FramePipeline(use_sck=False, display_id=21)._ring == b"/jarvis_frame_bridge.21"
    assert FramePipeline(use_sck=False)._ring == SHM_NAME


def test_the_pipeline_builds_the_extension_first_and_waits_on_evidence():
    from backend.vision.realtime import frame_pipeline as fp
    from backend.vision import capture_extension
    loop = inspect.getsource(fp.FramePipeline._shm_capture_loop)
    # Through the extension's one loader (L5, #71136), which builds it when
    # its sources changed before it is first imported.
    assert "capture_extension.ensure_loaded()" in loop
    assert loop.index("capture_extension.ensure_loaded()") < loop.index("_start_sck_background_thread")
    ensure = inspect.getsource(capture_extension.ensure_loaded)
    assert "native_build.ensure(_artifact())" in ensure and ensure.index("native_build.ensure") < ensure.index("_load()")
    # Woken by the writer (its fd), never a timed poll of the ring.
    assert "asyncio.sleep(" not in loop and "adaptive_poll" not in loop and "has_new_frame()" not in loop
    assert "loop.add_reader(wake_fd, woken.set)" in loop and "reader.ack()" in loop
    thread = inspect.getsource(fp.FramePipeline._start_sck_background_thread)
    assert "self._scoped_stream(target_fps, buffer_frames)" in thread          # made with its capture scope
    scoped = inspect.getsource(fp.FramePipeline._scoped_stream)
    assert "self._native_config(target_fps, buffer_frames)" in scoped
    config = inspect.getsource(fp.FramePipeline._native_config)
    assert "config.display_id = self._display_id" in config and "config.shm_name = self._ring.decode()" in config


def test_the_capture_extension_is_a_kernel_artifact_built_for_this_interpreter():
    import sysconfig

    from backend.core import native_build
    art = native_build.ARTIFACTS["fast-capture-stream"]()
    assert art.env["JARVIS_CAPTURE_PYTHON"]
    assert art.command[-1].endswith("backend/native_extensions/build_capture_stream.sh")
    names = {p.name for p in native_build.source_files(art)}
    assert {"fast_capture_stream.mm", "python_stream_bindings.cpp", "shm_frame_bridge.h", "fast_capture_stream.h", "capture_scope.h",
            "CMakeLists.txt", "build_capture_stream.sh"} <= names
    assert "fast_capture.mm" not in names                                     # not compiled into it
    product = art.product()
    assert product is None or product.name == f"fast_capture_stream{sysconfig.get_config_var('EXT_SUFFIX')}"


def test_the_native_stream_chooses_its_display_by_id_and_never_guesses_a_size():
    mm = (ROOT / "JARVIS-Apple/JARVISKit/Sources/CSightCapture/fast_capture_stream.mm").read_text()
    assert "find_main_display" not in mm and "displays[0]" not in mm
    assert "display.displayID == want" in mm and "CGMainDisplayID()" in mm
    assert "width > 1600" not in mm                                           # the "retina" guess
    assert "mainScreen" not in mm and ": 1920" not in mm and ": 1080" not in mm
    assert "shm_writer(cfg.shm_name, cfg.wake_dir)" in mm
    bridge = (ROOT / "JARVIS-Apple/JARVISKit/Sources/CSightCapture/shm_frame_bridge.h").read_text()
    assert "shm_open(name_.c_str(), O_CREAT | O_EXCL | O_RDWR, 0600)" in bridge      # created exclusively
    cmake = (ROOT / "backend/native_extensions/CMakeLists.txt").read_text()
    assert "DESTINATION ${CMAKE_CURRENT_SOURCE_DIR}/../" not in cmake


# -- the record of windows on the ghost display -------------------------------------------------------

def _where(monkeypatch, record, *, ghost=True, truth=True, server_raises=False):
    """Where window 7 is, from a stand-in window server *record* (None: no
    such window) and the displays of ``_truth``."""
    from backend.core import window_presence as wp
    from backend.vision import ghost_persistence_manager as gpm

    def server(wid):
        if server_raises:
            raise RuntimeError("window server")
        return record

    async def bounded(timeout=None):
        return _truth(ghost=ghost) if truth else None
    monkeypatch.setattr(wp, "server_record", server)
    monkeypatch.setattr(dt, "bounded_truth", bounded)
    return asyncio.run(gpm.GhostPersistenceManager.where(7))


def at(x, y, w=800, h=600):
    return {"kCGWindowNumber": 7, "kCGWindowBounds": {"X": x, "Y": y, "Width": w, "Height": h}}


def test_where_a_leased_window_is_is_read_from_the_window_server_not_yabai(monkeypatch):
    """Live 2026-11-27 (L2): yabai was not loaded, every leased window read
    UNKNOWN, and none could come back from JARVIS's display."""
    from backend.vision import ghost_persistence_manager as gpm

    async def no_yabai(*args, **kwargs):
        raise AssertionError("yabai is not asked")
    monkeypatch.setattr(dt, "yabai_ask", no_yabai)
    assert _where(monkeypatch, None) == (gpm.GONE, "")                                       # no such window
    assert _where(monkeypatch, at(1600, 100)) == (gpm.ON_GHOST, "")                          # by display, not Space
    assert _where(monkeypatch, at(100, 100)) == (gpm.ELSEWHERE, "")
    assert _where(monkeypatch, at(100, 100), ghost=False) == (gpm.ELSEWHERE, "")            # no ghost: not on it
    assert _where(monkeypatch, at(1600, 100), ghost=False) == (gpm.UNKNOWN, gpm.OFF_EVERY_DISPLAY)   # never "yours"
    assert _where(monkeypatch, at(900, 100)) == (gpm.ELSEWHERE, "")             # straddling: its centre is the user's
    assert _where(monkeypatch, at(1300, 100)) == (gpm.ON_GHOST, "")             # straddling: its centre is the ghost's
    assert _where(monkeypatch, at(9000, 9000)) == (gpm.UNKNOWN, gpm.OFF_EVERY_DISPLAY)
    assert _where(monkeypatch, {"kCGWindowNumber": 7}) == (gpm.UNKNOWN, gpm.WINDOW_BOUNDS_UNKNOWN)
    assert _where(monkeypatch, at(1600, 100), truth=False) == (gpm.UNKNOWN, gpm.DISPLAYS_UNKNOWN)
    assert _where(monkeypatch, at(1600, 100), server_raises=True) == (gpm.UNKNOWN, gpm.WINDOW_SERVER_UNREADABLE)
    assert asyncio.run(gpm.GhostPersistenceManager.where_is(7)) == gpm.UNKNOWN                # the same answer


def test_asleep_screens_at_boot_keep_every_record(monkeypatch, tmp_path):
    from backend.vision import ghost_persistence_manager as gpm
    mgr = gpm.GhostPersistenceManager(state_dir=str(tmp_path))
    mgr._state = gpm.GhostPersistenceState(session_id="earlier", windows={
        "7": gpm.PersistedWindowState(window_id=7, app_name="Safari", original_space=4, original_x=0, original_y=0,
                                      original_width=800, original_height=600, ghost_space=6, teleported_at="t")})
    answers = {"where": gpm.UNKNOWN}

    async def where_is(window_id):
        return answers["where"]
    monkeypatch.setattr(mgr, "where_is", where_is)
    assert asyncio.run(mgr._audit_stranded_windows()) == [] and "7" in mgr._state.windows
    answers["where"] = gpm.ON_GHOST
    stranded = asyncio.run(mgr._audit_stranded_windows())
    assert [s.window_id for s in stranded] == [7] and stranded[0].repatriation_possible
    answers["where"] = gpm.GONE
    asyncio.run(mgr._audit_stranded_windows())
    assert "7" not in mgr._state.windows                                      # dropped only on an answer


def test_bring_back_uses_the_same_answer():
    from backend.voice import intelligent_command_handler as ich
    src = inspect.getsource(ich)
    assert "persistence_manager.where_is(state.window_id)" in src and "_check_window_location" not in src


# -- Secure Event Input -------------------------------------------------------------------------------

def test_typing_is_safe_only_when_both_are_known_clear():
    from backend.core import secure_input as si
    clear = si.read(probe=lambda: False, session=lambda: {"kCGSSessionOnConsoleKey": True})
    assert clear.typing_is_safe and clear.why_not() == ""

    held = si.read(probe=lambda: True, session=lambda: {"kCGSSessionSecureInputPID": 812},
                   name_of=lambda pid: "1Password" if pid == 812 else None)
    assert not held.typing_is_safe and (held.holder_pid, held.holder) == (812, "1Password")
    assert "1Password has secure keyboard entry on" in held.why_not()

    locked = si.read(probe=lambda: False, session=lambda: {"CGSSessionScreenIsLocked": True})
    assert not locked.typing_is_safe and locked.why_not() == "the screen is locked"

    def broken():
        raise OSError("no Carbon")
    unknown = si.read(probe=broken, session=lambda: None)
    assert unknown.enabled is None and not unknown.typing_is_safe and "cannot be told" in unknown.why_not()
