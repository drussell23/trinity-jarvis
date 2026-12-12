"""JARVIS's display leaves with JARVIS -- and is not in use until that is certain.

2026-11-18 12:52: the kernel ended without a teardown (its log stops
mid-run) with the ghost display attached. Nothing detached it; it stayed,
unseen, along the whole left edge of the user's screen, and the pointer slid
onto it: "the cursor vanished and i couldn't find it at all". Even an orderly
shutdown never detached it -- the reconciler's own notes say a shutdown "is
meant to".

2026-11-21, measured live: two ways the fix for that still left the display
attached with nothing to take it away.

* A release that came while the holder was still starting ended it with
  SIGTERM's default action (exit -15): its command never ran. The holder now
  SAYS when it is armed, and nobody counts on it, or signals it, before.
* ``ensure`` answered True for a display that was defined and DETACHED, and
  the reconciler attached one with a command of its own that held nothing.
  There is one way the display is attached now: held first, then listed by
  macOS, then clear of the user's screens -- or detached again, with why.
"""
from __future__ import annotations

import asyncio
import inspect
import os
import select
import signal
import subprocess
import sys
import time
import types
from pathlib import Path
from typing import Any, List, Optional, Tuple

import pytest

from backend.core import last_act, owned_process
from backend.core.owned_process import bound_to

ROOT = Path(__file__).resolve().parents[2]
CLI = "/opt/bd/betterdisplaycli"
#: The user's screen, and JARVIS's display beside it (a whole shared edge)
#: and at its corner (none).
USER = (0, 0, 1440, 900)
BESIDE, AT_CORNER = (1440, 0, 1920, 1080), (1440, 900, 1920, 1080)


def _wait_for(path: Path, budget_s: float = 20.0) -> str:
    deadline = time.monotonic() + budget_s
    while time.monotonic() < deadline:
        if path.exists() and path.read_text():
            return path.read_text()
        time.sleep(0.05)
    return path.read_text() if path.exists() else ""


def _held(tmp_path: Path, script: str, *, parent: Optional[int] = None, env: Optional[dict] = None) -> Any:
    """A last act holding ``sh -c <script>``, started as the kernel starts
    one: handed the pipe it says "armed" on."""
    held_env = bound_to(env, parent=parent) if parent is not None else dict(env or os.environ)
    if parent is None:
        held_env.pop("JARVIS_PARENT_PID", None)
    read_fd, write_fd = owned_process.readiness_pipe()
    try:
        proc = subprocess.Popen(last_act.command(["/bin/sh", "-c", script], ready_fd=write_fd), env=held_env,
                                stdin=subprocess.DEVNULL, stderr=open(tmp_path / "last-act.log", "ab"),
                                start_new_session=True, pass_fds=(write_fd,))
    finally:
        os.close(write_fd)
    proc.ready_fd = read_fd
    return proc


def _armed(proc: Any, budget_s: float = 60.0) -> None:
    """Wait for the holder's own word that it can hear -- the evidence, not
    a moment of running. (Until its handlers are set a signal ends it
    unheard.)"""
    readable, _, _ = select.select([proc.ready_fd], [], [], budget_s)
    said = os.read(proc.ready_fd, 16) if readable else b""
    os.close(proc.ready_fd)
    assert said == last_act.READY_WORD, f"the holder never said it was armed (read {said!r})"


# -- the last act ----------------------------------------------------------------------------------

def test_the_command_runs_when_it_is_told_to_stop_and_its_code_is_the_exit_code(tmp_path):
    out = tmp_path / "ran"
    proc = _held(tmp_path, f"echo detached > {out}; exit 0")
    _armed(proc)
    assert proc.poll() is None and not out.exists()          # held, not run
    proc.send_signal(signal.SIGTERM)                          # the moment it says so, it can be told
    assert proc.wait(timeout=20) == 0 and _wait_for(out).strip() == "detached"

    failing = _held(tmp_path, "exit 7")
    _armed(failing)
    failing.send_signal(signal.SIGHUP)                        # a terminal closing is a stop too
    assert failing.wait(timeout=20) == 7


def test_the_command_runs_when_the_owner_dies_without_a_teardown(tmp_path):
    out = tmp_path / "ran"
    owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    try:
        proc = _held(tmp_path, f"echo detached > {out}", parent=owner.pid)
        _armed(proc)
        assert proc.poll() is None and not out.exists()
        owner.kill()                                          # SIGKILL: no teardown runs
        owner.wait()
        assert proc.wait(timeout=30) == 0 and _wait_for(out).strip() == "detached"
    finally:
        if owner.poll() is None:
            owner.kill()


def test_an_owner_that_died_while_the_holder_was_starting_is_still_answered(tmp_path):
    """The owner is gone before the holder has armed anything: the watch
    finds that when it arms, and the command runs."""
    out = tmp_path / "ran"
    owner = subprocess.Popen([sys.executable, "-c", "pass"])
    owner.wait()                                              # gone before the holder exists
    proc = _held(tmp_path, f"echo detached > {out}", parent=owner.pid)
    assert proc.wait(timeout=60) == 0 and _wait_for(out).strip() == "detached"
    os.close(proc.ready_fd)


def test_once_begun_the_command_is_not_interrupted_by_a_second_signal(tmp_path):
    out = tmp_path / "ran"
    proc = _held(tmp_path, f"sleep 1.5; echo detached > {out}")
    _armed(proc)
    proc.send_signal(signal.SIGTERM)
    time.sleep(0.5)
    proc.send_signal(signal.SIGTERM)                          # the owner's group, a terminal closing
    proc.send_signal(signal.SIGINT)
    assert proc.wait(timeout=20) == 0 and _wait_for(out).strip() == "detached"


def test_a_command_that_overruns_is_ended_with_everything_it_started(tmp_path):
    pid_file = tmp_path / "grandchild"
    env = dict(os.environ, JARVIS_LAST_ACT_TIMEOUT_S="1")
    proc = _held(tmp_path, f"sleep 300 & echo $! > {pid_file}; wait", env=env)
    _armed(proc)
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=20) == last_act.OVERRAN
    grandchild = int(_wait_for(pid_file).strip())
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            os.kill(grandchild, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        os.kill(grandchild, signal.SIGKILL)
        pytest.fail("what the command started outlived it")


def test_a_command_that_cannot_be_started_is_said_not_raised(tmp_path, capsys):
    assert last_act.act([str(tmp_path / "no-such-program")], 1.0) == last_act.NOT_STARTED
    assert "could not be started" in capsys.readouterr().err
    assert last_act.main([]) == 2 and last_act.main(["--"]) == 2
    assert last_act.main(["--ready-fd"]) == 2 and last_act.main(["--ready-fd", "soon", "--", "/bin/echo"]) == 2


def test_the_command_always_has_less_time_than_the_watch_gives_the_process(monkeypatch):
    monkeypatch.setenv("JARVIS_LAST_ACT_TIMEOUT_S", "30")
    assert last_act.timeout_s() == 30
    assert last_act.timeout_s(types.SimpleNamespace(grace_s=10.0)) < 10.0     # the watch ends the process at 10
    monkeypatch.setenv("JARVIS_LAST_ACT_TIMEOUT_S", "2")
    assert last_act.timeout_s(types.SimpleNamespace(grace_s=10.0)) == 2
    monkeypatch.setenv("JARVIS_LAST_ACT_TIMEOUT_S", "soon")
    assert last_act.timeout_s() > 0


# -- armed is said, not assumed --------------------------------------------------------------------

def test_the_holder_says_it_is_armed_only_once_it_can_hear():
    """The word is written after the handlers are set and the watch is armed:
    whoever reads it may signal at once."""
    run = inspect.getsource(last_act.run)
    assert run.index("signal.signal(sig, stop)") < run.index("arm_watch()") < run.index("_say_armed(ready_fd)")
    assert last_act.READY_WORD == owned_process.READY_WORD
    assert last_act.command(["/bin/echo", "x"], ready_fd=7)[-5:] == ["--ready-fd", "7", "--", "/bin/echo", "x"]
    assert "--ready-fd" not in last_act.command(["/bin/echo"])


def test_the_owner_hears_the_word_or_the_end_of_the_pipe_and_never_waits_on_silence():
    async def asked(prepare: Any, budget_s: float = 5.0) -> Tuple[bool, float, int]:
        read_fd, write_fd = owned_process.readiness_pipe()
        prepare(write_fd)
        started = time.monotonic()
        try:
            return await owned_process.announced(read_fd, budget_s), time.monotonic() - started, read_fd
        finally:
            try:
                os.close(write_fd)
            except OSError:
                pass

    def says(fd: int) -> None:
        os.write(fd, owned_process.READY_WORD)

    def dies(fd: int) -> None:
        os.close(fd)                                          # ended (or never armed): end of file, no word

    heard, _, fd = asyncio.run(asked(says))
    assert heard is True
    with pytest.raises(OSError):
        os.fstat(fd)                                          # asked once: the descriptor is closed
    heard, took, _ = asyncio.run(asked(dies))
    assert heard is False and took < 2.0                      # known at once, not after the budget
    heard, took, _ = asyncio.run(asked(lambda fd: None, budget_s=0.3))
    assert heard is False and 0.25 <= took < 2.0              # silence is bounded


# -- the manager: held ----------------------------------------------------------------------------

class _Holder:
    """The held process, as the manager sees it. *arms*: True -- it says it
    is armed; False -- it ends without a word; None -- it has said nothing
    yet (:meth:`arm` later)."""

    def __init__(self, *, code_when_told: Optional[int] = 0, arms: Optional[bool] = True,
                 on_told: Any = None) -> None:
        self.pid, self.code, self.signals, self.killed = 4242, None, [], False
        self._code_when_told, self._on_told = code_when_told, on_told
        self.ready_fd, self._say = owned_process.readiness_pipe()
        if arms:
            self.arm()
        elif arms is False:
            os.close(self._say)
            self._say = None

    def arm(self) -> None:
        os.write(self._say, owned_process.READY_WORD)
        os.close(self._say)
        self._say = None

    def poll(self) -> Optional[int]:
        return self.code

    def send_signal(self, sig: int) -> None:
        self.signals.append(sig)
        self.code = self._code_when_told
        if self.code == 0 and self._on_told is not None:
            self._on_told()

    def kill(self) -> None:
        self.killed, self.code = True, -9
        if self._say is not None:
            os.close(self._say)
            self._say = None


def _manager(monkeypatch: Any, *, selector: str = "-tagID=7", cli: Optional[str] = CLI, listed: bool = True,
             **holder: Any) -> Any:
    """A manager of the test's own, and the Mac it acts on: ``listed`` (does
    macOS list the ghost display), ``frames`` (where it stands, reading by
    reading -- the last one stands), ``user`` (the user's screen), ``sent``
    (every BetterDisplay command), ``started`` (every holder)."""
    from backend.system import phantom_hardware_manager as phm

    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_LEAVES_WITH_JARVIS", "true")
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_READY_S", "0.4")
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_HOLDER_READY_S", "0.4")
    # The class hands out ONE instance per process: a manager of the test's
    # own, so nothing set here is found by the next test.
    manager = object.__new__(phm.PhantomHardwareManager)
    manager._cached_cli_path = cli
    manager.ghost_display_name, manager.preferred_resolution = "JARVIS_GHOST", "1920x1080"
    manager._ghost_display_info = types.SimpleNamespace(is_active=listed, screen=None, display_id=None)
    manager._stats = {"disconnects": 0, "reconnects": 0}
    manager.started, manager.sent, manager.modes = [], [], []
    manager.selector, manager.listed, manager.user, manager.frames = selector, listed, USER, [AT_CORNER]
    manager.cli_works, manager.lists_when_connected, manager.holder = True, True, holder

    def spawn(argv: List[str]) -> Any:
        made = _Holder(on_told=lambda: setattr(manager, "listed", False), **manager.holder)
        manager.started.append((argv, made))
        return made
    manager._spawn_holder = spawn

    async def named(**_kw: Any) -> str:
        return manager.selector

    async def run(*argv: str, timeout: float) -> Any:
        manager.sent.append(argv[-1])
        if manager.cli_works:
            manager.listed = manager.lists_when_connected if argv[-1] == "-connected=on" else False
        return types.SimpleNamespace(returncode=0 if manager.cli_works else 1, stdout=b"", stderr=b"")

    async def live() -> Optional[bool]:
        return manager.listed

    async def reading() -> Any:
        if not manager.listed:
            return None
        frame = manager.frames.pop(0) if len(manager.frames) > 1 else manager.frames[0]
        return 5, frame, (manager.user,)

    async def mode(cli_path: Any = None) -> bool:
        manager.modes.append("configured")
        return True

    async def resolution(want: str) -> bool:
        manager.modes.append(want)
        return want != "never-shown"
    manager._ghost_selector, manager._exec, manager._ghost_live = named, run, live
    manager._attached_reading, manager._active_frames = reading, lambda: {1: manager.user}
    manager.apply_display_mode_async, manager.set_resolution_async = mode, resolution
    return manager


def test_an_attached_display_is_held_once_by_the_command_that_detaches_it(monkeypatch):
    manager = _manager(monkeypatch)

    async def twice() -> List[bool]:
        return [await manager._hold_for_owner(), await manager._hold_for_owner()]   # found attached again
    assert asyncio.run(twice()) == [True, True]
    assert [argv for argv, _ in manager.started] == [[CLI, "set", "-tagID=7", "-connected=off"]]


def test_a_holder_that_never_says_it_is_armed_holds_nothing(monkeypatch):
    """It ended while starting, or it is still starting past its time: a
    process that cannot hear will not detach anything."""
    for arms in (False, None):
        manager = _manager(monkeypatch, arms=arms)
        assert asyncio.run(manager._hold_for_owner()) is False
        (_, holder), = manager.started
        assert holder.killed and holder.signals == [] and manager._holder is None    # ended, never told
        assert "did not say it was armed" in manager._unheld
        manager.holder = {}                                   # the next one can hear: a new holder is started
        assert asyncio.run(manager._hold_for_owner()) is True and len(manager.started) == 2


def test_a_screen_recreated_under_a_new_tag_gets_a_new_holder_and_the_old_one_never_acts(monkeypatch):
    manager = _manager(monkeypatch)

    async def renamed() -> None:
        await manager._hold_for_owner()
        manager.selector = "-tagID=9"
        await manager._hold_for_owner()
    asyncio.run(renamed())
    (_, old), (argv, _new) = manager.started
    assert old.killed and old.signals == [] and argv[2] == "-tagID=9"


def test_a_display_that_cannot_be_named_is_not_held_and_a_switch_set_off_needs_no_holder(monkeypatch):
    for manager in (_manager(monkeypatch, selector=""), _manager(monkeypatch, cli=None)):
        assert asyncio.run(manager._hold_for_owner()) is False and manager.started == []
        assert "cannot be named" in manager._unheld
    manager = _manager(monkeypatch)
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_LEAVES_WITH_JARVIS", "off")
    assert asyncio.run(manager._hold_for_owner()) is True and manager.started == []   # the operator's choice


# -- the manager: attached the one way ------------------------------------------------------------

def test_the_holder_is_armed_before_the_display_is_attached(monkeypatch):
    """The net before the trapeze: there is no moment at which the display is
    attached and nothing would detach it."""
    manager = _manager(monkeypatch, listed=False)
    order: List[str] = []
    hold, run = manager._hold_for_owner, manager._exec

    async def held() -> bool:
        ok = await hold()
        order.append("armed" if ok else "unarmed")
        return ok

    async def sent(*argv: str, timeout: float) -> Any:
        order.append(argv[-1])
        return await run(*argv, timeout=timeout)
    manager._hold_for_owner, manager._exec = held, sent
    attached = asyncio.run(manager._attach_async(CLI))
    assert attached.ok and attached.why is None and attached.mode_ok
    assert order == ["armed", "-connected=on"]
    assert manager._attached_id == 5 and manager._ghost_display_info.is_active is True
    assert manager._ghost_display_info.display_id == 5 and manager.modes == ["configured"]


def test_a_display_nothing_would_detach_is_not_attached_and_one_found_attached_is_detached(monkeypatch):
    manager = _manager(monkeypatch, listed=False, arms=False)
    attached = asyncio.run(manager._attach_async(CLI))
    assert not attached.ok and "did not say it was armed" in attached.why and manager.sent == []
    # BetterDisplay restored it at login and the holder cannot be armed: it does not stay.
    restored = _manager(monkeypatch, listed=True, arms=False)
    attached = asyncio.run(restored._attach_async(CLI))
    assert not attached.ok and restored.sent == ["-connected=off"] and restored.listed is False


def test_a_display_already_listed_is_not_connected_again(monkeypatch):
    manager = _manager(monkeypatch, listed=True)
    assert asyncio.run(manager._attach_async(CLI)).ok and manager.sent == [] and len(manager.started) == 1


def test_a_display_macos_never_lists_is_disconnected_again_and_said(monkeypatch):
    manager = _manager(monkeypatch, listed=False)
    manager.lists_when_connected = False                      # BetterDisplay says done; macOS shows nothing
    attached = asyncio.run(manager._attach_async(CLI))
    assert not attached.ok and "did not list it as an active display" in attached.why
    assert manager.sent == ["-connected=on", "-connected=off"]

    refused = _manager(monkeypatch, listed=False)
    refused.cli_works = False
    attached = asyncio.run(refused._attach_async(CLI))
    assert not attached.ok and "BetterDisplay did not connect it" in attached.why


def test_a_display_on_the_users_border_is_ready_only_once_it_stands_clear(monkeypatch):
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_KEEP_APART", "true")
    manager = _manager(monkeypatch, listed=False)
    manager.frames = [BESIDE, BESIDE, AT_CORNER]              # the keeper moves it; macOS then reports the corner
    assert asyncio.run(manager._attach_async(CLI)).ok and manager.sent == ["-connected=on"]


def test_a_display_macos_keeps_on_the_border_is_detached_and_not_tried_again_until_the_screens_change(monkeypatch):
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_KEEP_APART", "true")
    manager = _manager(monkeypatch, listed=False)
    manager.frames = [BESIDE]
    attached = asyncio.run(manager._attach_async(CLI))
    assert not attached.ok and "shared a border" in attached.why and "detached again" in attached.why
    assert manager.sent == ["-connected=on", "-connected=off"] and manager.listed is False
    # The same screens: asked again (the health monitor's recovery), nothing is attached -- no flicker.
    again = asyncio.run(manager._attach_async(CLI))
    assert not again.ok and "wherever it was asked to stand" in again.why
    assert manager.sent == ["-connected=on", "-connected=off"]
    # The user's screens changed: a corner may hold now.
    manager.user, manager.frames = (0, 0, 2560, 1440), [(2560, 1440, 1920, 1080)]
    manager._active_frames = lambda: {1: manager.user}
    assert asyncio.run(manager._attach_async(CLI)).ok and manager._refused_for is None
    # With the keeping-apart switched off (the operator's choice) a border is not judged.
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_KEEP_APART", "false")
    beside = _manager(monkeypatch, listed=False)
    beside.frames = [BESIDE]
    assert asyncio.run(beside._attach_async(CLI)).ok


def test_reconnecting_is_the_same_attach_in_the_resolution_asked_for(monkeypatch):
    manager = _manager(monkeypatch, listed=False)
    assert asyncio.run(manager.reconnect_async("1024x576")) is True
    assert manager.modes == ["1024x576"] and manager._stats["reconnects"] == 1 and len(manager.started) == 1
    unseen = _manager(monkeypatch, listed=False)
    assert asyncio.run(unseen.reconnect_async("never-shown")) is False    # attached; macOS never showed the mode
    assert unseen._stats["reconnects"] == 1
    unheld = _manager(monkeypatch, listed=False, arms=False)
    assert asyncio.run(unheld.reconnect_async()) is False and unheld.sent == [] and unheld._stats["reconnects"] == 0


def test_there_is_one_place_the_display_is_connected(monkeypatch):
    from backend.system import ghost_display_reconciler as gdr
    from backend.system import phantom_hardware_manager as phm

    source = inspect.getsource(phm.PhantomHardwareManager)
    assert source.count("_set_connected_async(cli, True)") == 1
    assert "_set_connected_async(cli, True)" in inspect.getsource(phm.PhantomHardwareManager._attach_async)
    assert "_set_connected_async(self._cached_cli_path, True)" not in source
    assert "attach=self._attach_measured" in inspect.getsource(phm.PhantomHardwareManager._get_reconciler)

    # The reconciler attaches through the manager, with no command of its own.
    sent: List[Tuple[str, ...]] = []
    asked: List[Any] = []

    async def cli(*args: str) -> Tuple[int, str]:
        sent.append(args)
        return 0, ""

    async def attach(display: Any) -> bool:
        asked.append(display.tag_id)
        return True
    display = gdr.GhostDisplay(tag_id="153", name="JARVIS GHOST", connected=False)
    assert asyncio.run(gdr.GhostDisplayReconciler("JARVIS_GHOST", run_cli=cli, attach=attach)._reconnect(display))
    assert asked == ["153"] and sent == [] and display.connected is True

    manager = _manager(monkeypatch, listed=False)
    assert asyncio.run(manager._attach_measured(display)) is True
    assert manager.sent == ["-connected=on"] and manager._attached_id == 5


def test_ensure_attaches_a_display_that_exists_detached_and_says_why_when_it_cannot(monkeypatch):
    """2026-11-21: ``ensure`` answered True for a display that was defined
    and detached -- and the health monitor's recovery "succeeded" on it."""
    from backend.system import phantom_hardware_manager as phm

    manager = _manager(monkeypatch, listed=False)
    found = phm.VirtualDisplayInfo(name="JARVIS_GHOST", is_active=False, is_jarvis_ghost=True)

    async def probe() -> Any:
        return found

    async def path() -> str:
        return CLI
    manager._probe_existing_ghost, manager._discover_cli_path_async = probe, path
    manager._ensure_inflight = None
    assert asyncio.run(manager.ensure_ghost_display_exists_async(wait_for_registration=False)) == (True, None)
    assert manager.sent == ["-connected=on"] and found.is_active is True and len(manager.started) == 1

    unheld = _manager(monkeypatch, listed=False, arms=False)
    unheld._probe_existing_ghost, unheld._discover_cli_path_async, unheld._ensure_inflight = probe, path, None
    ok, why = asyncio.run(unheld.ensure_ghost_display_exists_async(wait_for_registration=False))
    assert ok is False and "was not attached" in why and unheld.sent == []


def test_a_display_just_created_is_attached_the_same_way(monkeypatch):
    from backend.system import phantom_hardware_manager as phm

    impl = inspect.getsource(phm.PhantomHardwareManager._ensure_ghost_display_exists_impl)
    assert impl.index("_create_virtual_display_async(cli_path)") < impl.index("self._attach_async(cli_path)")
    create = inspect.getsource(phm.PhantomHardwareManager._create_virtual_display_async)
    assert "connected" not in create and "apply_display_mode_async" not in create      # it only defines the screen
    assert "self._attach_async(" in inspect.getsource(phm.PhantomHardwareManager._settle_existing)


# -- the manager: released ------------------------------------------------------------------------

def test_stopping_tells_the_holder_and_waits_for_macos_to_drop_the_display(monkeypatch):
    manager = _manager(monkeypatch)

    async def stopped() -> Tuple[Any, Any]:
        await manager._hold_for_owner()
        return await manager.release_async(grace_s=1.0), await manager.release_async(grace_s=1.0)
    first, second = asyncio.run(stopped())
    holder = manager.started[0][1]
    assert first is True and holder.signals == [signal.SIGTERM] and not holder.killed
    assert manager.sent == []                                 # the holder did it: nothing was sent from here
    assert manager._ghost_display_info.is_active is False and manager._stats["disconnects"] == 1
    assert second is None                                     # nothing holds it now


def test_a_release_that_comes_while_the_holder_is_starting_waits_for_its_word(monkeypatch):
    """2026-11-21: told before it could hear, the holder ended with SIGTERM's
    default action and the display stayed attached."""
    manager = _manager(monkeypatch, arms=None)
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_HOLDER_READY_S", "30")

    async def released_while_starting() -> Any:
        holding = asyncio.ensure_future(manager._hold_for_owner())
        while not manager.started:
            await asyncio.sleep(0)
        holder = manager.started[0][1]
        releasing = asyncio.ensure_future(manager.release_async(grace_s=10.0))
        for _ in range(20):
            await asyncio.sleep(0.01)
        assert holder.signals == [] and not holder.killed      # not told while it cannot hear
        holder.arm()
        return await releasing, await holding
    released, _held_ = asyncio.run(released_while_starting())
    holder = manager.started[0][1]
    assert released is True and holder.signals == [signal.SIGTERM] and not holder.killed and manager.listed is False


def test_a_holder_that_cannot_do_it_is_not_counted_on(monkeypatch):
    """It never armed, it is already gone, or its command failed: the same
    command is sent from here, and macOS dropping the display is the proof."""
    never = _manager(monkeypatch, arms=None)

    async def never_armed() -> Any:
        asyncio.ensure_future(never._hold_for_owner())
        while not never.started:
            await asyncio.sleep(0)
        return await never.release_async(grace_s=0.3)
    assert asyncio.run(never_armed()) is True
    holder = never.started[0][1]
    assert holder.killed and holder.signals == [] and never.sent == ["-connected=off"] and never.listed is False

    for fate in ("gone", "failed"):
        manager = _manager(monkeypatch, **({"code_when_told": 1} if fate == "failed" else {}))

        async def released() -> Any:
            await manager._hold_for_owner()
            if fate == "gone":
                manager.started[0][1].code = -9                # ended by something else, its act not run
            return await manager.release_async(grace_s=1.0)
        assert asyncio.run(released()) is True, fate
        assert manager.sent == ["-connected=off"] and manager.listed is False


def test_a_detach_that_failed_or_is_still_running_is_said_as_what_it_is(monkeypatch, caplog):
    manager = _manager(monkeypatch, code_when_told=1)
    manager.cli_works = False                                 # the holder's command failed, and so does ours

    async def released(which: Any, grace_s: float) -> Any:
        await which._hold_for_owner()
        return await which.release_async(grace_s=grace_s)
    with caplog.at_level("WARNING"):
        assert asyncio.run(released(manager, 1.0)) is False
    assert "was not detached" in caplog.text and manager._ghost_display_info.is_active is True

    # BetterDisplay said done and macOS still lists the display: not "detached".
    stuck = _manager(monkeypatch)
    stuck._spawn_holder = lambda argv: _Holder()              # ends with 0 and the display stays listed
    caplog.clear()
    with caplog.at_level("WARNING"):
        assert asyncio.run(released(stuck, 0.3)) is False
    assert "macOS still lists it" in caplog.text and stuck._ghost_display_info.is_active is True

    slow = _manager(monkeypatch, code_when_told=None)         # still detaching past the grace
    assert asyncio.run(released(slow, 0.2)) is None and not slow.started[0][1].killed


def test_nothing_attaches_the_display_once_jarvis_is_stopping(monkeypatch):
    manager = _manager(monkeypatch)

    async def stopped_then_asked() -> Any:
        await manager._hold_for_owner()
        await manager.release_async(grace_s=1.0)
        return await manager._attach_async(CLI)
    attached = asyncio.run(stopped_then_asked())
    assert not attached.ok and "stopping" in attached.why and manager.sent == [] and len(manager.started) == 1


def test_disconnecting_waits_for_macos_to_drop_the_display(monkeypatch):
    manager = _manager(monkeypatch)
    assert asyncio.run(manager.disconnect_async()) is True and manager._stats["disconnects"] == 1
    stuck = _manager(monkeypatch)

    async def run(*argv: str, timeout: float) -> Any:        # BetterDisplay says done; macOS keeps listing it
        return types.SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
    stuck._exec = run
    assert asyncio.run(stuck.disconnect_async()) is False and stuck._stats["disconnects"] == 0


def test_a_shutdown_releases_only_a_manager_that_exists(monkeypatch):
    from backend.system import phantom_hardware_manager as phm

    monkeypatch.setattr(phm, "_phantom_manager_instance", None)
    assert asyncio.run(phm.release_ghost_display()) is None
    assert phm._phantom_manager_instance is None                             # a shutdown makes no manager
    manager = _manager(monkeypatch)
    monkeypatch.setattr(phm, "_phantom_manager_instance", manager)

    async def stopped() -> Any:
        await manager._hold_for_owner()
        return await phm.release_ghost_display(grace_s=1.0)
    assert asyncio.run(stopped()) is True


# -- the real holder ------------------------------------------------------------------------------

def test_the_holder_is_started_bound_to_this_process_with_its_output_kept_and_a_pipe_to_say_armed_on(
        monkeypatch, tmp_path):
    from backend.core.ouroboros.cli import audio_daemon_reflex
    from backend.system import phantom_hardware_manager as phm

    seen: dict = {}

    def spawn(argv: List[str], *, cwd: Any = None, env: Any = None, log: Any = None, pass_fds: Any = ()) -> Any:
        seen.update(argv=argv, env=env, log=log, pass_fds=tuple(pass_fds))
        os.fstat(pass_fds[0])                                 # open while the child is made
        return types.SimpleNamespace(pid=1)
    monkeypatch.setattr(audio_daemon_reflex, "spawn_detached", spawn)
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path))
    held = [CLI, "set", "-tagID=7", "-connected=off"]
    proc = phm.PhantomHardwareManager._start_holder(held)
    (handed,) = seen["pass_fds"]
    assert seen["argv"] == last_act.command(held, ready_fd=handed)
    assert seen["env"]["JARVIS_PARENT_PID"] == str(os.getpid())
    assert Path(seen["log"]) == tmp_path / "ghost-display-leave.log"
    with pytest.raises(OSError):
        os.fstat(handed)                                      # this process keeps no copy: the child's is the only one
    # ...so a holder that is gone is end of file on the other end, at once.
    assert asyncio.run(owned_process.announced(proc.ready_fd, 5.0)) is False

    monkeypatch.setattr(audio_daemon_reflex, "spawn_detached", lambda *a, **k: None)
    assert phm.PhantomHardwareManager._start_holder(held) is None


def test_a_real_holder_released_the_moment_it_is_started_still_runs_its_command(monkeypatch, tmp_path):
    """The live failure, end to end, with a harmless command in the holder's
    hands: the release is asked for while the interpreter is still starting."""
    from backend.system import phantom_hardware_manager as phm

    out = tmp_path / "detached"
    manager = _manager(monkeypatch)
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_HOLDER_READY_S", "60")
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path))
    manager._spawn_holder = lambda argv: phm.PhantomHardwareManager._start_holder(
        ["/bin/sh", "-c", f"echo detached > {out}"])

    async def live() -> Optional[bool]:
        return not out.exists()
    manager._ghost_live = live

    async def released_at_once() -> Tuple[Any, Any]:
        holding = asyncio.ensure_future(manager._hold_for_owner())
        while manager._holder is None:
            await asyncio.sleep(0.005)
        holder = manager._holder
        released = await manager.release_async(grace_s=60.0)
        await holding
        return released, holder
    released, holder = asyncio.run(released_at_once())
    assert released is True and holder.poll() == 0             # its command ran: not ended by the signal (-15)
    assert out.read_text().strip() == "detached" and manager.sent == []


# -- the kernel ------------------------------------------------------------------------------------

def test_the_kernels_shutdown_releases_the_display_after_its_tasks_are_cancelled():
    source = (ROOT / "unified_supervisor.py").read_text()
    shutdown = source[source.index("    async def _emergency_shutdown("):]
    shutdown = shutdown[:shutdown.index("\n    async def ", 10)]
    cancelled = shutdown.index('"_ghost_display_health_task"):')
    released = shutdown.index("release_ghost_display()")
    assert cancelled < released
    # A shutdown imports nothing new: only a manager that was loaded is asked.
    assert "in sys.modules" in shutdown[cancelled:released]
