"""tests.intake_fixture: what it stubs, what it stops, and that its guard catches every kind of leak.

Adversarial: one synthetic leak of each kind (task, thread, file watcher,
child process, socket) and the forensic text it is reported with; the
standard library's resource tracker starting in the middle of a test; a
service the test never stopped; two real-bus services where one stops twice;
a service that starts while the last one is still tearing the bus down; and
a source guard on this directory.
"""
from __future__ import annotations

import ast
import asyncio
import importlib
import socket
import subprocess
import sys
import threading
from multiprocessing import resource_tracker
from pathlib import Path
from typing import Any, Dict, List
from unittest.mock import AsyncMock, MagicMock

import psutil
import pytest

from backend.core import trinity_event_bus as teb
from backend.core.ouroboros.governance.intake.intake_layer_service import IntakeLayerConfig, IntakeServiceState
from tests import intake_fixture as fx

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
LIVE = (IntakeServiceState.ACTIVE, IntakeServiceState.DEGRADED)


def _gls() -> MagicMock:
    gls = MagicMock()
    gls.submit = AsyncMock()
    return gls


def _sleeper() -> "subprocess.Popen[bytes]":
    """A child that does nothing and is harmless if it outlives the test."""
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)  # intake-fixture-probe"])


def _end(child: "subprocess.Popen[bytes]") -> None:
    child.kill()
    child.wait(30)


# ------------------------------------------------------------------ the two modes
async def test_a_stubbed_service_starts_and_stops(intake, tmp_path):
    svc = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path))
    await svc.start()
    assert svc.state in LIVE and not intake.real
    assert svc._sensors, "the sensors are built for real"
    assert svc._shared.names() == ("FSProcessPool", "AstHelperPool", "AdvisorBlastPool"), "the pools, not the bus"
    assert svc._fs_bridge is None, "no bus, so no file watcher"
    await svc.stop()
    assert svc.state is IntakeServiceState.INACTIVE and svc._shared.names() == ()


@pytest.mark.real_intake
async def test_a_real_service_leaves_nothing_running(intake, tmp_path):
    svc = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path))
    await svc.start()
    assert svc.state in LIVE and intake.real
    assert svc._shared.names()[0] == "TrinityEventBus" and teb.SHARED.holders() >= 1
    await svc.stop()


@pytest.mark.real_intake
def test_under_the_real_mark_nothing_is_stubbed(intake):
    """Cheap: it boots nothing. It reads the seams the default fixture would have replaced."""
    assert intake.real
    replaced = [(getattr(owner, "__name__", owner), name) for owner, name, stand_in in fx.seams()
                if getattr(owner, name) is stand_in]
    assert replaced == []
    service = importlib.import_module(fx.SERVICE)
    assert [s.name for s in service._shared_resources()][0] == "TrinityEventBus"


def test_a_sensor_is_a_class_its_own_module_defines_with_an_async_start_and_a_stop(tmp_path, monkeypatch):
    """A class a sensor module only IMPORTED is not that package's sensor: its start is nobody's to stub."""
    package = tmp_path / "fake_sensors_pkg"
    package.mkdir()
    (package / "__init__.py").write_text("")
    (tmp_path / "fake_foreign_mod.py").write_text(
        "class Foreign:\n    async def start(self): ...\n    def stop(self): ...\n")
    (package / "one.py").write_text(
        "from fake_foreign_mod import Foreign\n"
        "class Own:\n    async def start(self): ...\n    async def stop(self): ...\n"
        "class SyncStart:\n    def start(self): ...\n    def stop(self): ...\n"
        "class NoStop:\n    async def start(self): ...\n")
    (package / "two.py").write_text(
        "from fake_sensors_pkg.one import Own\n"
        "class Also:\n    async def start(self): ...\n    def stop(self): ...\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(fx, "SENSORS", "fake_sensors_pkg")
    try:
        found = fx.sensor_classes()
    finally:
        for name in [n for n in sys.modules if n.startswith(("fake_sensors_pkg", "fake_foreign_mod"))]:
            del sys.modules[name]
    assert [(cls.__module__, cls.__name__) for cls in found] == [("fake_sensors_pkg.one", "Own"),
                                                                 ("fake_sensors_pkg.two", "Also")]


def test_every_sensor_of_the_package_is_stubbed_and_nothing_else_of_a_sensor():
    classes = fx.sensor_classes()
    names = {cls.__name__ for cls in classes}
    assert {"BacklogSensor", "OpportunityMinerSensor", "TestFailureSensor", "DocStalenessSensor"} <= names
    assert len(classes) >= 20 and all(cls.__module__.startswith(fx.SENSORS + ".") for cls in classes)
    assert all(asyncio.iscoroutinefunction(cls.start) and callable(cls.stop) for cls in classes)
    stubs = fx.seams()
    assert [(o, n) for o, n, _ in stubs[:len(classes)]] == [(cls, "start") for cls in classes]
    service = importlib.import_module(fx.SERVICE)
    rest = {(getattr(o, "__name__", o), n) for o, n, _ in stubs[len(classes):]}
    assert rest == {(service.__name__, "_shared_resources"),
                    ("IntakeLayerService", "_maybe_start_event_channel_server"),
                    ("IntakeLayerService", "_maybe_start_organism_bus_host")}
    held = dict((n, s) for _, n, s in stubs)["_shared_resources"]()
    assert [s.name for s in held] == ["FSProcessPool", "AstHelperPool", "AdvisorBlastPool"]
    assert [s.name for s in service._shared_resources()] == ["TrinityEventBus"] + [s.name for s in held]


async def test_the_fixture_stops_a_service_the_test_never_stopped(monkeypatch, tmp_path):
    for owner, name, stand_in in fx.seams():
        monkeypatch.setattr(owner, name, stand_in)
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    before, handed = fx.footprint(), fx.Intake(False)
    started = handed.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path / "a"))
    built = handed.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path / "b"))
    try:
        await started.start()
        await built._build_components()             # never started: only its teardown can release it
        assert started.state in LIVE and built.state is IntakeServiceState.INACTIVE and built._shared.names()
    finally:
        await fx.close(handed, before)
    assert started.state is IntakeServiceState.INACTIVE
    assert started._shared.names() == () and built._shared.names() == () and built._sensors == []


async def test_the_teardown_raises_with_the_report_when_something_is_left():
    before = fx.footprint()
    stay = asyncio.Event()
    left = asyncio.ensure_future(stay.wait(), loop=asyncio.get_running_loop())
    left.set_name("left-behind")
    try:
        with pytest.raises(AssertionError) as caught:
            await fx.close(fx.Intake(False), before)
    finally:
        stay.set()
        await left
    text = str(caught.value)
    assert text.startswith("the test left running what it did not find running:")
    assert "tasks (1):" in text and "left-behind" in text
    await fx.close(fx.Intake(False), before)        # and with it gone: nothing to say


# ------------------------------------------------------------------ each kind of leak, and what is said of it
async def test_a_leaked_task_is_caught_with_its_name_its_coroutine_and_where_it_waits():
    async def forgotten_loop() -> None:
        await asyncio.Event().wait()
    before = fx.footprint()
    task = asyncio.ensure_future(forgotten_loop())
    task.set_name("forgotten")
    await asyncio.sleep(0)
    found = fx.leaked(before, fx.footprint())
    text = fx.report(found)
    task.cancel()
    assert list(found) == ["tasks"] and found["tasks"] == [id(task)]
    assert "task forgotten (" in text and "forgotten_loop" in text
    assert "test_intake_fixture.py:" in text, "the line it is suspended at"
    assert await fx._settled(before) == {}, "a cancelled task ends within the turns the guard gives it"
    assert "ended since" in fx.report(found)


async def test_a_leaked_thread_is_caught_with_its_name_kind_and_stack():
    before = fx.footprint()
    release = threading.Event()
    thread = threading.Thread(target=release.wait, name="forgotten-worker", daemon=False)
    thread.start()
    found = fx.leaked(before, fx.footprint())
    text = fx.report(found)
    release.set()
    thread.join(10)
    assert list(found) == ["threads"] and found["threads"] == [thread.ident]
    assert "thread forgotten-worker (Thread, NON-daemon) at " in text and "threading.py:" in text and " wait" in text
    assert fx.leaked(before, fx.footprint()) == {}
    assert f"thread {thread.ident} (ended since)" in fx.report(found)


async def test_a_leaked_file_watcher_is_its_own_kind(tmp_path):
    from watchdog.observers import Observer
    from watchdog.events import FileSystemEventHandler
    before = fx.footprint()
    observer = Observer()
    observer.schedule(FileSystemEventHandler(), str(tmp_path), recursive=False)
    observer.start()
    try:
        found = fx.leaked(before, fx.footprint())
        text = fx.report(found)
    finally:
        observer.stop()
        observer.join(10)
    assert list(found) == ["watchers"], "a watcher's threads are watchers, never counted as plain threads"
    assert observer.ident in found["watchers"] and "watchers (" in text and "daemon) at " in text
    assert fx.leaked(before, fx.footprint()) == {}


async def test_a_leaked_child_is_caught_with_its_command_line_and_a_reaped_one_is_not():
    before = fx.footprint()
    child = _sleeper()
    try:
        found = fx.leaked(before, fx.footprint())
        text = fx.report(found)
    finally:
        _end(child)
    assert list(found) == ["children"] and found["children"] == [child.pid]
    assert f"child pid {child.pid} [" in text and "intake-fixture-probe" in text
    assert fx.leaked(before, fx.footprint()) == {}
    assert f"child pid {child.pid} (ended since)" in fx.report(found)


async def test_a_child_that_exited_unreaped_is_not_a_running_child():
    before = fx.footprint()
    child = subprocess.Popen([sys.executable, "-c", "pass"], stdout=subprocess.PIPE)
    try:
        assert child.stdout.read() == b""            # its end of the pipe closed: it is exiting
        watched = psutil.Process(child.pid)
        deadline = asyncio.get_running_loop().time() + 30
        while watched.status() != psutil.STATUS_ZOMBIE and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0)                   # nobody reads its exit status: it becomes a zombie
        assert watched.status() == psutil.STATUS_ZOMBIE, "exited and unreaped"
        assert child.pid in {c.pid for c in psutil.Process().children()}, "the OS still lists it as a child"
        assert child.pid not in fx.footprint().children
        assert fx.leaked(before, fx.footprint()) == {}
    finally:
        child.stdout.close()
        child.wait(30)


async def test_a_leaked_socket_is_caught_with_its_endpoint():
    before = fx.footprint()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    try:
        found = fx.leaked(before, fx.footprint())
        text = fx.report(found)
    finally:
        sock.close()
    assert list(found) == ["sockets"] and len(found["sockets"]) == 1
    assert f"socket fd {sock.fileno() if sock.fileno() != -1 else found['sockets'][0][0]} SOCK_DGRAM" in text
    assert "127.0.0.1" in text and str(port) in text and "remote -" in text
    assert fx.leaked(before, fx.footprint()) == {}
    assert "(closed since)" in fx.report(found)


async def test_every_kind_at_once_is_reported_kind_by_kind(tmp_path):
    before = fx.footprint()
    release, stay = threading.Event(), asyncio.Event()
    thread = threading.Thread(target=release.wait, name="one-of-each", daemon=True)
    thread.start()
    task = asyncio.ensure_future(stay.wait())
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    child = _sleeper()
    try:
        found = fx.leaked(before, fx.footprint())
        text = fx.report(found)
    finally:
        _end(child)
        sock.close()
        release.set()
        stay.set()
        await task
        thread.join(10)
    assert list(found) == ["tasks", "threads", "children", "sockets"], "in the order of KINDS, empty kinds left out"
    assert all(f"  {kind} (1):" in text for kind in found) and "(Thread, daemon)" in text
    assert fx.leaked(before, fx.footprint()) == {}


async def test_what_was_there_before_the_test_is_never_a_leak():
    release = threading.Event()
    thread = threading.Thread(target=release.wait, daemon=True)
    thread.start()
    child = _sleeper()
    try:
        before = fx.footprint()
        assert thread.ident in before.threads and child.pid in before.children
        assert fx.leaked(before, fx.footprint()) == {}
        assert fx.leaked(before, before) == {}
    finally:
        _end(child)
        release.set()
        thread.join(10)


async def test_the_loops_own_executor_threads_are_not_a_leak():
    before = fx.footprint()
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, lambda: None)  # the loop's default pool: it ends with the loop
    workers = list(loop._default_executor._threads)
    assert workers and all(fx._loop_owned(t, loop) for t in workers)
    assert fx.leaked(before, fx.footprint()) == {}
    assert not fx._loop_owned(threading.main_thread(), loop)


async def test_settling_takes_turns_of_the_loop_and_gives_up_after_them(monkeypatch):
    before = fx.footprint()
    stay = asyncio.Event()
    task = asyncio.ensure_future(stay.wait())
    turns: List[float] = []
    sleep = asyncio.sleep

    async def counted(delay: float) -> None:
        turns.append(delay)
        await sleep(delay)
    monkeypatch.setattr(asyncio, "sleep", counted)
    found = await fx._settled(before, turns=7)
    stay.set()
    await task
    assert found == {"tasks": [id(task)]} and turns == [0] * 7, "seven turns, each of no time, then the verdict"
    turns.clear()
    assert await fx._settled(before, turns=7) == {} and turns == [], "nothing left: not one turn spent"


# ------------------------------------------------------------------ the resource tracker
async def test_the_tracker_is_exempt_by_its_pid_read_when_the_footprint_is_taken(monkeypatch):
    """It may start in the middle of a test: an exemption read at the first footprint would miss it."""
    monkeypatch.setattr(resource_tracker._resource_tracker, "_pid", None)
    before = fx.footprint()                         # taken when no tracker is known
    assert fx.janitor_pid() == 0
    child = _sleeper()                              # ...then one appears
    try:
        assert fx.leaked(before, fx.footprint()) == {"children": [child.pid]}, "any other child is a leak"
        monkeypatch.setattr(resource_tracker._resource_tracker, "_pid", child.pid)
        assert fx.janitor_pid() == child.pid
        assert fx.leaked(before, fx.footprint()) == {}, "the same pid, once it is the tracker's, is not"
        assert child.pid not in fx.footprint().children
    finally:
        _end(child)


async def test_the_real_tracker_started_mid_test_is_not_a_leak_and_nothing_else_is_exempt():
    before = fx.footprint()
    resource_tracker.ensure_running()               # what the first spawned pool worker does
    pid = fx.janitor_pid()
    assert pid and psutil.pid_exists(pid)
    assert pid in {c.pid for c in psutil.Process().children(recursive=True)}, "it IS a child of this process"
    assert fx.leaked(before, fx.footprint()) == {}
    other = _sleeper()
    try:
        assert fx.leaked(before, fx.footprint()) == {"children": [other.pid]}
    finally:
        _end(other)


# ------------------------------------------------------------------ two services, one process
@pytest.fixture
def with_bus(monkeypatch):
    """The stubbed fixture, but holding the real event bus (and so a real file watcher)."""
    service = importlib.import_module(fx.SERVICE)
    monkeypatch.setattr(service, "_shared_resources", lambda: (teb.SHARED, *service._shared_pools()))
    return service


def _pools(service: Any) -> Dict[str, int]:
    return {shared.name: shared.holders() for shared in service._shared_resources()}


async def test_a_service_stopping_twice_never_harms_a_live_sibling(intake, with_bus, tmp_path):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    first = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path / "a"))
    sibling = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path / "b"))
    await first.start()
    await sibling.start()
    bus = teb.SHARED.running()
    watchers = fx.footprint().watchers
    assert set(_pools(with_bus).values()) == {2} and sibling._fs_bridge is not None and len(watchers) >= 2
    await first.stop()
    await first.stop()                              # again
    await first._teardown()                         # and the failed-start path on top
    assert first.state is IntakeServiceState.INACTIVE and first._shared.names() == ()
    assert set(_pools(with_bus).values()) == {1}, "each double stop took exactly its own hold"
    assert teb.SHARED.running() is bus and bus._running and bus._transport._sockets, "the sibling's bus runs"
    assert sibling.state in LIVE and sibling._held_bus() is bus and sibling._fs_bridge is not None
    assert fx.footprint().watchers < watchers, "the stopped service's watcher is gone, the sibling's is not"
    assert fx.footprint().watchers
    await sibling.stop()
    assert set(_pools(with_bus).values()) == {0} and teb.SHARED.running() is None and not bus._running


async def test_a_service_starting_while_the_last_one_tears_the_bus_down_gets_a_new_bus(intake, with_bus, tmp_path,
                                                                                    monkeypatch):
    for name in ("a", "b"):
        (tmp_path / name).mkdir()
    leaving = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path / "a"))
    arriving = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path / "b"))
    await leaving.start()
    old = teb.SHARED.running()
    gate, in_stop = asyncio.Event(), asyncio.Event()
    stop = teb.SHARED._leases.stop

    async def held_stop(bus: Any) -> None:
        in_stop.set()
        await gate.wait()
        await stop(bus)
    monkeypatch.setattr(teb.SHARED._leases, "stop", held_stop)
    stopping = asyncio.ensure_future(leaving.stop())
    await asyncio.wait_for(in_stop.wait(), 30)      # the bus's teardown is under way
    starting = asyncio.ensure_future(arriving.start())
    for _ in range(200):
        await asyncio.sleep(0)
    assert not starting.done() and not stopping.done(), "the start waits for the teardown: never the dying bus"
    assert arriving._shared.names() == ()
    gate.set()
    await asyncio.wait_for(asyncio.gather(stopping, starting), 60)
    new = teb.SHARED.running()
    assert new is not old and not old._running and new._running
    assert arriving.state in LIVE and arriving._held_bus() is new and teb.SHARED.holders() == 1


async def test_a_bus_someone_else_runs_is_not_this_services_bus(intake, tmp_path):
    """Stubbed: the service holds no bus. One that runs for another holder must not be handed to its event spine."""
    from backend.core import shared_resources
    other = shared_resources.Holding()
    bus = await other.take(teb.SHARED)
    try:
        svc = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path))
        await svc.start()
        assert teb.SHARED.running() is bus and "TrinityEventBus" not in svc._shared.names()
        with pytest.raises(RuntimeError, match="the event bus is not held"):
            svc._held_bus()
        assert svc._fs_bridge is None, "no file watcher on a bus it does not hold"
        await svc.stop()
        assert teb.SHARED.holders() == 1 and bus._running, "and its stop never touched the other holder's bus"
    finally:
        await other.release()


async def test_a_start_that_fails_gives_back_everything_it_held(intake, with_bus, tmp_path, monkeypatch):
    svc = intake.service(gls=_gls(), config=IntakeLayerConfig(project_root=tmp_path))

    async def broken(self: Any) -> None:
        raise RuntimeError("the event spine will not start")
    monkeypatch.setattr(with_bus.IntakeLayerService, "_start_event_spine", broken, raising=False)
    build = svc._build_components

    async def build_then_fail() -> None:
        await build()
        raise RuntimeError("built, then failed")
    monkeypatch.setattr(svc, "_build_components", build_then_fail)
    with pytest.raises(RuntimeError):
        await svc.start()
    assert svc.state is not IntakeServiceState.ACTIVE
    assert svc._shared.names() == () and set(_pools(with_bus).values()) == {0} and teb.SHARED.running() is None


# ------------------------------------------------------------------ the source guard on this directory
SERVICE_CLASS = "IntakeLayerService"


def _aliases(tree: ast.AST) -> set:
    """The names the class goes by in a module: its own, and any ``import ... as``."""
    names = {SERVICE_CLASS}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.update(a.asname for a in node.names if a.name == SERVICE_CLASS and a.asname)
    return names


def direct_constructions(source: str) -> List[int]:
    """Lines that build the service themselves: ``IntakeLayerService(...)``, by any imported name or attribute."""
    tree = ast.parse(source)
    names = _aliases(tree)
    return sorted(node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call)
                  and (getattr(node.func, "id", None) in names or getattr(node.func, "attr", None) == SERVICE_CLASS))


def _marked_real(fn: ast.AST) -> bool:
    return any("real_intake" in ast.unparse(d) for d in getattr(fn, "decorator_list", ()))


def real_without_the_fixture(source: str) -> List[str]:
    """Tests marked ``real_intake`` that do not take ``intake``: the mark would do nothing."""
    return sorted(fn.name for fn in ast.walk(ast.parse(source))
                  if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and _marked_real(fn)
                  and "intake" not in [a.arg for a in fn.args.args])


def test_the_guard_sees_every_way_of_building_one():
    assert direct_constructions("from m import IntakeLayerService\nIntakeLayerService(gls=1)\n") == [2]
    assert direct_constructions("from m import IntakeLayerService as ILS\ndef t():\n    return ILS(gls=1)\n") == [3]
    assert direct_constructions("import m\nx = m.IntakeLayerService(\n    gls=1)\n") == [2]
    assert direct_constructions("def t(intake):\n    return intake.service(gls=1)\n") == []
    assert direct_constructions("from m import IntakeLayerService\nassert IntakeLayerService is not None\n"
                                "s = IntakeLayerService.__new__(IntakeLayerService)\n# IntakeLayerService(\n") == []
    marked = "import pytest\n@pytest.mark.real_intake\nasync def test_a(tmp_path): ...\n" \
             "@pytest.mark.real_intake\nasync def test_b(intake): ...\nasync def test_c(): ...\n"
    assert real_without_the_fixture(marked) == ["test_a"]


def test_no_test_in_this_directory_builds_an_intake_service_outside_the_fixture():
    """``intake.service(...)`` is the one way: stubbed, or real under
    ``@pytest.mark.real_intake``, and either way stopped and checked for a
    zero delta. A service built directly is one nothing stops or checks."""
    built, unguarded = {}, {}
    for path in sorted(HERE.rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if SERVICE_CLASS not in source and "real_intake" not in source:
            continue
        name = str(path.relative_to(REPO))
        if direct_constructions(source):
            built[name] = direct_constructions(source)
        if real_without_the_fixture(source):
            unguarded[name] = real_without_the_fixture(source)
    assert not built, f"IntakeLayerService(...) built directly (file: lines) {built}: use the `intake` fixture"
    assert not unguarded, f"@pytest.mark.real_intake without the `intake` fixture {unguarded}: the mark does nothing"


def test_the_marker_is_registered_and_the_plugin_is_loaded(pytestconfig):
    assert any(line.startswith("real_intake:") for line in pytestconfig.getini("markers"))
    assert pytestconfig.pluginmanager.has_plugin("tests.intake_fixture")
