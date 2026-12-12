"""intake_fixture -- the one way a test has an ``IntakeLayerService``.

WHY
---
Every test that wanted the intake layer built the real one: the event bus,
a file watcher, an HTTP receiver that boots the invariant auditor, and some
twenty sensor loops. Six files did it, each its own way, most never stopped
what they started, and the hundred slowest test files were mostly these.

WHAT
----
The ``intake`` fixture hands out services (``intake.service(...)``):

* by default their background work is STUBBED at four seams (:func:`seams`):
  no sensor loop starts, the event bus is not held (and with no bus there
  is no file watcher), and neither the HTTP receiver nor the bus host
  starts. What a service BUILDS -- its router, its sensors, their
  wiring -- is real, which is what these tests assert;
* a test marked ``@pytest.mark.real_intake`` gets nothing stubbed;
* either way, at teardown every service handed out is stopped, and the test
  FAILS unless the process is back to what it was before the test
  (:func:`footprint`): no new task, thread, file watcher, child process or
  socket. The check is not optional and has no allow-list a test can add to.
"""
from __future__ import annotations

import asyncio
import importlib
import inspect
import pkgutil
import sys
import threading
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, List, Tuple

import psutil
import pytest

SENSORS = "backend.core.ouroboros.governance.intake.sensors"
SERVICE = "backend.core.ouroboros.governance.intake.intake_layer_service"


# -- what a process holds ----------------------------------------------------------------------------------

KINDS = ("tasks", "threads", "watchers", "children", "sockets")


@dataclass(frozen=True)
class Footprint:
    """What this process runs, by kind, as identities: a task's ``id``, a
    thread's ident, a child's pid, a socket's (fd, type, local address)."""
    tasks: FrozenSet[Any]
    threads: FrozenSet[Any]
    watchers: FrozenSet[Any]
    children: FrozenSet[Any]
    sockets: FrozenSet[Any]


def _is_watcher(thread: threading.Thread) -> bool:
    """A file watcher's thread: watchdog's observers and emitters are threads of its own classes."""
    return any(cls.__module__.startswith("watchdog.") for cls in type(thread).__mro__)


def _loop_owned(thread: threading.Thread, loop: asyncio.AbstractEventLoop) -> bool:
    """A worker of the running loop's own default executor: it ends with the loop, after the test."""
    pool = getattr(loop, "_default_executor", None)
    return thread in (getattr(pool, "_threads", None) or ())


def janitor_pid() -> int:
    """multiprocessing's resource tracker, read NOW (0: none yet). One per
    process, started by the first spawned worker -- which may be in the
    middle of a test, after its first footprint -- and kept by the
    interpreter until it exits. It is the standard library's, not a
    service's, and nothing may stop it."""
    from multiprocessing import resource_tracker
    return getattr(resource_tracker._resource_tracker, "_pid", None) or 0


def _threads(loop: asyncio.AbstractEventLoop) -> List[threading.Thread]:
    return [t for t in threading.enumerate() if t is not threading.main_thread() and not _loop_owned(t, loop)]


def _children() -> FrozenSet[int]:
    janitor, found = janitor_pid(), set()
    for child in psutil.Process().children(recursive=True):
        try:
            if child.pid != janitor and child.status() != psutil.STATUS_ZOMBIE:
                found.add(child.pid)
        except psutil.Error:
            pass                                    # it ended while we looked
    return frozenset(found)


def footprint() -> Footprint:
    """What the process runs now. Call it on the running loop."""
    loop, me = asyncio.get_running_loop(), asyncio.current_task()
    threads = _threads(loop)
    return Footprint(
        tasks=frozenset(id(task) for task in asyncio.all_tasks() if task is not me and not task.done()),
        threads=frozenset(t.ident for t in threads if not _is_watcher(t)),
        watchers=frozenset(t.ident for t in threads if _is_watcher(t)),
        children=_children(),
        sockets=frozenset((c.fd, c.type.name, str(c.laddr)) for c in psutil.Process().net_connections()),
    )


def leaked(before: Footprint, after: Footprint) -> Dict[str, List[Any]]:
    """What *after* holds that *before* did not, by kind; empty when nothing."""
    found = {kind: sorted(getattr(after, kind) - getattr(before, kind), key=repr) for kind in KINDS}
    return {kind: ids for kind, ids in found.items() if ids}


# -- saying what leaked ------------------------------------------------------------------------------------

_FRAMES = 6


def _where(frames: List[Any]) -> str:
    return " <- ".join(f"{f.f_code.co_filename.rsplit('/', 2)[-1]}:{f.f_lineno} {f.f_code.co_name}"
                       for f in reversed(frames[-_FRAMES:])) or "(no frame)"


def _thread_frames(ident: int) -> List[Any]:
    frame, frames = sys._current_frames().get(ident), []
    while frame is not None:
        frames.insert(0, frame)
        frame = frame.f_back
    return frames


def _say_task(identity: int) -> str:
    for task in asyncio.all_tasks():
        if id(task) == identity:
            coro = getattr(task.get_coro(), "__qualname__", "?")
            return f"task {task.get_name()} ({coro}) at {_where(task.get_stack(limit=_FRAMES))}"
    return f"task {identity} (ended since)"


def _say_thread(ident: int) -> str:
    thread = next((t for t in threading.enumerate() if t.ident == ident), None)
    if thread is None:
        return f"thread {ident} (ended since)"
    kind = "daemon" if thread.daemon else "NON-daemon"
    return f"thread {thread.name} ({type(thread).__name__}, {kind}) at {_where(_thread_frames(ident))}"


def _say_child(pid: int) -> str:
    try:
        child = psutil.Process(pid)
        return f"child pid {pid} [{child.status()}]: {' '.join(child.cmdline())[-160:]}"
    except psutil.Error:
        return f"child pid {pid} (ended since)"


def _say_socket(identity: Tuple[int, str, str]) -> str:
    fd, kind, local = identity
    for conn in psutil.Process().net_connections():
        if conn.fd == fd:
            return f"socket fd {fd} {kind} local {conn.laddr} remote {conn.raddr or '-'} [{conn.status}]"
    return f"socket fd {fd} {kind} local {local} (closed since)"


_SAY: Dict[str, Callable[[Any], str]] = {
    "tasks": _say_task, "threads": _say_thread, "watchers": _say_thread, "children": _say_child,
    "sockets": _say_socket,
}


def report(found: Dict[str, List[Any]]) -> str:
    """*found* for a person: each leaked thing by name, with where it is
    running now (a task's and a thread's stack, innermost first), what a
    socket is bound to, and a child's command line."""
    lines = ["the test left running what it did not find running:"]
    for kind, identities in found.items():
        lines.append(f"  {kind} ({len(identities)}):")
        lines.extend(f"    {_SAY[kind](identity)}" for identity in identities)
    return "\n".join(lines)


# -- the seams ---------------------------------------------------------------------------------------------

def sensor_classes() -> List[type]:
    """Every sensor the intake layer can build: each class of the sensors
    package with an async ``start`` and a ``stop``, read from the package
    itself so a new sensor is stubbed without anyone listing it."""
    package = importlib.import_module(SENSORS)
    found: Dict[str, type] = {}
    for info in pkgutil.iter_modules(package.__path__):
        module = importlib.import_module(f"{SENSORS}.{info.name}")
        for name, cls in inspect.getmembers(module, inspect.isclass):
            if cls.__module__ == module.__name__ and inspect.iscoroutinefunction(getattr(cls, "start", None)) \
                    and callable(getattr(cls, "stop", None)):
                found[f"{module.__name__}.{name}"] = cls
    return [found[key] for key in sorted(found)]


async def _nothing(*_args: Any, **_kwargs: Any) -> None:
    return None


def seams() -> List[Tuple[Any, str, Any]]:
    """What the default fixture replaces, as (owner, attribute, stand-in):
    each sensor's ``start`` (no loop), what the service holds of the process
    (the pools only: no bus, so no file watcher -- a pool is still held,
    because a router that ingests builds one, and the stop must drain it),
    the HTTP receiver (which boots the invariant auditor and its observer)
    and the bus host."""
    service = importlib.import_module(SERVICE)
    stubs: List[Tuple[Any, str, Any]] = [(cls, "start", _nothing) for cls in sensor_classes()]
    stubs.append((service, "_shared_resources", service._shared_pools))
    stubs.append((service.IntakeLayerService, "_maybe_start_event_channel_server", _nothing))
    stubs.append((service.IntakeLayerService, "_maybe_start_organism_bus_host", _nothing))
    return stubs


# -- the fixture -------------------------------------------------------------------------------------------

class Intake:
    """What the ``intake`` fixture yields."""

    def __init__(self, real: bool) -> None:
        self.real = real
        self.made: List[Any] = []

    def service(self, *, gls: Any, config: Any, say_fn: Any = None, **kwargs: Any) -> Any:
        """An ``IntakeLayerService``; the fixture stops it at teardown whatever the test did."""
        service = importlib.import_module(SERVICE)
        made = service.IntakeLayerService(gls=gls, config=config, say_fn=say_fn, **kwargs)
        self.made.append(made)
        return made

    async def stop_all(self) -> None:
        """Every service handed out, stopped: a started one by its ``stop``, one
        only built (``_build_components`` called directly) by its teardown."""
        service = importlib.import_module(SERVICE)
        for made in self.made:
            if made.state is service.IntakeServiceState.INACTIVE:
                await made._teardown()
            else:
                await made.stop()


async def _settled(before: Footprint, turns: int = 50) -> Dict[str, List[Any]]:
    """The leak, read after the loop has had *turns* turns to finish what a
    stop already cancelled (a cancelled task ends on the loop's next turn,
    not inside the call that cancelled it). Turns of the loop, never time."""
    found = leaked(before, footprint())
    while found and turns:
        await asyncio.sleep(0)
        found, turns = leaked(before, footprint()), turns - 1
    return found


async def close(handed: Intake, before: Footprint) -> None:
    """The fixture's teardown: stop every service handed out, then refuse a
    process that is not back to *before* -- by raising, with :func:`report`."""
    await handed.stop_all()
    found = await _settled(before)
    if found:
        raise AssertionError(report(found))


@pytest.fixture
async def intake(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Any:
    """The intake layer for a test (module docstring)."""
    real = request.node.get_closest_marker("real_intake") is not None
    if not real:
        for owner, name, stand_in in seams():
            monkeypatch.setattr(owner, name, stand_in)
    before = footprint()
    handed = Intake(real)
    yield handed
    await close(handed, before)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers", "real_intake: the intake fixture stubs nothing: the test boots the real bus, file watcher, "
                   "receiver and sensor loops (tests/intake_fixture.py)")
