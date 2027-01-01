"""One CPU reading for the whole kernel (K7).

``psutil.cpu_percent(interval=None)`` is "CPU use since the last call by
anyone in the process": psutil keeps one shared timestamp, so every caller
resets every other caller's window. ``interval > 0`` sleeps for it instead,
often on the event loop. ``backend/core/system_telemetry`` is the one reader:
the memory observer's latest sample (``system.cpu_pct``), else its own delta of
the CPU time counters.

* the view: fresh sample used, stale or foreign capture ignored, own fallback
  that no other caller resets, never raises;
* the observer: ``system.cpu_pct`` from the machine's tick counters;
* the guard: references to ``psutil.cpu_percent`` only ever go down
  (``cpu_percent_baseline.json``), and the kernel has none. A reference is
  counted whether it is called or not: the kernel's last five were handed to
  ``asyncio.to_thread`` with an interval of their own, which a count of calls
  did not see (2026-12-28).
* one PROCESS's reading (``psutil.Process(pid).cpu_percent``) is not the
  machine's and stays allowed -- called where it stands, without an interval.
  With one it sleeps for it (228 ms inside ``Process.cpu_percent`` in the soak
  of 2026-12-28), and handed to something else to call it sleeps there. The
  kernel has none of either (``kernel_process_interval_baseline.json`` is
  empty): what a process spent between two looks is
  ``backend/core/process_cpu.py``, which sleeps for nothing.
"""
from __future__ import annotations

import ast
import functools
import json
import os
import subprocess
import sys
from collections import namedtuple
from pathlib import Path
from typing import Iterator, List, Set, Tuple

import pytest

from backend.core import system_telemetry as st

REPO = Path(__file__).resolve().parents[2]
BASELINE = Path(__file__).with_name("cpu_percent_baseline.json")
Times = namedtuple("Times", "user system idle iowait")
SEC = 1_000_000_000


def _capture(folder: Path, name: str, kernel_pid: int, samples) -> Path:
    path = folder / f"sovereign-{name}.jsonl"
    rows = [{"kind": "session_start", "kernel_pid": kernel_pid, "mono_ns": 0}]
    rows += [{"kind": "sample", "mono_ns": mono, "system": {"cpu_pct": pct}} for mono, pct in samples]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return path


def _view(folder: Path, now_ns: int, *, times=None, max_age_s: float = 10.0, pid: int = 4242):
    clock = {"now": now_ns}
    ticks = iter(times or [])
    v = st.SystemTelemetryView(place=lambda: (str(folder), max_age_s), kernel_pid=pid,
                               mono_ns=lambda: clock["now"], cpu_times=lambda: next(ticks))
    return v, clock


# -- the view ---------------------------------------------------------------------------------------

def test_the_observers_latest_fresh_sample_is_the_answer(tmp_path):
    _capture(tmp_path, "a", 4242, [(1 * SEC, 10.0), (5 * SEC, 62.5)])
    v, _ = _view(tmp_path, 6 * SEC)
    assert v.cpu_percent() == 62.5


def test_a_stale_sample_is_not_used_and_the_fallback_answers(tmp_path):
    _capture(tmp_path, "a", 4242, [(1 * SEC, 99.0)])
    v, _ = _view(tmp_path, 12 * SEC, times=[Times(10, 10, 80, 0), Times(40, 10, 100, 0)])
    assert v.cpu_percent(-1.0) == -1.0                                      # first own reading: nothing yet
    assert v.cpu_percent(-1.0) == 60.0                                      # 30 busy of 50: its own delta


def test_another_kernels_capture_is_not_read(tmp_path):
    _capture(tmp_path, "other", 1111, [(5 * SEC, 99.0)])
    v, _ = _view(tmp_path, 6 * SEC, times=[Times(1, 1, 8, 0)])
    assert v.cpu_percent(-1.0) == -1.0


def test_a_new_sample_is_seen_and_a_cut_or_half_written_line_is_skipped(tmp_path):
    path = _capture(tmp_path, "a", 4242, [(1 * SEC, 10.0)])
    v, clock = _view(tmp_path, 2 * SEC)
    assert v.cpu_percent() == 10.0
    with path.open("a") as f:
        f.write(json.dumps({"kind": "sample", "mono_ns": 3 * SEC, "system": {"cpu_pct": 20.0}}) + "\n")
        f.write(json.dumps({"kind": "fault", "mono_ns": 3 * SEC}) + "\n")
        f.write('{"kind": "sample", "mono_')                                # being written
    clock["now"] = 4 * SEC
    assert v.cpu_percent() == 20.0


def test_only_the_tail_is_read(tmp_path, monkeypatch):
    monkeypatch.setattr(st, "_TAIL_BYTES", 300)
    _capture(tmp_path, "a", 4242, [(i * SEC, float(i)) for i in range(1, 400)])
    v, _ = _view(tmp_path, 400 * SEC)
    assert v.cpu_percent() == 399.0


def test_a_long_capture_costs_one_tail_read(tmp_path, monkeypatch):
    _capture(tmp_path, "a", 4242, [(i * SEC, float(i % 100)) for i in range(1, 20000)])
    read = []

    class Spy:
        def __init__(self, stream):
            self._s = stream

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self._s.close()

        def read(self, *a):
            data = self._s.read(*a)
            read.append(len(data))
            return data

        def __getattr__(self, name):
            return getattr(self._s, name)
    monkeypatch.setattr(st, "open", lambda *a, **k: Spy(open(*a, **k)), raising=False)
    v, _ = _view(tmp_path, 20000 * SEC)
    assert v.cpu_percent() == float(19999 % 100)
    assert sum(read) <= st._TAIL_BYTES                                      # not the whole capture


def test_a_sample_without_cpu_falls_back(tmp_path):
    path = tmp_path / "sovereign-a.jsonl"
    path.write_text(json.dumps({"kind": "session_start", "kernel_pid": 4242}) + "\n"
                    + json.dumps({"kind": "sample", "mono_ns": SEC, "system": {"cpu_pct": None}}) + "\n")
    v, _ = _view(tmp_path, 2 * SEC, times=[Times(1, 0, 1, 0), Times(2, 0, 2, 0)])
    v.cpu_percent()
    assert v.cpu_percent() == 50.0


def test_the_fallback_is_this_views_own_and_counts_iowait_as_idle(tmp_path):
    v, _ = _view(tmp_path / "none", 0, times=[Times(0, 0, 0, 0), Times(25, 25, 40, 10), Times(25, 25, 40, 10)])
    v.cpu_percent()
    assert v.cpu_percent() == 50.0
    assert v.cpu_percent() == 50.0                                          # no time passed: the last answer


def test_an_observer_folder_that_is_gone_still_leaves_the_fallback(tmp_path):
    v, _ = _view(tmp_path / "removed", 0, times=[Times(0, 0, 10, 0), Times(5, 0, 15, 0)])
    v.cpu_percent()
    assert v.cpu_percent(-1.0) == 50.0


def test_no_observer_settings_and_a_failing_counter_never_raise():
    def broken():
        raise OSError("no counters")
    v = st.SystemTelemetryView(place=lambda: (None, 0.0), cpu_times=broken)
    assert v.cpu_percent(7.0) == 7.0


def test_the_shared_view_is_one():
    assert st.view() is st.view()


# -- the observer --------------------------------------------------------------------------------------

def test_the_observer_turns_tick_counters_into_system_cpu(monkeypatch):
    from backend.core.sovereign_observer import readings
    from backend.core.sovereign_observer.processes import Rates
    counts = iter([{"user": 100, "system": 50, "idle": 850, "nice": 0},
                   {"user": 160, "system": 70, "idle": 870, "nice": 0}])
    fake = type("B", (), {"cpu_ticks": staticmethod(lambda: next(counts))})()
    r = readings.Readings.__new__(readings.Readings)
    r._backend, r.rates = fake, Rates()
    assert r._cpu_pct(1.0) is None                                          # first sample: no span yet
    assert r._cpu_pct(2.0) == 80.0                                          # 80 busy of 100 ticks


def test_a_backend_without_tick_counters_gives_none():
    from backend.core.sovereign_observer import readings
    from backend.core.sovereign_observer.processes import Rates
    r = readings.Readings.__new__(readings.Readings)
    r._backend, r.rates = object(), Rates()
    assert r._cpu_pct(1.0) is None


def test_the_darwin_counters_are_cumulative_ticks():
    darwin = pytest.importorskip("backend.core.sovereign_observer.darwin")
    import sys
    if sys.platform != "darwin":
        pytest.skip("Mach counters")
    a = darwin.cpu_ticks()
    b = darwin.cpu_ticks()
    assert set(a) == {"user", "system", "idle", "nice"} and all(b[k] >= a[k] for k in a)


# -- the guard ---------------------------------------------------------------------------------------
# Every way a file's text can get hold of psutil's machine-wide reading is counted, called or not: a
# call; the function handed to whatever calls it later (to_thread, run_in_executor, partial); ``from
# psutil import cpu_percent``; ``getattr``; the module's own dict; the module under another name. A
# name that is only known while running (``getattr(psutil, name)``) is counted too: it cannot be
# shown not to be the reading. What no reading of the text can see is a module object passed in from
# another file.

_MODULE, _READING = "psutil", "cpu_percent"
_IMPORTERS = ("__import__", "import_module")
_ASSIGNS = (ast.Assign, ast.AnnAssign, ast.NamedExpr)


def _called(node: ast.AST) -> str:
    """The plain name of what a call calls: ``f(...)`` and ``x.f(...)`` are both ``f``."""
    func = node.func if isinstance(node, ast.Call) else None
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _is_module(node: ast.AST, modules: Set[str]) -> bool:
    """*node* is psutil itself: a name bound to it, or an import of it written as a call."""
    if isinstance(node, ast.Name):
        return node.id in modules
    first = node.args[0] if isinstance(node, ast.Call) and node.args else None
    return _called(node) in _IMPORTERS and isinstance(first, ast.Constant) and first.value == _MODULE


def _imported(tree: ast.AST) -> Tuple[Set[str], Set[str]]:
    """Names the file's imports bind to psutil, and names they bind to the reading itself."""
    modules, readings = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(a.asname or _MODULE for a in node.names
                           if a.name == _MODULE or (a.name.startswith(_MODULE + ".") and not a.asname))
        elif isinstance(node, ast.ImportFrom) and node.module == _MODULE and not node.level:
            readings.update(_READING if a.name == "*" else a.asname or a.name
                            for a in node.names if a.name in (_READING, "*"))
    return modules, readings


def _targets(node: ast.AST) -> Set[str]:
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    return {target.id for target in targets if isinstance(target, ast.Name)}


def _aliased(tree: ast.AST, modules: Set[str]) -> Set[str]:
    """*modules*, with every name assigned from one of them (``ps = psutil``), however long the chain."""
    assigned = [node for node in ast.walk(tree) if isinstance(node, _ASSIGNS) and node.value is not None]
    while True:
        more = {name for node in assigned if _is_module(node.value, modules) for name in _targets(node)} - modules
        if not more:
            return modules
        modules |= more


def _names_the_reading(node: ast.AST) -> bool:
    """A name given as a value: the reading's, or one only known while running."""
    return not isinstance(node, ast.Constant) or node.value == _READING


def _is_dict_of(node: ast.AST, modules: Set[str]) -> bool:
    """``psutil.__dict__`` or ``vars(psutil)``."""
    if isinstance(node, ast.Attribute):
        return node.attr == "__dict__" and _is_module(node.value, modules)
    return _called(node) == "vars" and len(node.args) == 1 and _is_module(node.args[0], modules)


def _is_reference(node: ast.AST, modules: Set[str], readings: Set[str]) -> bool:
    if isinstance(node, ast.Attribute):                                 # psutil.cpu_percent, called or handed on
        return node.attr == _READING and _is_module(node.value, modules)
    if isinstance(node, ast.Name):                                      # the name a from-import gave it
        return node.id in readings and isinstance(node.ctx, ast.Load)
    if isinstance(node, ast.ImportFrom):                                # the from-import itself
        return node.module == _MODULE and not node.level and any(a.name in (_READING, "*") for a in node.names)
    if isinstance(node, ast.Subscript):                                 # psutil.__dict__["cpu_percent"]
        return _is_dict_of(node.value, modules) and _names_the_reading(node.slice)
    if _called(node) == "getattr" and len(node.args) >= 2:              # getattr(psutil, "cpu_percent")
        return _is_module(node.args[0], modules) and _names_the_reading(node.args[1])
    return False


@functools.lru_cache(maxsize=4)
def _tree(source: str) -> ast.AST:
    return ast.parse(source)                                            # the kernel is read by three checks: parsed once


def references(source: str) -> int:
    """How many times *source* gets hold of psutil's machine-wide CPU reading."""
    tree = _tree(source)
    modules, readings = _imported(tree)
    modules = _aliased(tree, modules)
    return sum(1 for node in ast.walk(tree) if _is_reference(node, modules, readings))


def _counts() -> dict:
    found = {}
    for path in [REPO / "unified_supervisor.py", *sorted((REPO / "backend").rglob("*.py"))]:
        text = path.read_text(encoding="utf-8", errors="replace")
        if _MODULE not in text:                                         # no psutil, no reading of it
            continue
        try:
            n = references(text)
        except SyntaxError:
            continue
        if n:
            found[str(path.relative_to(REPO))] = n
    return found


def test_references_to_psutils_cpu_reading_only_go_down():
    baseline = json.loads(BASELINE.read_text())
    found = _counts()
    grew = {f: (baseline.get(f, 0), n) for f, n in found.items() if n > baseline.get(f, 0)}
    assert grew == {}, "read the machine's CPU with backend.core.system_telemetry.cpu_percent(), " \
                       f"not psutil.cpu_percent: {grew}"
    shrank = {f: (n, found.get(f, 0)) for f, n in baseline.items() if found.get(f, 0) < n}
    assert shrank == {}, f"fewer references than the baseline: lower {BASELINE.name} to match: {shrank}"


#: Sight's own files (moved with the sight work), and the one thread whose job is to wait for its reading.
_MAY_WAIT = ("backend/vision/", "backend/tests/", "backend/core/async_system_metrics.py", "backend/utils/async_io.py")


def _waits(call: ast.AST) -> bool:
    """A machine reading, called or handed on to be called, that sleeps for its answer."""
    if not isinstance(call, ast.Call):
        return False
    handed = [arg for arg in call.args if ast.unparse(arg).endswith(f"{_MODULE}.{_READING}")]
    func = call.func
    direct = isinstance(func, ast.Attribute) and func.attr == _READING and _MODULE in ast.unparse(func.value) \
        and not isinstance(func.value, ast.Call)
    if not (handed or direct):
        return False
    given = [k.value for k in call.keywords if k.arg == "interval"] + (call.args[:1] if direct else [])
    return any(not isinstance(value, ast.Constant) or bool(value.value) for value in given)


def waiting_reads(source: str) -> List[int]:
    return sorted(node.lineno for node in ast.walk(ast.parse(source)) if _waits(node))


def test_nothing_outside_sight_waits_for_the_machines_cpu_reading():
    found = {}
    for name in json.loads(BASELINE.read_text()):
        if not name.startswith(_MAY_WAIT):
            lines = waiting_reads((REPO / name).read_text(encoding="utf-8", errors="replace"))
            found.update({name: lines} if lines else {})
    assert found == {}, f"backend.core.system_telemetry.cpu_percent() answers at once: {found}"


@pytest.mark.parametrize("source, lines", [
    ("import psutil\npsutil.cpu_percent(interval=0.1)\n", [2]),
    ("import psutil\npsutil.cpu_percent(1)\n", [2]),
    ("import psutil as _psutil\n_psutil.cpu_percent(interval=wait)\n", [2]),
    ("import psutil\nto_thread(psutil.cpu_percent, interval=0.5)\n", [2]),
    ("import psutil\npsutil.cpu_percent(interval=0.1, percpu=True)\n", [2]),
    ("import psutil\npsutil.cpu_percent(interval=None)\n", []),
    ("import psutil\npsutil.cpu_percent()\n", []),
    ("import psutil\npsutil.Process(1).cpu_percent(interval=0.1)\n", []),
])
def test_a_reading_that_waits_is_seen_however_it_is_written(source, lines):
    assert waiting_reads(source) == lines


@pytest.mark.parametrize("module", [
    "jarvis_reload_manager", "minimal_to_full_upgrader", "resource_manager", "voice.resource_monitor",
    "core.swift_system_monitor", "api.monitoring_api"])
def test_a_program_started_inside_backend_still_has_the_reading(module):
    code = f"import importlib; importlib.import_module({module!r}).machine_cpu_percent()"
    ran = subprocess.run([sys.executable, "-c", code], cwd=REPO / "backend", timeout=120, capture_output=True, text=True,
                         env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"})
    assert ran.returncode == 0, ran.stderr[-400:]


def test_the_first_reading_of_a_program_is_a_real_one():
    code = ("from backend.core import system_telemetry as st; v = st.view(); "
            "raise SystemExit(0 if v._last_times is not None else 1)")
    assert subprocess.run([sys.executable, "-c", code], cwd=REPO, timeout=60).returncode == 0


def test_the_kernel_has_no_reference_to_psutils_cpu_reading_called_or_not():
    text = (REPO / "unified_supervisor.py").read_text(encoding="utf-8", errors="replace")
    assert references(text) == 0, "the kernel reads the one view: _system_telemetry.cpu_percent()"
    assert "unified_supervisor.py" not in json.loads(BASELINE.read_text())      # and no allowance to come back


def test_the_baseline_names_only_files_that_exist_and_never_the_one_reader():
    baseline = json.loads(BASELINE.read_text())
    assert all((REPO / name).is_file() and n > 0 for name, n in baseline.items())
    assert "backend/core/system_telemetry.py" not in baseline               # it reads cpu_times, its own window


@pytest.mark.parametrize("source, n", [
    ("import psutil\npsutil.cpu_percent()\n", 1),
    ("import psutil as p\np.cpu_percent(interval=0.1)\n", 1),
    ("def f():\n    import psutil as q\n    return q.cpu_percent(None)\n", 1),
    ("import psutil\npsutil.Process(1).cpu_percent()\n", 0),             # one process's own, not the machine's
    ("proc.cpu_percent()\n", 0),
    ("from backend.core import system_telemetry\nsystem_telemetry.cpu_percent()\n", 0),
    ("import psutil\nx = psutil.virtual_memory().percent  # psutil.cpu_percent is not read here\n", 0),
    ("cpu_percent = 3\nprint(cpu_percent)\n", 0),                          # a local of that name, no psutil
    ("from psutil import virtual_memory\nvirtual_memory()\n", 0),
    ("import psutil\ngetattr(psutil, 'virtual_memory')()\n", 0),
    ("import psutil._common as c\nc.cpu_percent\n", 0),                    # a submodule under its own name
])
def test_the_guard_counts_only_the_machine_reading(source, n):
    assert references(source) == n


# The kernel's own last five, and every other way round a count of calls.
_HANDED_ON = "import asyncio, psutil\nasync def f():\n    return await asyncio.to_thread(psutil.cpu_percent, 0.1)\n"


@pytest.mark.parametrize("source, n", [
    (_HANDED_ON, 1),
    ("import psutil\nasync def f(loop):\n    return await loop.run_in_executor(None, psutil.cpu_percent, 0.1)\n", 1),
    ("import functools, psutil\nread = functools.partial(psutil.cpu_percent, interval=0.1)\n", 1),
    ("import psutil\nread = psutil.cpu_percent\nread()\n", 1),             # kept under another name: the keeping counts
    ("from psutil import cpu_percent\n", 1),
    ("from psutil import cpu_percent as cp\ncp()\n", 2),                   # the import, and its use
    ("from psutil import *\ncpu_percent()\n", 2),
    ("import psutil\ngetattr(psutil, 'cpu_percent')()\n", 1),
    ("import psutil\ndef f(name):\n    return getattr(psutil, name)()\n", 1),   # not known until it runs: counted
    ("import psutil\npsutil.__dict__['cpu_percent']()\n", 1),
    ("import psutil\nvars(psutil)['cpu_percent']()\n", 1),
    ("import psutil\nps = psutil\nother = ps\nother.cpu_percent()\n", 1),
    ("import psutil\nif (ps := psutil):\n    ps.cpu_percent()\n", 1),
    ("__import__('psutil').cpu_percent()\n", 1),
    ("import importlib\nimportlib.import_module('psutil').cpu_percent()\n", 1),
    ("import importlib\nps = importlib.import_module('psutil')\nps.cpu_percent()\n", 1),
    ("import psutil.sensors\npsutil.cpu_percent()\n", 1),                  # importing a submodule binds psutil
])
def test_the_guard_sees_the_reading_however_it_is_reached(source, n):
    assert references(source) == n


def test_a_count_of_calls_alone_would_have_missed_the_kernels_five():
    tree = _tree(_HANDED_ON)
    calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == _READING]
    assert calls == [] and references(_HANDED_ON) == 1


# -- one process's reading never sleeps for an interval in the kernel -----------------------------------
# ``proc.cpu_percent()`` (or None, or 0) answers at once from the time since it was last asked. Any
# other interval sleeps that long in the caller, and one only known while running (a name, ``*args``,
# ``**options``) is counted: it cannot be shown to be none. The one view's own ``cpu_percent(default)``
# takes no interval.
#
# Only a call where the reading stands can be read for its interval. A reading that is merely named
# -- handed to ``asyncio.to_thread``, ``run_in_executor`` or ``functools.partial``, kept under another
# name, reached with ``getattr(proc, "cpu_percent")`` -- is called somewhere this text does not show,
# with whatever interval that place gives it (the kernel's last two were ``to_thread(proc.cpu_percent,
# 0.1)``, 2026-12-28). So every such mention is counted, with or without an interval beside it. What no
# reading of the text can see: ``getattr`` with a name only known while running.

_VIEW = "system_telemetry"
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
PROCESS_READS = Path(__file__).with_name("kernel_process_interval_baseline.json")


def _view_names(tree: ast.AST) -> Set[str]:
    """Names the file binds to the one view's module."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.update(a.asname or a.name for a in node.names if a.name == _VIEW)
        elif isinstance(node, ast.Import):
            names.update(a.asname for a in node.names if a.asname and a.name.endswith("." + _VIEW))
    return names


def _is_view(node: ast.AST, view: Set[str]) -> bool:
    return isinstance(node, ast.Name) and node.id in view


def _process_reading(node: ast.AST, view: Set[str]) -> bool:
    """``<something>.cpu_percent`` read, or ``getattr(<something>, "cpu_percent")``: the something not the view."""
    if isinstance(node, ast.Attribute):
        return node.attr == _READING and isinstance(node.ctx, ast.Load) and not _is_view(node.value, view)
    named = node.args[1] if _called(node) == "getattr" and len(node.args) >= 2 else None
    return isinstance(named, ast.Constant) and named.value == _READING and not _is_view(node.args[0], view)


def _sleeps_for_it(call: ast.Call) -> bool:
    """A reading called where it stands, with an interval: any but a written None or 0."""
    given = [word.value for word in call.keywords if word.arg in ("interval", None)] or call.args[:1]
    return bool(given) and not (isinstance(given[0], ast.Constant) and given[0].value in (None, 0))


def _owned(node: ast.AST, prefix: str = "") -> Iterator[Tuple[str, ast.AST]]:
    """(qualified name, function) of every function under *node*, outermost first."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, _FUNCTIONS):
            yield f"{prefix}{child.name}", child
            yield from _owned(child, f"{prefix}{child.name}.")
        elif isinstance(child, ast.ClassDef):
            yield from _owned(child, f"{prefix}{child.name}.")
        else:
            yield from _owned(child, prefix)


def sleeping_process_reads(source: str) -> List[str]:
    """The function each sleeping per-process read of *source* is in, once per read."""
    tree = _tree(source)
    view = _view_names(tree)
    calls = {id(node.func): node for node in ast.walk(tree) if isinstance(node, ast.Call)}
    owner = {id(node): "<module>" for node in ast.walk(tree) if _process_reading(node, view)
             and (id(node) not in calls or _sleeps_for_it(calls[id(node)]))}
    for name, function in _owned(tree):                                 # outermost first: the innermost stays
        owner.update({id(node): name for node in ast.walk(function) if id(node) in owner})
    return sorted(owner.values())


def test_the_kernels_sleeping_per_process_reads_only_go_down():
    text = (REPO / "unified_supervisor.py").read_text(encoding="utf-8", errors="replace")
    kept = json.loads(PROCESS_READS.read_text())
    assert sleeping_process_reads(text) == sorted(kept), \
        "what a process spent between two looks is backend/core/process_cpu.py (look, then since); " \
        f"a read that went away lowers {PROCESS_READS.name}"


def test_the_kernel_has_no_sleeping_per_process_read_left():
    assert json.loads(PROCESS_READS.read_text()) == []


_WHERE_THE_KERNEL_SLEPT = [                                             # the four of 2026-12-28, as written then
    ("ComprehensiveZombieCleanup._discover_from_ports", "cpu_percent=proc.cpu_percent(interval=0.05),"),
    ("ComprehensiveZombieCleanup._discover_zombies_by_heuristics",
     "cpu_percent = psutil.Process(pid).cpu_percent(interval=0.05)"),
    ("IntelligentKernelTakeover._verify_kernel_health", "info.cpu_percent = await asyncio.to_thread(proc.cpu_percent, 0.1)"),
    ("IntelligentKernelTakeover._verify_kernel_health", "cpu = await asyncio.to_thread(proc.cpu_percent, 0.2)"),
]


@pytest.mark.parametrize("where, line", _WHERE_THE_KERNEL_SLEPT)
def test_each_read_the_kernel_slept_for_is_seen_where_it_stood(where, line):
    owner, _, method = where.partition(".")
    line = line.replace("cpu_percent=proc", "x = proc").rstrip(",")
    source = f"class {owner}:\n    async def {method}(self, proc, pid, info):\n        {line}\n"
    assert sleeping_process_reads(source) == [where]


_IN_A_SWEEP = "class Sweep:\n    def look(self, proc):\n        return proc.cpu_percent(interval=0.05)\n"


@pytest.mark.parametrize("source, names", [
    (_IN_A_SWEEP, ["Sweep.look"]),
    ("import psutil\ndef f(pid):\n    return psutil.Process(pid).cpu_percent(0.1)\n", ["f"]),
    ("def f(proc, wait):\n    return proc.cpu_percent(interval=wait)\n", ["f"]),          # not known until it runs
    ("def f(proc, wait):\n    return proc.cpu_percent(wait)\n", ["f"]),
    ("def f(p):\n    return p.cpu_percent(1) + p.cpu_percent(interval=2)\n", ["f", "f"]),
    ("async def f(p):\n    def inner():\n        return p.cpu_percent(0.5)\n    return inner\n", ["f.inner"]),
    ("class A:\n    class B:\n        async def f(self, p):\n            return p.cpu_percent(0.5)\n", ["A.B.f"]),
    ("x = proc.cpu_percent(0.5)\n", ["<module>"]),
    ("from somewhere import system_telemetry\nx = other.cpu_percent(0.5)\n", ["<module>"]),
    ("import somewhere.other as view\nx = view.cpu_percent(0.5)\n", ["<module>"]),      # another module, renamed
    ("def f(proc, options):\n    return proc.cpu_percent(**options)\n", ["f"]),
    ("def f(proc, given):\n    return proc.cpu_percent(*given)\n", ["f"]),
    ("def f(proc):\n    return getattr(proc, 'cpu_percent')(0.5)\n", ["f"]),
    ("def f(proc):\n    return getattr(proc, 'cpu_percent', None)(interval=0.5)\n", ["f"]),
])
def test_a_per_process_read_with_an_interval_is_named_by_its_function(source, names):
    assert sleeping_process_reads(source) == names


@pytest.mark.parametrize("mention", [
    "asyncio.to_thread(proc.cpu_percent, 0.1)", "asyncio.to_thread(proc.cpu_percent, interval=0.1)",
    "asyncio.to_thread(proc.cpu_percent)", "asyncio.to_thread(proc.cpu_percent, None)",
    "loop.run_in_executor(None, proc.cpu_percent, wait)", "loop.run_in_executor(executor, proc.cpu_percent)",
    "functools.partial(proc.cpu_percent, interval=0.5)", "functools.partial(proc.cpu_percent, 0.5)",
    "functools.partial(proc.cpu_percent)", "pool.submit(proc.cpu_percent, 0)", "pool.submit(fn=proc.cpu_percent)",
    "proc.cpu_percent", "[proc.cpu_percent]", "lambda: proc.cpu_percent", "(read := proc.cpu_percent)",
    "getattr(proc, 'cpu_percent')", "asyncio.to_thread(getattr(proc, 'cpu_percent'), 0.1)",
    "getattr(psutil.Process(pid), 'cpu_percent', None)",
])
def test_a_per_process_reading_named_for_something_else_to_call_is_counted(mention):
    assert sleeping_process_reads(f"def f(proc, wait, pid):\n    return {mention}\n") == ["f"]


def test_each_reading_handed_over_is_counted_once():
    source = "def f(a, b):\n    return pool.submit(a.cpu_percent, 1), pool.submit(b.cpu_percent, 2)\n"
    assert sleeping_process_reads(source) == ["f", "f"]
    assert sleeping_process_reads("def f(p):\n    read = p.cpu_percent\n    return read(0.5)\n") == ["f"]


@pytest.mark.parametrize("call", [
    "proc.cpu_percent()", "proc.cpu_percent(None)", "proc.cpu_percent(0)", "proc.cpu_percent(interval=None)",
    "proc.cpu_percent(interval=0)", "proc.cpu_percent(interval=0.0)", "getattr(proc, 'cpu_percent')()",
    "getattr(proc, 'cpu_percent')(interval=None)", "proc.cpu_times()", "cpu_percent(0.5)",
    "getattr(proc, 'cpu_times')", "getattr(proc, name)", "getattr(proc)", "setattr(proc, 'cpu_percent', 1)",
    "asyncio.to_thread(proc.cpu_times, 0.1)", "info.cpu_percent_seen",
])
def test_a_per_process_read_that_answers_at_once_is_left_alone(call):
    assert sleeping_process_reads(f"def f(proc, options):\n    return {call}\n") == []


@pytest.mark.parametrize("bound", [
    "from backend.core import system_telemetry", "from backend.core import system_telemetry as view",
    "import backend.core.system_telemetry as view",
])
def test_the_views_own_reading_takes_a_default_and_is_no_interval(bound):
    name = bound.split()[-1]
    assert sleeping_process_reads(f"{bound}\nx = {name}.cpu_percent(5.0)\ny = {name}.cpu_percent(default=1.0)\n") == []
    assert sleeping_process_reads(f"{bound}\nx = asyncio.to_thread({name}.cpu_percent, 5.0)\n") == []
    assert sleeping_process_reads(f"{bound}\nx = getattr({name}, 'cpu_percent')(5.0)\n") == []


def test_a_field_written_under_the_readings_name_is_no_reading():
    assert sleeping_process_reads("def f(info, seen):\n    info.cpu_percent = seen\n") == []
