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
* the guard: direct ``psutil.cpu_percent`` calls only ever go down
  (``cpu_percent_baseline.json``); the kernel has none left.
"""
from __future__ import annotations

import ast
import json
from collections import namedtuple
from pathlib import Path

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

def _psutil_names(tree: ast.AST) -> set:
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.asname or a.name for a in node.names if a.name == "psutil")
    return names


def direct_calls(source: str) -> int:
    tree = ast.parse(source)
    names = _psutil_names(tree)
    return sum(1 for node in ast.walk(tree)
               if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
               and node.func.attr == "cpu_percent" and isinstance(node.func.value, ast.Name)
               and node.func.value.id in names)


def _counts() -> dict:
    found = {}
    for path in [REPO / "unified_supervisor.py", *sorted((REPO / "backend").rglob("*.py"))]:
        text = path.read_text(encoding="utf-8", errors="replace")
        if "cpu_percent" not in text:
            continue
        try:
            n = direct_calls(text)
        except SyntaxError:
            continue
        if n:
            found[str(path.relative_to(REPO))] = n
    return found


def test_direct_cpu_percent_calls_only_go_down():
    baseline = json.loads(BASELINE.read_text())
    found = _counts()
    grew = {f: (baseline.get(f, 0), n) for f, n in found.items() if n > baseline.get(f, 0)}
    assert grew == {}, "read the machine's CPU with backend.core.system_telemetry.cpu_percent(), " \
                       f"not psutil.cpu_percent: {grew}"
    shrank = {f: (n, found.get(f, 0)) for f, n in baseline.items() if found.get(f, 0) < n}
    assert shrank == {}, f"fewer direct calls than the baseline: lower {BASELINE.name} to match: {shrank}"
    assert "unified_supervisor.py" not in found                             # the kernel reads the one view


@pytest.mark.parametrize("source, n", [
    ("import psutil\npsutil.cpu_percent()\n", 1),
    ("import psutil as p\np.cpu_percent(interval=0.1)\n", 1),
    ("def f():\n    import psutil as q\n    return q.cpu_percent(None)\n", 1),
    ("import psutil\npsutil.Process(1).cpu_percent()\n", 0),             # one process's own, not the machine's
    ("proc.cpu_percent()\n", 0),
    ("from backend.core import system_telemetry\nsystem_telemetry.cpu_percent()\n", 0),
])
def test_the_guard_counts_only_the_machine_reading(source, n):
    assert direct_calls(source) == n
