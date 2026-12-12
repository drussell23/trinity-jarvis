"""Nothing handed to Objective-C as a block can bring the process down.

The kernel aborted on 2026-12-02 19:24:04 (SIGABRT) when the Mac was plugged
in: the power-source observer block returned the new reading, PyObjC refused a
value from a void block, and the exception reached a system thread with no
Python beneath it. ``backend.core.objc_boundary.objc_void_callback`` is the one
boundary every block crosses; these tests drive it directly, through real
Cocoa notifications, and over the whole of ``backend/``.
"""
from __future__ import annotations

import ast
import asyncio
import gc
import logging
import signal
import subprocess
import sys
import threading
import warnings
from pathlib import Path
from typing import Any, List, Tuple

import pytest

from backend.core import objc_boundary as ob
from backend.core.objc_boundary import objc_void_callback

ROOT = Path(__file__).resolve().parents[2]

try:
    import Foundation  # noqa: F401
    _HAS_FOUNDATION = True
except Exception:  # noqa: BLE001
    _HAS_FOUNDATION = False

needs_foundation = pytest.mark.skipif(not _HAS_FOUNDATION, reason="PyObjC Foundation is not available")


# -- the boundary itself --------------------------------------------------------------------------

def _escapes(call, *args):
    """Run *call*; a BaseException leaving it is exactly what the boundary must prevent,
    so it fails the test here instead of interrupting the whole run."""
    try:
        return call(*args)
    except BaseException as exc:  # noqa: BLE001
        pytest.fail(f"{type(exc).__name__} escaped the boundary")


def test_a_block_whose_function_returns_a_value_returns_nothing_and_the_function_still_ran():
    seen: List[Tuple[Any, ...]] = []

    def fn(*args):
        seen.append(args)
        return {"reading": 42}

    block = objc_void_callback(fn, name="value")
    assert block("note", 7) is None
    assert seen == [("note", 7)]


def test_an_exception_never_leaves_the_block_and_is_logged_with_its_name(caplog):
    def fn(_note):
        raise ValueError("the reader broke")

    with caplog.at_level(logging.WARNING, logger="Jarvis.ObjcBoundary"):
        assert objc_void_callback(fn, name="PowerSource.thermal")("n") is None
    text = caplog.text
    assert "PowerSource.thermal" in text and "ValueError" in text and "the reader broke" in text


def test_an_unnamed_function_is_named_by_its_qualified_name(caplog):
    def reader_that_fails(_n):
        raise RuntimeError("x")

    with caplog.at_level(logging.WARNING, logger="Jarvis.ObjcBoundary"):
        objc_void_callback(reader_that_fails)("n")
    assert "<locals>.reader_that_fails raised" in caplog.text and "<function" not in caplog.text


@pytest.mark.parametrize("exc, signum", [(KeyboardInterrupt(), signal.SIGINT), (SystemExit(3), signal.SIGTERM)])
def test_a_process_ending_exception_is_redelivered_to_the_main_thread_not_into_objective_c(
        monkeypatch, caplog, exc, signum):
    delivered: List[Any] = []
    monkeypatch.setattr(ob._thread, "interrupt_main", lambda *a: delivered.append(a))

    def fn(_n):
        raise exc

    with caplog.at_level(logging.WARNING, logger="Jarvis.ObjcBoundary"):
        assert _escapes(objc_void_callback(fn, name="ending"), "n") is None
    assert delivered == [(signum,)]
    assert "re-delivered" in caplog.text and "contained" not in caplog.text


def test_on_a_python_without_a_signal_argument_the_interrupt_is_still_delivered(monkeypatch):
    delivered: List[Any] = []

    def old_interrupt_main(*args):
        if args:
            raise TypeError("interrupt_main() takes no arguments")
        delivered.append("SIGINT")
    monkeypatch.setattr(ob._thread, "interrupt_main", old_interrupt_main)

    def fn(_n):
        raise KeyboardInterrupt

    assert _escapes(objc_void_callback(fn), "n") is None
    assert delivered == ["SIGINT"]


def test_a_failed_redelivery_is_contained_too(monkeypatch):
    def broken(*_a):
        raise OSError("no main thread")
    monkeypatch.setattr(ob._thread, "interrupt_main", broken)

    def fn(_n):
        raise KeyboardInterrupt

    assert objc_void_callback(fn)("n") is None


def test_with_a_loop_the_function_runs_on_the_loop_thread_not_the_posting_thread():
    async def scenario():
        loop = asyncio.get_running_loop()
        loop_thread = threading.get_ident()
        ran = asyncio.Event()
        where: List[int] = []

        def fn(note):
            where.append((threading.get_ident(), note))
            ran.set()
            return "a value"

        block = objc_void_callback(fn, loop=loop, name="marshal")
        returned: List[Any] = []
        poster = threading.Thread(target=lambda: returned.append(block("wake")))
        poster.start()
        poster.join()
        await asyncio.wait_for(ran.wait(), 5)
        return loop_thread, poster.ident, where, returned

    loop_thread, poster_thread, where, returned = asyncio.run(scenario())
    assert returned == [None]
    assert where == [(loop_thread, "wake")]
    assert poster_thread != loop_thread


def test_a_coroutine_function_with_a_loop_is_run_to_completion_on_that_loop(caplog):
    async def scenario():
        loop = asyncio.get_running_loop()
        done = asyncio.Event()
        got: List[Any] = []

        async def on_wake(note):
            await asyncio.sleep(0)
            got.append((threading.get_ident(), note))
            done.set()

        threading.Thread(target=objc_void_callback(on_wake, loop=loop), args=("woke",)).start()
        await asyncio.wait_for(done.wait(), 5)
        return threading.get_ident(), got

    with caplog.at_level(logging.WARNING, logger="Jarvis.ObjcBoundary"):
        loop_thread, got = asyncio.run(scenario())
    assert got == [(loop_thread, "woke")]
    assert caplog.text == ""                       # a success is not reported as anything


def test_a_coroutine_that_fails_on_the_loop_is_logged_not_lost(caplog):
    async def scenario():
        loop = asyncio.get_running_loop()

        async def on_wake(_note):
            raise LookupError("callback gone")

        objc_void_callback(on_wake, loop=loop, name="Wake.callback")("n")
        for _ in range(5):
            await asyncio.sleep(0)

    with caplog.at_level(logging.WARNING, logger="Jarvis.ObjcBoundary"):
        asyncio.run(scenario())
    assert "Wake.callback" in caplog.text and "LookupError" in caplog.text


def test_a_cancelled_task_is_not_reported_as_a_failure(caplog):
    async def scenario():
        loop = asyncio.get_running_loop()
        started = asyncio.Event()
        tasks: List[asyncio.Task] = []

        async def on_wake(_note):
            tasks.append(asyncio.current_task())
            started.set()
            await asyncio.sleep(3600)

        objc_void_callback(on_wake, loop=loop, name="Wake.cancelled")("n")
        await asyncio.wait_for(started.wait(), 5)
        tasks[0].cancel()
        for _ in range(5):
            await asyncio.sleep(0)

    with caplog.at_level(logging.WARNING):
        asyncio.run(scenario())
    assert "Wake.cancelled" not in caplog.text
    assert "Exception in callback" not in caplog.text      # nor left to the loop to report


def test_a_closed_loop_is_not_an_error_and_nothing_runs(caplog):
    loop = asyncio.new_event_loop()
    loop.close()
    ran: List[Any] = []
    with caplog.at_level(logging.WARNING, logger="Jarvis.ObjcBoundary"):
        assert objc_void_callback(lambda n: ran.append(n), loop=loop)("n") is None
    assert ran == [] and caplog.text == ""        # a shutdown, not a failure


def test_a_loop_that_closes_as_the_call_is_handed_over_is_not_an_error():
    class ClosingLoop:
        def call_soon_threadsafe(self, *_a):
            raise RuntimeError("Event loop is closed")

    ran: List[Any] = []
    assert objc_void_callback(lambda n: ran.append(n), loop=ClosingLoop())("n") is None
    assert ran == []


def test_a_loop_that_fails_in_any_other_way_is_contained(caplog):
    class BrokenLoop:
        def call_soon_threadsafe(self, *_a):
            raise AttributeError("not a loop")

    with caplog.at_level(logging.WARNING, logger="Jarvis.ObjcBoundary"):
        assert objc_void_callback(lambda n: None, loop=BrokenLoop(), name="Broken.loop")("n") is None
    assert "Broken.loop" in caplog.text


def test_a_process_ending_exception_on_the_loop_is_redelivered_and_the_loop_keeps_running(monkeypatch):
    delivered: List[Any] = []
    monkeypatch.setattr(ob._thread, "interrupt_main", lambda *a: delivered.append(a))

    async def scenario():
        loop = asyncio.get_running_loop()

        def fn(_n):
            raise KeyboardInterrupt

        objc_void_callback(fn, loop=loop)("n")
        for _ in range(3):
            await asyncio.sleep(0)
        return "still running"

    assert _escapes(asyncio.run, scenario()) == "still running"
    assert delivered == [(signal.SIGINT,)]


def test_a_failed_redelivery_on_the_loop_is_contained_not_left_to_the_loop(monkeypatch, caplog):
    def broken(*_a):
        raise OSError("no main thread")
    monkeypatch.setattr(ob._thread, "interrupt_main", broken)

    async def scenario():
        loop = asyncio.get_running_loop()

        def fn(_n):
            raise KeyboardInterrupt

        objc_void_callback(fn, loop=loop)("n")
        for _ in range(3):
            await asyncio.sleep(0)

    with caplog.at_level(logging.ERROR, logger="asyncio"):
        _escapes(asyncio.run, scenario())
    assert "Exception in callback" not in caplog.text


def test_an_interrupt_while_handing_the_call_to_the_loop_is_redelivered_not_raised(monkeypatch):
    delivered: List[Any] = []
    monkeypatch.setattr(ob._thread, "interrupt_main", lambda *a: delivered.append(a))

    class InterruptedLoop:
        def call_soon_threadsafe(self, *_a):
            raise KeyboardInterrupt

    assert _escapes(objc_void_callback(lambda n: None, loop=InterruptedLoop()), "n") is None
    assert delivered == [(signal.SIGINT,)]


def test_an_awaitable_with_no_loop_is_closed_and_said_never_left_to_leak(caplog):
    made: List[Any] = []

    async def coro_fn():
        return None

    def fn(_note):
        made.append(coro_fn())
        return made[-1]

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)       # "never awaited" would fail here
        with caplog.at_level(logging.WARNING, logger="Jarvis.ObjcBoundary"):
            assert objc_void_callback(fn, name="NoLoop.async")("n") is None
        gc.collect()
    assert made[0].cr_frame is None                          # closed
    assert "NoLoop.async" in caplog.text and "no loop" in caplog.text


def test_an_awaitable_without_close_and_no_loop_is_still_dropped_safely(caplog):
    class Pending:
        def __await__(self):
            yield
            return None

    with caplog.at_level(logging.WARNING, logger="Jarvis.ObjcBoundary"):
        assert objc_void_callback(lambda n: Pending(), name="NoLoop.awaitable")("n") is None
    assert "NoLoop.awaitable" in caplog.text


def test_the_block_keeps_the_functions_identity_for_the_logs():
    def thermal_changed(_n):
        return None

    assert objc_void_callback(thermal_changed).__name__ == "thermal_changed"


# -- through real Cocoa notifications ------------------------------------------------------------

_SCRIPT = """
import sys
import Foundation
from backend.core.objc_boundary import objc_void_callback
center = Foundation.NSNotificationCenter.defaultCenter()
queue = Foundation.NSOperationQueue.alloc().init()       # a system thread: no Python beneath the block
mode = sys.argv[1]
def value(_n):
    return 42
def raises(_n):
    raise ValueError("inside the block")
fn = {"bare_value": value, "value": value, "raises": raises}[mode]
block = fn if mode.startswith("bare") else objc_void_callback(fn, name=mode)
center.addObserverForName_object_queue_usingBlock_("JarvisObjcBoundaryProbe", None, queue, block)
center.postNotificationName_object_("JarvisObjcBoundaryProbe", None)
queue.waitUntilAllOperationsAreFinished()
print("survived")
"""


def _probe(mode: str) -> subprocess.CompletedProcess:
    # A private notification name, in a child process of its own: harmless whatever happens.
    return subprocess.run([sys.executable, "-c", _SCRIPT, mode], cwd=str(ROOT), capture_output=True,
                          text=True, timeout=60)


@needs_foundation
def test_the_probe_reproduces_the_abort_without_the_boundary():
    done = _probe("bare_value")
    assert done.returncode == -signal.SIGABRT, done.stderr[-400:]
    assert "did not return None" in done.stderr


@needs_foundation
@pytest.mark.parametrize("mode", ["value", "raises"])
def test_through_the_boundary_a_system_thread_block_that_returns_or_raises_leaves_the_process_alive(mode):
    done = _probe(mode)
    assert done.returncode == 0, done.stderr[-400:]
    assert "survived" in done.stdout


@needs_foundation
def test_the_power_source_observer_hands_on_a_changed_reading_and_returns_nothing():
    from backend.core import power_source as ps

    readings = [ps.PowerReading(ps.BATTERY, 96, None, True, ps.NOMINAL),
                ps.PowerReading(ps.AC, 96, None, True, ps.NOMINAL)]
    handed: List[Any] = []
    events = ps.Events(handed.append, read=lambda: readings[min(len(handed), 1)], stop_wait_s=1.0)
    events.changed()                              # the state at the start: battery
    events._observe()
    try:
        assert len(events._observers) == 2
        center = Foundation.NSNotificationCenter.defaultCenter()
        # Posted here, the observer runs on this thread: a value returned into the void
        # block would raise right here (ValueError), as the AC plug-in did on a system thread.
        center.postNotificationName_object_("NSProcessInfoPowerStateDidChangeNotification", None)
    finally:
        events.stop()
    assert [r.source for r in handed] == [ps.BATTERY, ps.AC]


# -- every block in backend/ crosses the boundary ------------------------------------------------

_BOUNDARY_MODULE = "backend.core.objc_boundary"
_BOUNDARY = "objc_void_callback"


def _block_argument_index(selector: str) -> int:
    """Which argument of a PyObjC selector call is a block: the part named ...Block or
    ...Handler (``usingBlock``, ``completionHandler``, ``handler``). -1 when none."""
    if not selector.endswith("_") or "_" not in selector.rstrip("_"):
        return -1
    parts = selector[:-1].split("_")
    for i, part in enumerate(parts):
        if part.lower().endswith(("block", "handler")):
            return i
    return -1


def unguarded_blocks(source: str, filename: str = "<src>") -> List[str]:
    """Every block argument in *source* that is not built by objc_void_callback."""
    tree = ast.parse(source, filename)
    boundary_names = {_BOUNDARY}
    module_aliases = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == _BOUNDARY_MODULE:
            for a in node.names:
                if a.name == _BOUNDARY:
                    boundary_names.add(a.asname or a.name)
        elif isinstance(node, ast.ImportFrom) and node.module == "backend.core":
            for a in node.names:
                if a.name == "objc_boundary":
                    module_aliases.add(a.asname or a.name)
        elif isinstance(node, ast.Import):
            for a in node.names:
                if a.name == _BOUNDARY_MODULE:
                    module_aliases.add(a.asname or a.name)

    def is_boundary_call(expr: ast.AST) -> bool:
        if not isinstance(expr, ast.Call):
            return False
        f = expr.func
        if isinstance(f, ast.Name):
            return f.id in boundary_names
        if isinstance(f, ast.Attribute) and f.attr == _BOUNDARY:
            base = f.value
            dotted = []
            while isinstance(base, ast.Attribute):
                dotted.append(base.attr)
                base = base.value
            if isinstance(base, ast.Name):
                dotted.append(base.id)
            name = ".".join(reversed(dotted))
            return name in module_aliases or name == _BOUNDARY_MODULE
        return False

    bound = set()                     # names assigned from a boundary call anywhere in the file
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and is_boundary_call(node.value):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    bound.add(t.id)
        elif isinstance(node, ast.AnnAssign) and node.value is not None and is_boundary_call(node.value):
            if isinstance(node.target, ast.Name):
                bound.add(node.target.id)

    found = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        index = _block_argument_index(node.func.attr)
        if index < 0 or index >= len(node.args):
            continue
        arg = node.args[index]
        if is_boundary_call(arg) or (isinstance(arg, ast.Name) and arg.id in bound):
            continue
        found.append(f"{filename}:{node.lineno} {node.func.attr}")
    return found


def test_the_guard_finds_a_bare_lambda_a_plain_function_and_a_method():
    src = (
        "c.addObserverForName_object_queue_usingBlock_('n', None, None, lambda n: self.changed())\n"
        "def done(a, e): pass\n"
        "w.openApplicationAtURL_configuration_completionHandler_(u, c, done)\n"
        "r.recognitionTaskWithRequest_resultHandler_(req, self._cb)\n"
        "NSEvent.addLocalMonitorForEventsMatchingMask_handler_(m, lambda e: e)\n"
    )
    assert [f.split()[1] for f in unguarded_blocks(src)] == [
        "addObserverForName_object_queue_usingBlock_",
        "openApplicationAtURL_configuration_completionHandler_",
        "recognitionTaskWithRequest_resultHandler_",
        "addLocalMonitorForEventsMatchingMask_handler_",
    ]


def test_the_guard_accepts_the_boundary_by_name_by_alias_by_module_and_through_a_variable():
    src = (
        "from backend.core.objc_boundary import objc_void_callback\n"
        "from backend.core.objc_boundary import objc_void_callback as ovc\n"
        "from backend.core import objc_boundary as obd\n"
        "import backend.core.objc_boundary\n"
        "c.addObserverForName_object_queue_usingBlock_('n', None, None, objc_void_callback(f))\n"
        "c.addObserverForName_object_queue_usingBlock_('n', None, None, ovc(f))\n"
        "c.addObserverForName_object_queue_usingBlock_('n', None, None, obd.objc_void_callback(f))\n"
        "c.addObserverForName_object_queue_usingBlock_('n', None, None,"
        " backend.core.objc_boundary.objc_void_callback(f))\n"
        "blk = ovc(f, loop=loop)\n"
        "c.addObserverForName_object_queue_usingBlock_('n', None, None, blk)\n"
    )
    assert unguarded_blocks(src) == []


def test_the_guard_is_not_fooled_by_a_lookalike_or_a_reassigned_name():
    src = (
        "from elsewhere import objc_void_callback as fake\n"
        "c.addObserverForName_object_queue_usingBlock_('n', None, None, fake(f))\n"
        "c.addObserverForName_object_queue_usingBlock_('n', None, None, other.objc_void_callback(f))\n"
        "blk = make_block(f)\n"
        "c.addObserverForName_object_queue_usingBlock_('n', None, None, blk)\n"
    )
    assert len(unguarded_blocks(src)) == 3


def test_the_guard_leaves_calls_that_take_no_block_alone():
    src = (
        "d.initWithCallback_(self._handle_frame)\n"
        "c.postNotificationName_object_('n', None)\n"
        "x.blockSize\n"
        "c.removeObserver_(token)\n"
        "c.addObserverForName_object_queue_usingBlock_('n', None)\n"   # block not passed here
    )
    assert unguarded_blocks(src) == []


def test_every_block_in_backend_crosses_the_boundary():
    files = subprocess.run(["git", "ls-files", "backend/*.py"], cwd=str(ROOT), capture_output=True,
                           text=True, check=True).stdout.split()
    assert len(files) > 100                      # the scan really read the tree
    found: List[str] = []
    scanned_blocks = 0
    for rel in files:
        path = ROOT / rel
        try:
            src = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "Block_" not in src and "andler_" not in src:
            continue
        try:
            found.extend(unguarded_blocks(src, rel))
        except SyntaxError:
            continue
        scanned_blocks += src.count("Block_(") + src.count("andler_(")
    assert scanned_blocks >= 7                   # the known sites were seen
    assert found == []


# -- each site hands Cocoa a block that returns nothing and cannot raise --------------------------

class _Center:
    """A notification center that keeps the blocks it is given, as Cocoa would."""

    def __init__(self):
        self.blocks: List[Any] = []

    def addObserverForName_object_queue_usingBlock_(self, name, obj, queue, block):
        self.blocks.append(block)
        return f"token-{len(self.blocks)}"

    def removeObserver_(self, _token):
        pass


class _Workspace:
    def __init__(self, center):
        self._center = center

    def notificationCenter(self):
        return self._center


def _module(name: str, **attrs: Any):
    import types
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


def _from_a_system_thread(block, *args) -> List[Any]:
    out: List[Any] = []
    t = threading.Thread(target=lambda: out.append(block(*args)))
    t.start()
    t.join(10)
    return out


def test_the_thermal_governor_block_returns_nothing_and_reacts_to_the_change(monkeypatch):
    from backend.core.ouroboros.governance.comms.duplex import sovereign_governor as sg

    center = _Center()
    monkeypatch.setitem(sys.modules, "Foundation", _module(
        "Foundation",
        NSNotificationCenter=type("NC", (), {"defaultCenter": staticmethod(lambda: center)}),
        NSOperationQueue=type("Q", (), {"mainQueue": staticmethod(lambda: "main")})))
    raw = {"v": 0}
    published: List[str] = []
    gov = sg.ThermalGovernor(thermal_source=lambda: raw["v"], publish_thermal=published.append)
    try:
        assert gov.start() is True
        raw["v"] = 1
        assert _from_a_system_thread(center.blocks[0], "note") == [None]
        assert gov.state != sg.THERMAL_NOMINAL and published
    finally:
        gov.stop()
        sg._DEGRADED["active"] = False


def test_the_wake_observer_block_runs_the_briefing_on_its_loop(monkeypatch):
    from backend.core.ouroboros.governance.comms.duplex import ambient as am

    center = _Center()
    monkeypatch.setitem(sys.modules, "AppKit", _module(
        "AppKit", NSWorkspace=type("W", (), {"sharedWorkspace": staticmethod(lambda: _Workspace(center))})))
    monkeypatch.setitem(sys.modules, "Foundation", _module(
        "Foundation", NSOperationQueue=type("Q", (), {"mainQueue": staticmethod(lambda: "main")})))

    async def scenario():
        observer = am.SystemWakeObserver(delta_provider=lambda: [])
        ran = asyncio.Event()
        where: List[int] = []
        real = observer.handle_system_wake

        async def handled():
            where.append(threading.get_ident())
            ran.set()
            return await real()
        observer.handle_system_wake = handled
        assert observer.start() is True
        returned = _from_a_system_thread(center.blocks[0], "note")
        await asyncio.wait_for(ran.wait(), 5)
        await asyncio.sleep(0)
        observer.stop()
        return returned, where, threading.get_ident(), observer.stats["wakes"]

    returned, where, loop_thread, wakes = asyncio.run(scenario())
    assert returned == [None] and where == [loop_thread] and wakes == 1


def test_the_sleep_wake_detector_runs_its_async_callback_on_the_loop_that_registered_it():
    from backend.core.proxy import lifecycle_controller as lc

    center = _Center()
    detector = lc.DarwinSleepWakeDetector()
    detector._Foundation = _module(
        "Foundation", NSWorkspace=type("W", (), {"sharedWorkspace": staticmethod(lambda: _Workspace(center))}))
    detector._pyobjc_available = True

    async def scenario():
        woke = asyncio.Event()
        where: List[int] = []

        async def callback():
            where.append(threading.get_ident())
            woke.set()

        await detector.start(callback)
        returned = _from_a_system_thread(center.blocks[0], "wake-note")
        await asyncio.wait_for(woke.wait(), 5)
        detector._running = False
        return returned, where, threading.get_ident()

    returned, where, loop_thread = asyncio.run(scenario())
    assert returned == [None] and where == [loop_thread]


def test_the_space_monitor_block_returns_nothing_even_when_its_callback_returns_or_raises(monkeypatch):
    from backend.vision import macos_space_detector as sd

    center = _Center()
    monkeypatch.setattr(sd, "NSWorkspace", type("W", (), {"sharedWorkspace": staticmethod(lambda: _Workspace(center))}))
    detector = object.__new__(sd.MacOSSpaceDetector)
    monkeypatch.setattr(detector, "get_current_space", lambda: "space-2", raising=False)
    seen: List[Any] = []

    def returns(space):
        seen.append(space)
        return {"handled": True}

    def raises(_space):
        raise RuntimeError("callback broke")

    detector.monitor_space_changes(returns)
    detector.monitor_space_changes(raises)
    assert _from_a_system_thread(center.blocks[0], "n") == [None]
    assert _from_a_system_thread(center.blocks[1], "n") == [None]
    assert seen == ["space-2"]


def _launch_with(monkeypatch, tmp_path, app):
    from backend.ghost_hands import cgevent_worker as cw

    blocks: List[Any] = []

    class _WS:
        def openApplicationAtURL_configuration_completionHandler_(self, url, config, block):
            blocks.append(block)
            blocks.append(_from_a_system_thread(block, app, None))

    class _Config:
        def setActivates_(self, _v):
            pass

    monkeypatch.setitem(sys.modules, "AppKit", _module(
        "AppKit", NSWorkspace=type("W", (), {"sharedWorkspace": staticmethod(lambda: _WS())}),
        NSWorkspaceOpenConfiguration=type("C", (), {"configuration": staticmethod(lambda: _Config())})))
    monkeypatch.setitem(sys.modules, "Foundation", _module(
        "Foundation", NSURL=type("U", (), {"fileURLWithPath_": staticmethod(lambda p: p)})))
    bundle = tmp_path / "Thing.app"
    bundle.mkdir()
    import time
    t0 = time.monotonic()
    out = cw._launch_bundle(str(bundle), activate=False, wait_s=30)
    return out, blocks[1], time.monotonic() - t0


def test_a_launch_completion_hands_back_the_pid(monkeypatch, tmp_path):
    app = type("App", (), {"processIdentifier": lambda self: 4321})()
    out, returned, _ = _launch_with(monkeypatch, tmp_path, app)
    assert out == {"ok": True, "pid": 4321} and returned == [None]


def test_a_launch_completion_that_fails_still_answers_the_waiter_at_once(monkeypatch, tmp_path):
    class Dying:
        def processIdentifier(self):
            raise RuntimeError("the app went away")

    out, returned, took = _launch_with(monkeypatch, tmp_path, Dying())
    assert returned == [None]
    assert out["ok"] is False and not out.get("unanswered")
    assert took < 10                                   # never waited out its 30 s limit
