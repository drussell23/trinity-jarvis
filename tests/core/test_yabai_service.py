"""yabai's state, said once; one watch; one policy-gated revive; every consumer reads it.

2026-11-25 13:17: yabai's LaunchAgent was installed but launchd had not loaded it.
Five parts said so in their own words (one "not installed", one an ERROR), one
waited 18 s for yabai to see a display -- holding the ghost display past its 30 s
budget -- and desktop truth ran ``yabai --restart-service``, a kickstart that
cannot start a service launchd has not loaded. The operator's rule: JARVIS never
starts or restarts yabai unless ``desktop.yabai_auto_start`` says it may.

No test here reaches the operator's yabai or launchd: the socket is a temporary
one, the binary a stand-in script, launchd's answer and every command injected.
"""
from __future__ import annotations

import asyncio
import logging
import os
import socket
import subprocess
import tempfile
import threading
import time
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from backend.core import desktop_truth as dt
from backend.core import policy_file
from backend.core import yabai_service as ys

#: The real launchd question and desktop truth's restart, kept before the
#: conftest fixture stands in for them.
REAL_SERVICE_LOADED = ys.service_loaded
REAL_RESTART = dt._restart_yabai_service


@pytest.fixture
def desktop_policy(monkeypatch):
    """The policy's ``desktop`` section as each test says it."""
    said: Dict[str, Any] = {"yabai_auto_start": False, "yabai_service_label": "com.example.yabai",
                            "yabai_service_command_s": 2.0}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: dict(said) if name == "desktop" else real(name))
    return said


@pytest.fixture
def sock_dir():
    with tempfile.TemporaryDirectory(prefix="ys", dir="/tmp") as folder:     # a unix socket's path is short
        yield folder


def _binary(folder: str) -> str:
    path = os.path.join(folder, "yabai")
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\nexit 0\n")
    os.chmod(path, 0o755)
    return path


def _health(state: str, executable: Any = "/opt/homebrew/bin/yabai", detail: str = "no socket") -> dt.YabaiHealth:
    return dt.YabaiHealth(state, executable if state != dt.NOT_INSTALLED else None, detail)


class Commands:
    """Stands in for run_bounded_async: records each command, answers as told."""

    def __init__(self, monkeypatch, *, returncode: int = 0, stdout: str = "", stderr: str = "") -> None:
        from backend.core import bounded_subprocess
        self.ran: List[List[str]] = []
        self.answer = subprocess.CompletedProcess([], returncode, stdout, stderr)

        async def run(cmd, **kwargs):
            self.ran.append(list(cmd))
            return None if self.answer is None else subprocess.CompletedProcess(cmd, self.answer.returncode,
                                                                                self.answer.stdout,
                                                                                self.answer.stderr)
        monkeypatch.setattr(bounded_subprocess, "run_bounded_async", run)


def _state(monkeypatch, health: dt.YabaiHealth, loaded: Any = None) -> None:
    async def yabai_health(*, fresh: bool = False):
        return health

    async def service_loaded():
        return loaded
    monkeypatch.setattr(dt, "yabai_health", yabai_health)
    monkeypatch.setattr(ys, "service_loaded", service_loaded)


# -- the policy -----------------------------------------------------------------------------------

def test_the_shipped_policy_never_starts_yabai_and_names_its_label_and_bound():
    policy_file.reset_for_tests()
    found = ys.policy()
    assert found["auto_start"] is False
    assert found["label"] == "com.koekeishiya.yabai" and found["command_s"] > 0


@pytest.mark.parametrize("value", [None, "true", 1, "yes"])
def test_only_a_literal_true_opts_in(desktop_policy, value):
    desktop_policy["yabai_auto_start"] = value
    assert ys.auto_start() is False
    desktop_policy["yabai_auto_start"] = True
    assert ys.auto_start() is True


def test_an_unreadable_policy_is_read_as_start_nothing(monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: (_ for _ in ()).throw(OSError("gone")))
    assert ys.policy() == {"auto_start": False, "label": "", "command_s": 0.0}


# -- the four states, each one sentence ------------------------------------------------------------

def test_four_states_each_said_as_what_a_person_does_about_it():
    running = ys.YabaiStatus(_health(dt.RUNNING_HEALTHY))
    absent = ys.YabaiStatus(_health(dt.NOT_INSTALLED))
    unloaded = ys.YabaiStatus(_health(dt.INSTALLED_NOT_RUNNING), loaded=False)
    stuck = ys.YabaiStatus(_health(dt.INSTALLED_NOT_RUNNING, detail="socket there, no listener"), loaded=True)
    unknown = ys.YabaiStatus(_health(dt.INSTALLED_NOT_RUNNING), loaded=None)
    assert [s.state for s in (running, absent, unloaded, stuck, unknown)] == \
        [ys.RUNNING, ys.NOT_INSTALLED, ys.NOT_LOADED, ys.NOT_ANSWERING, ys.NOT_ANSWERING]
    assert running.available and not unloaded.available and unloaded.installed and not absent.installed
    assert "not installed" in absent.said()
    assert "launchd has not loaded" in unloaded.said() and "yabai --start-service" in unloaded.said()
    assert "/opt/homebrew/bin/yabai" in unloaded.said() and "not installed" not in unloaded.said()
    assert "not answering (socket there, no listener)" in stuck.said() and "--restart-service" in stuck.said()
    for status in (absent, unloaded, stuck):
        assert "brought forward without it" in status.said()


# -- launchd's answer --------------------------------------------------------------------------------

@pytest.mark.parametrize("returncode, stderr, loaded", [
    (0, "", True),
    (113, 'Bad request.\nCould not find service "com.example.yabai" in domain for user gui: 501', False),
    (5, "something else", None),
])
def test_launchd_is_asked_for_the_policys_label_in_this_users_gui_domain(monkeypatch, desktop_policy,
                                                                        returncode, stderr, loaded):
    commands = Commands(monkeypatch, returncode=returncode, stderr=stderr)
    assert asyncio.run(REAL_SERVICE_LOADED()) is loaded
    assert commands.ran == [["launchctl", "print", f"gui/{os.getuid()}/com.example.yabai"]]


def test_launchd_is_not_asked_without_a_label_or_a_bound_and_no_answer_is_unknown(monkeypatch, desktop_policy):
    commands = Commands(monkeypatch)
    desktop_policy["yabai_service_label"] = ""
    assert asyncio.run(REAL_SERVICE_LOADED()) is None
    desktop_policy["yabai_service_label"] = "com.example.yabai"
    desktop_policy["yabai_service_command_s"] = 0
    assert asyncio.run(REAL_SERVICE_LOADED()) is None and commands.ran == []
    desktop_policy["yabai_service_command_s"] = 2.0
    commands.answer = None                                              # timed out
    assert asyncio.run(REAL_SERVICE_LOADED()) is None


def test_launchd_is_asked_only_while_the_socket_does_not_answer(monkeypatch):
    asked = []

    async def service_loaded():
        asked.append(1)
        return False
    monkeypatch.setattr(ys, "service_loaded", service_loaded)
    for state, want in ((dt.RUNNING_HEALTHY, []), (dt.NOT_INSTALLED, []), (dt.INSTALLED_NOT_RUNNING, [1])):
        asked.clear()

        async def yabai_health(*, fresh=False, _state=state):
            return _health(_state)
        monkeypatch.setattr(dt, "yabai_health", yabai_health)
        asyncio.run(ys.status())
        assert asked == want


# -- the one revive ----------------------------------------------------------------------------------

def test_nothing_is_started_or_restarted_unless_the_policy_opts_in(monkeypatch, desktop_policy):
    commands = Commands(monkeypatch)
    for loaded in (False, True):
        _state(monkeypatch, _health(dt.INSTALLED_NOT_RUNNING), loaded)
        assert asyncio.run(ys.revive("test")) is False
    assert commands.ran == []


@pytest.mark.parametrize("loaded, verb", [(False, "--start-service"), (True, "--restart-service"),
                                         (None, "--restart-service")])
def test_opted_in_the_command_fits_launchds_state(monkeypatch, desktop_policy, loaded, verb, caplog):
    desktop_policy["yabai_auto_start"] = True
    commands = Commands(monkeypatch)
    _state(monkeypatch, _health(dt.INSTALLED_NOT_RUNNING), loaded)
    with caplog.at_level(logging.WARNING, logger=ys.__name__):
        assert asyncio.run(ys.revive("test")) is True
    assert commands.ran == [["/opt/homebrew/bin/yabai", verb]]
    assert any(verb in r.getMessage() and "desktop.yabai_auto_start" in r.getMessage() for r in caplog.records)


def test_a_running_or_absent_yabai_is_never_touched_and_the_backoff_holds(monkeypatch, desktop_policy):
    desktop_policy["yabai_auto_start"] = True
    monkeypatch.setenv("JARVIS_YABAI_RECOVER_BACKOFF_S", "3600")
    commands = Commands(monkeypatch)
    for state in (dt.RUNNING_HEALTHY, dt.NOT_INSTALLED):
        _state(monkeypatch, _health(state))
        assert asyncio.run(ys.revive("test")) is False
    assert commands.ran == []
    _state(monkeypatch, _health(dt.INSTALLED_NOT_RUNNING), False)
    assert asyncio.run(ys.revive("test")) is True
    assert asyncio.run(ys.revive("again")) is False                     # within the backoff
    assert len(commands.ran) == 1


def test_a_failed_or_unbounded_command_is_not_success(monkeypatch, desktop_policy, caplog):
    desktop_policy["yabai_auto_start"] = True
    monkeypatch.setenv("JARVIS_YABAI_RECOVER_BACKOFF_S", "1")
    _state(monkeypatch, _health(dt.INSTALLED_NOT_RUNNING), False)
    commands = Commands(monkeypatch, returncode=1, stderr="Could not find service")
    assert asyncio.run(ys.revive("test")) is False
    assert any("failed" in r.getMessage() for r in caplog.records)
    ys.reset_for_tests()
    desktop_policy["yabai_service_command_s"] = 0                       # no bound: nothing runs
    commands.ran.clear()
    assert asyncio.run(ys.revive("test")) is False and commands.ran == []


def test_desktop_truths_restart_is_the_one_revive(monkeypatch):
    asked = []

    async def revive(reason, **kw):
        asked.append(reason)
        return False
    monkeypatch.setattr(ys, "revive", revive)
    assert asyncio.run(REAL_RESTART()) is False and len(asked) == 1     # the conftest stands in for it elsewhere


# -- the one watch ----------------------------------------------------------------------------------

def test_each_state_is_said_once_and_every_subscriber_told_of_each_change(monkeypatch, caplog):
    state = {"now": _health(dt.INSTALLED_NOT_RUNNING)}

    async def yabai_health(*, fresh=False):
        return state["now"]

    async def service_loaded():
        return False
    monkeypatch.setattr(dt, "yabai_health", yabai_health)
    monkeypatch.setattr(ys, "service_loaded", service_loaded)
    told: List[str] = []

    async def go():
        watch = ys._Watch()
        watch.subscribers.append((lambda s: told.append(s.state), None))
        await watch.look()
        await watch.look()                                              # unchanged: neither said nor told
        state["now"] = _health(dt.RUNNING_HEALTHY)
        await watch.look()
        state["now"] = _health(dt.INSTALLED_NOT_RUNNING)
        await watch.look()                                              # not loaded again: told; said once each
    with caplog.at_level(logging.INFO, logger=ys.__name__):
        asyncio.run(go())
    assert told == [ys.NOT_LOADED, ys.RUNNING, ys.NOT_LOADED]
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    # Once per CHANGE into the state (twice here: it went away again), never
    # for a look that found it unchanged.
    assert len(warnings) == 2 and all("launchd has not loaded" in w.getMessage() for w in warnings)
    assert sum("yabai is running" in r.getMessage() for r in caplog.records) == 1


def test_a_yabai_running_at_boot_is_not_announced_and_an_absent_one_is_information(monkeypatch, caplog):
    for state, said in ((dt.RUNNING_HEALTHY, []), (dt.NOT_INSTALLED, [logging.INFO])):
        caplog.clear()
        _state(monkeypatch, _health(state))
        with caplog.at_level(logging.INFO, logger=ys.__name__):
            asyncio.run(ys._Watch().look())
        assert [r.levelno for r in caplog.records] == said


def test_the_watch_revives_on_a_change_only_when_the_policy_allows(monkeypatch, desktop_policy):
    _state(monkeypatch, _health(dt.INSTALLED_NOT_RUNNING), False)
    commands = Commands(monkeypatch)
    asyncio.run(ys._Watch().look())
    assert commands.ran == []
    desktop_policy["yabai_auto_start"] = True
    asyncio.run(ys._Watch().look())
    assert commands.ran == [["/opt/homebrew/bin/yabai", "--start-service"]]


def test_a_failing_subscriber_does_not_stop_the_others(monkeypatch):
    _state(monkeypatch, _health(dt.RUNNING_HEALTHY))
    told = []

    def broken(_status):
        raise RuntimeError("a part's own fault")
    watch = ys._Watch()
    watch.subscribers += [(broken, None), (lambda s: told.append(s.state), None)]
    asyncio.run(watch.look())
    assert told == [ys.RUNNING]


def test_yabai_coming_up_is_seen_through_the_kernel_without_polling(monkeypatch, sock_dir):
    """The watch follows the socket FILE (kqueue): yabai making its socket wakes it."""
    from backend.core import file_watch
    if not file_watch.available():
        pytest.skip("no kqueue on this host")
    sock = os.path.join(sock_dir, "yabai.socket")
    monkeypatch.setenv("JARVIS_YABAI_SOCKET", sock)
    monkeypatch.setenv("PATH", sock_dir)
    monkeypatch.setenv("JARVIS_YABAI_HEALTH_TTL_S", "0")
    _binary(sock_dir)
    dt.reset_for_tests()
    seen: List[str] = []

    async def go():
        up = asyncio.Event()

        def follow(status):
            seen.append(status.state)
            if status.available:
                up.set()
        assert (await ys.subscribe(follow)).state == ys.NOT_ANSWERING   # installed, launchd not asked here
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        await asyncio.sleep(0.05)                                        # the watch armed (a test's own pause)
        listener.bind(sock)
        listener.listen(1)
        try:
            await asyncio.wait_for(up.wait(), 5)
        finally:
            listener.close()
        ys.reset_for_tests()
    asyncio.run(go())
    assert seen[0] == ys.NOT_ANSWERING and seen[-1] == ys.RUNNING


def test_a_bound_method_is_one_subscriber_and_unsubscribes(monkeypatch):
    _state(monkeypatch, _health(dt.RUNNING_HEALTHY))

    class Part:
        def __init__(self):
            self.told = 0

        def follow(self, _status):
            self.told += 1
    part = Part()

    async def go():
        await ys.subscribe(part.follow)
        await ys.subscribe(part.follow)
        assert len(ys._WATCH.subscribers) == 1
        ys.unsubscribe(part.follow)
        assert ys._WATCH.subscribers == []
        ys.reset_for_tests()
    asyncio.run(go())


def test_a_subscriber_on_another_loop_is_told_on_its_own_loop(monkeypatch):
    _state(monkeypatch, _health(dt.RUNNING_HEALTHY))
    other = asyncio.new_event_loop()
    thread = threading.Thread(target=other.run_forever, daemon=True)
    thread.start()
    told = []
    done = threading.Event()

    async def follow(_status):
        told.append(asyncio.get_running_loop())
        done.set()
    try:
        asyncio.run(ys._tell(follow, ys.YabaiStatus(_health(dt.RUNNING_HEALTHY)), other))
        assert done.wait(5) and told == [other]
    finally:
        other.call_soon_threadsafe(other.stop)
        thread.join(5)
        other.close()
    # A loop that is gone is not told (and nothing raises).
    asyncio.run(ys._tell(follow, ys.YabaiStatus(_health(dt.RUNNING_HEALTHY)), other))


# -- the consumers ------------------------------------------------------------------------------------

def test_spatial_intelligence_monitors_while_yabai_answers_and_never_errors_without_it(monkeypatch, caplog):
    from backend.intelligence import yabai_spatial_intelligence as ysi

    si = ysi.YabaiSpatialIntelligence.__new__(ysi.YabaiSpatialIntelligence)
    si._monitoring_wanted = False
    si.is_monitoring = False
    calls: List[str] = []

    async def begin():
        calls.append("begin")
        si.is_monitoring = True

    async def halt():
        calls.append("halt")
        si.is_monitoring = False
    si._begin_monitoring = begin
    si._halt_monitoring = halt
    _state(monkeypatch, _health(dt.INSTALLED_NOT_RUNNING), False)

    async def go():
        with caplog.at_level(logging.INFO, logger=ysi.__name__):
            await si.start_monitoring()
        assert calls == [] and not [r for r in caplog.records if r.levelno >= logging.ERROR]
        await si._follow_yabai(ys.YabaiStatus(_health(dt.RUNNING_HEALTHY)))        # yabai started later
        await si._follow_yabai(ys.YabaiStatus(_health(dt.RUNNING_HEALTHY)))
        await si._follow_yabai(ys.YabaiStatus(_health(dt.INSTALLED_NOT_RUNNING)))  # and stopped
        await si.stop_monitoring()
        await si._follow_yabai(ys.YabaiStatus(_health(dt.RUNNING_HEALTHY)))        # not wanted any more
        ys.reset_for_tests()
    asyncio.run(go())
    assert calls == ["begin", "halt", "halt"]


def test_spatial_intelligence_reads_availability_now_and_an_installed_binary_is_not_an_answer(monkeypatch):
    from backend.intelligence import yabai_spatial_intelligence as ysi

    si = ysi.YabaiSpatialIntelligence.__new__(ysi.YabaiSpatialIntelligence)
    state = {"now": _health(dt.INSTALLED_NOT_RUNNING)}
    monkeypatch.setattr(dt, "yabai_health_sync", lambda **kw: state["now"])
    assert si.yabai_available is False
    state["now"] = _health(dt.RUNNING_HEALTHY)
    assert si.yabai_available is True


def test_the_ghost_display_is_not_waited_on_by_a_yabai_that_cannot_answer(monkeypatch):
    from backend.system import phantom_hardware_manager as phm
    from backend.vision import yabai_space_detector as ysd

    asked = []

    class Detector:
        def __getattr__(self, name):
            asked.append(name)
            raise AssertionError("yabai was polled although it cannot answer")
    monkeypatch.setattr(ysd, "get_yabai_detector", lambda: Detector())
    _state(monkeypatch, _health(dt.INSTALLED_NOT_RUNNING), False)
    manager = phm.PhantomHardwareManager.__new__(phm.PhantomHardwareManager)
    t0 = time.monotonic()
    assert asyncio.run(manager._wait_for_display_registration_async(max_wait_seconds=18.0)) is None
    assert time.monotonic() - t0 < 1.0 and asked == []


def test_the_space_detector_reads_and_never_starts(monkeypatch):
    from backend.vision import yabai_space_detector as ysd

    assert not hasattr(ysd, "_yabai_autostart") and not hasattr(ysd, "ensure_yabai_ready")
    monkeypatch.setattr(ysd.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("the detector started a window manager")))
    detector = ysd.YabaiSpaceDetector.__new__(ysd.YabaiSpaceDetector)
    detector._health = SimpleNamespace(yabai_path=None, is_running=False)
    monkeypatch.setattr(dt, "yabai_health_sync", lambda **kw: _health(dt.INSTALLED_NOT_RUNNING))
    assert detector._attempt_startup() is False and detector._health.yabai_path == "/opt/homebrew/bin/yabai"
    monkeypatch.setattr(dt, "yabai_health_sync", lambda **kw: _health(dt.RUNNING_HEALTHY))
    assert detector._attempt_startup() is True and detector._health.is_running is True


def test_an_empty_position_cache_is_not_rewritten_nor_warned_about(caplog):
    from backend.vision.situational_awareness import core_engine as ce

    cache = ce.AdaptiveCacheManager.__new__(ce.AdaptiveCacheManager)
    saved = []
    cache.position_cache = {}
    cache.metrics = {"invalidations": 0}
    cache._save_cache = lambda: saved.append(1)
    with caplog.at_level(logging.DEBUG, logger=ce.__name__):
        cache.invalidate_all("display_changed")
    assert saved == [] and not [r for r in caplog.records if r.levelno >= logging.INFO]
    cache.position_cache = {"a": 1, "b": 2}
    with caplog.at_level(logging.INFO, logger=ce.__name__):
        cache.invalidate_all("display_changed")
    assert saved == [1] and cache.metrics["invalidations"] == 2
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


# -- the system event monitor's warmup: what a reading is ---------------------------------------------

def _event_monitor(monkeypatch):
    from backend.macos_helper import system_event_monitor as sem

    monitor = sem.SystemEventMonitor()
    emitted: List[Any] = []

    async def emit(event):
        emitted.append(event)
    monkeypatch.setattr(monitor, "_emit_event", emit)

    async def no_process(*args, **kwargs):
        raise AssertionError(f"the monitor launched a process: {args}")
    monkeypatch.setattr(monitor, "_run_subprocess", no_process)
    return sem, monitor, emitted


@pytest.mark.parametrize("locked, changed, readable", [(False, False, True), (True, True, True), (None, None, False)])
def test_an_unchanged_unlocked_screen_is_a_reading_and_only_an_unreadable_one_fails(monkeypatch, locked,
                                                                                     changed, readable):
    import sys
    import types

    sem, monitor, _ = _event_monitor(monkeypatch)
    detector = types.ModuleType("voice_unlock.objc.server.screen_lock_detector")
    detector.is_screen_locked = lambda: locked                               # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "voice_unlock.objc.server.screen_lock_detector", detector)
    assert asyncio.run(monitor._update_screen_lock_status()) is changed
    monitor._is_screen_locked = False
    assert asyncio.run(monitor._read_screen_lock()) is readable


def test_without_a_detector_the_lock_is_unknown_not_the_screen_savers_answer(monkeypatch):
    import sys

    sem, monitor, _ = _event_monitor(monkeypatch)
    monkeypatch.setitem(sys.modules, "voice_unlock.objc.server.screen_lock_detector", None)   # ImportError
    assert asyncio.run(monitor._update_screen_lock_status()) is None                         # no osascript


def test_spaces_without_a_running_yabai_are_unknown_not_a_failed_warmup(monkeypatch):
    sem, monitor, _ = _event_monitor(monkeypatch)
    monitor._yabai_available = False
    assert asyncio.run(monitor._update_current_space()) is None

    async def ok():
        return True

    async def unknown():
        return None
    monkeypatch.setattr(monitor, "_update_running_apps", ok)
    monkeypatch.setattr(monitor, "_update_current_space", unknown)
    monkeypatch.setattr(monitor, "_read_screen_lock", ok)
    asyncio.run(monitor._capture_initial_state())                             # raises when every check fails

    async def failed():
        return False
    for name in ("_update_running_apps", "_update_current_space", "_read_screen_lock"):
        monkeypatch.setattr(monitor, name, failed)
    with pytest.raises(RuntimeError, match="screen_lock: returned unsuccessful result"):
        asyncio.run(monitor._capture_initial_state())


def test_a_space_question_goes_to_the_one_client_and_sleeping_screens_are_unknown(monkeypatch):
    sem, monitor, emitted = _event_monitor(monkeypatch)
    monitor._yabai_available = True
    answers = [dt.YabaiReply(dt.OK, {"index": 3}), dt.YabaiReply(dt.NO_ACTIVE_DISPLAY),
               dt.YabaiReply(dt.UNREACHABLE, error="refused")]
    asked = []

    async def ask(*args, **kwargs):
        asked.append(args)
        return answers.pop(0)
    monkeypatch.setattr(dt, "yabai_ask", ask)
    assert asyncio.run(monitor._update_current_space()) is True and monitor._current_space == 3
    assert asyncio.run(monitor._update_current_space()) is None
    assert asyncio.run(monitor._update_current_space()) is False
    assert asked == [("query", "--spaces", "--space")] * 3 and len(emitted) == 1


def test_running_apps_come_from_the_one_source_and_changes_become_events(monkeypatch):
    sem, monitor, emitted = _event_monitor(monkeypatch)
    now = [{"name": "TextEdit", "bundle_id": "com.apple.TextEdit", "is_frontmost": True},
           {"name": "Notes", "bundle_id": "com.apple.Notes", "is_frontmost": False}]
    monkeypatch.setattr(sem, "_regular_apps", lambda: list(now))
    assert asyncio.run(monitor._update_running_apps()) is True
    assert set(monitor._running_apps) == {"com.apple.TextEdit", "com.apple.Notes"}
    assert monitor._frontmost_app == "com.apple.TextEdit"
    first = len(emitted)
    now.pop()                                                                # Notes quit
    assert asyncio.run(monitor._update_running_apps()) is True
    assert set(monitor._running_apps) == {"com.apple.TextEdit"} and len(emitted) == first + 1
    monkeypatch.setattr(sem, "_regular_apps", lambda: (_ for _ in ()).throw(RuntimeError("LaunchServices")))
    assert asyncio.run(monitor._update_running_apps()) is False


def test_the_monitor_follows_yabais_status_instead_of_asking_a_binary(monkeypatch):
    sem, monitor, _ = _event_monitor(monkeypatch)
    monkeypatch.setenv("JARVIS_SPACE_BACKEND", "yabai")
    _state(monkeypatch, _health(dt.RUNNING_HEALTHY))

    async def go():
        await monitor._check_yabai()
        assert monitor._yabai_available is True
        monitor._on_yabai_status(ys.YabaiStatus(_health(dt.INSTALLED_NOT_RUNNING), loaded=False))
        assert monitor._yabai_available is False
        ys.reset_for_tests()
    asyncio.run(go())


# -- UAE: a yabai not answering at boot is wired, and monitored when it answers ------------------------

@pytest.mark.parametrize("state, wired", [(dt.INSTALLED_NOT_RUNNING, True), (dt.RUNNING_HEALTHY, True),
                                          (dt.NOT_INSTALLED, False)])
def test_uae_wires_an_installed_yabai_whether_or_not_it_answers_at_boot(monkeypatch, state, wired):
    uae_integration = pytest.importorskip("intelligence.uae_integration")
    monkeypatch.setenv("JARVIS_SPACE_BACKEND", "yabai")
    _state(monkeypatch, _health(state), False)
    made: Dict[str, Any] = {}

    class SI:
        yabai_available = state == dt.RUNNING_HEALTHY

        async def start_monitoring(self):
            made["monitoring"] = True
    si = SI()

    async def get_yabai_intelligence(**kw):
        return si

    async def get_pattern_learner(**kw):
        made["learner"] = True
        return "learner"

    async def initialize_bridge(**kw):
        made["bridge"] = kw.get("yabai_intelligence")
        return "bridge"

    class UAE:
        context_layer = None

        async def start(self):
            pass
    monkeypatch.setattr(uae_integration, "get_yabai_intelligence", get_yabai_intelligence)
    monkeypatch.setattr(uae_integration, "get_pattern_learner", get_pattern_learner)
    monkeypatch.setattr(uae_integration, "initialize_bridge", initialize_bridge)
    monkeypatch.setattr(uae_integration, "get_sai_engine", lambda **kw: "sai")
    monkeypatch.setattr(uae_integration, "get_uae_engine", lambda **kw: UAE())
    for name in ("_uae_instance", "_yabai_instance", "_pattern_learner_instance", "_bridge_instance"):
        monkeypatch.setattr(uae_integration, name, None)
    monkeypatch.setattr(uae_integration, "_uae_initialized", False)
    asyncio.run(uae_integration.initialize_uae(enable_proactive_intelligence=False, enable_chain_of_thought=False,
                                               enable_unified_orchestrator=False))
    if wired:
        assert made == {"learner": True, "bridge": si, "monitoring": True}   # monitoring: now, or when it answers
    else:
        assert made == {}


def test_a_yabai_that_starts_while_the_watch_is_being_armed_is_not_missed(monkeypatch):
    """No event covers the moment between the first look and the kernel watch
    being armed: the watch looks once more after arming."""
    from backend.core import file_watch

    state = {"now": _health(dt.INSTALLED_NOT_RUNNING)}

    async def yabai_health(*, fresh=False):
        return state["now"]

    async def service_loaded():
        return False
    monkeypatch.setattr(dt, "yabai_health", yabai_health)
    monkeypatch.setattr(ys, "service_loaded", service_loaded)
    read_end, write_end = os.pipe()                                      # a descriptor that never fires

    class Arming:
        def __init__(self, paths):
            state["now"] = _health(dt.RUNNING_HEALTHY)                   # yabai came up just now

        def fileno(self):
            return read_end

        def drain(self):
            return False

        def close(self):
            pass
    monkeypatch.setattr(file_watch, "available", lambda: True)
    monkeypatch.setattr(file_watch, "FileWatch", Arming)
    told: List[str] = []

    async def go():
        watch = ys._Watch()
        watch.subscribers.append((lambda s: told.append(s.state), None))
        task = asyncio.ensure_future(watch.follow())
        for _ in range(200):
            if ys.RUNNING in told:
                break
            await asyncio.sleep(0.01)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
    try:
        asyncio.run(go())
    finally:
        os.close(read_end)
        os.close(write_end)
    assert told == [ys.NOT_LOADED, ys.RUNNING]


def test_one_unknown_reading_is_neither_a_failure_nor_a_partial_warmup(monkeypatch, caplog):
    sem, monitor, _ = _event_monitor(monkeypatch)

    async def ok():
        return True

    async def unknown():
        return None
    monkeypatch.setattr(monitor, "_update_running_apps", ok)
    monkeypatch.setattr(monitor, "_update_current_space", unknown)
    monkeypatch.setattr(monitor, "_read_screen_lock", ok)
    with caplog.at_level(logging.DEBUG, logger=sem.logger.name):
        asyncio.run(monitor._capture_initial_state())
    assert not [r for r in caplog.records if "partial" in r.getMessage() or "unsuccessful" in r.getMessage()]
