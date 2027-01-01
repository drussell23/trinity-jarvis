"""The observer never starts a child, imports only the standard library,
and its captures read back; the kernel starts it before its heavy imports."""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

from backend.core import state_dirs
from backend.core.sovereign_observer import launch, report

from .conftest import private, quick

REPO = Path(__file__).resolve().parents[3]
PACKAGE = REPO / "backend" / "core" / "sovereign_observer"

#: A whole recording under an audit hook: every way Python starts a process.
_PROBE = r'''
import importlib.util, json, os, sys, threading
FORKS = {"os.fork", "os.forkpty", "os.posix_spawn", "os.spawn", "os.exec", "os.system", "subprocess.Popen",
         "pty.spawn", "os.startfile"}
started = []
sys.addaudithook(lambda event, args: event in FORKS and started.append(event))
here = sys.argv[1]
spec = importlib.util.spec_from_file_location("sovereign_observer", here + "/__init__.py", submodule_search_locations=[here])
package = importlib.util.module_from_spec(spec); sys.modules["sovereign_observer"] = package; spec.loader.exec_module(package)
from sovereign_observer import platform_backend, settings
from sovereign_observer.capture import Capture
from sovereign_observer.observer import Observer
from sovereign_observer.protocol import STOP
s = settings.parse(json.loads(sys.argv[2]))
control_r, control_w = os.pipe()
threading.Timer(float(sys.argv[3]), lambda: os.write(control_w, STOP)).start()
capture = Capture(s.out_dir, s.max_active_mb, s.max_capture_files, s.max_capture_total_mb)
capture.open()
backend, _why = platform_backend.load()
ended = Observer(s, backend, capture, kernel_pid=os.getppid(), control_fd=control_r).run()
capture.close()
third_party = sorted(name for name in sys.modules if name.split(".")[0] in ("backend", "yaml", "psutil", "numpy"))
print(json.dumps({"forks": started, "ended": ended, "third_party": third_party}))
'''



def _has_backend() -> bool:
    from backend.core.sovereign_observer import platform_backend
    return platform_backend.load()[0] is not None


needs_backend = pytest.mark.skipif(not _has_backend(), reason="needs an observer backend for this OS")


@needs_backend
def test_a_whole_recording_starts_no_process_and_imports_only_the_standard_library(tmp_path):
    from backend.core.sovereign_observer.settings import handover
    s = quick(tmp_path)
    done = subprocess.run([sys.executable, "-I", "-S", "-c", _PROBE, str(PACKAGE), json.dumps(handover(s)), "1.0"],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    said = json.loads(done.stdout)
    assert said == {"forks": [], "ended": "stopped", "third_party": []}
    rows = [json.loads(line) for path in tmp_path.glob("sovereign-*.jsonl") for line in open(path)]
    taken = [row for row in rows if row["kind"] == "sample"]
    assert [f"{row['reading']}: {row['error']}" for row in rows if row["kind"] == "fault"] == []
    assert len(taken) >= 5
    assert {"procs", "system", "power", "libs", "context"} <= set(taken[0])


@needs_backend
def test_publishing_the_verdict_starts_no_process_and_imports_only_the_standard_library(tmp_path):
    from backend.core import policy_file
    from backend.core.sovereign_observer import verdict
    from backend.core.sovereign_observer.settings import handover
    where = tmp_path / "runtime" / "state.json"
    s = quick(tmp_path, state=dict(policy_file.section("memory_sovereign")["state"]), state_path=str(where))
    done = subprocess.run([sys.executable, "-I", "-S", "-c", _PROBE, str(PACKAGE), json.dumps(handover(s)), "1.0"],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"forks": [], "ended": "stopped", "third_party": []}
    rows = [json.loads(line) for path in tmp_path.glob("sovereign-*.jsonl") for line in open(path)]
    assert [f"{row['reading']}: {row['error']}" for row in rows if row["kind"] == "fault"] == []
    state = verdict.decode(where.read_text())
    assert state.generation_seq == len([row for row in rows if row["kind"] == "sample"])
    from backend.core.sovereign_observer import platform_backend
    assert state.writer_boot_session_uuid == platform_backend.load()[0].boot_session() != ""    # each OS's own id
    assert state.available_headroom_mb > 0
    assert private(where)


def test_the_kernel_starts_the_observer_before_its_heavy_imports_and_stops_it_before_the_reap():
    kernel = (REPO / "unified_supervisor.py").read_text(encoding="utf-8")
    start = kernel.index("from backend.core.sovereign_observer.launch import start as _start_observer")
    assert start < kernel.index("\nimport asyncio\n") and start < kernel.index("\nimport argparse\n")
    assert kernel.index("start_session_log(\"supervisor\")") < start
    end = kernel[kernel.index("def _end_own_children() -> None:"):]
    assert end.index("stop_observer()") < end.index("reap_mine()")
    assert kernel.count("_end_own_children()") == 2                     # defined once, called once


def test_the_launcher_keeps_captures_and_the_lock_in_private_state_folders(tmp_path, monkeypatch):
    dirs = state_dirs.StateDirs(config_dir=tmp_path / "c", data_dir=tmp_path / "d", cache_dir=tmp_path / "k",
                                models_dir=tmp_path / "m", log_dir=tmp_path / "l", runtime_dir=tmp_path / "r",
                                layout=state_dirs.EXPLICIT, root=None, why="test")
    monkeypatch.setattr(state_dirs, "get", lambda: dirs)
    s = launch.configured()
    assert s.out_dir == str(tmp_path / "d" / "memory" / "observer")
    assert s.lock_path == str(tmp_path / "r" / "locks" / "sovereign_observer.lock")
    assert s.state_path == str(tmp_path / "r" / "memory" / "sovereign_state.json") and s.state
    for folder in (tmp_path / "d", tmp_path / "d" / "memory", Path(s.out_dir), Path(s.lock_path).parent,
                   Path(s.state_path).parent):
        assert private(folder, 0o700)


# -- the report ------------------------------------------------------------------

def _capture(tmp_path, end=True):
    rows = [{"kind": "session_start", "t": 100.0},
            {"kind": "sample", "t": 100.0, "since_s": 0.0, "why": "first",
             "procs": [{"pid": 1, "role": "kernel", "footprint_mb": 100.0, "peak_footprint_mb": 100.0,
                        "cpu_ms_per_s": None, "pageins_per_s": None},
                       {"pid": 2, "role": "sampler", "footprint_mb": 850.0, "peak_footprint_mb": 850.0}],
             "system": {"free_pct": 40, "pressure_level": 1, "swap_used_mb": 10.0},
             "libs": [{"pid": 1, "role": "kernel", "families": ["torch"], "mapped_files": 900}],
             "context": [{"app": "Safari", "footprint_mb": 700.0}]},
            {"kind": "sample", "t": 160.0, "since_s": 60.0, "why": "pressure",
             "procs": [{"pid": 1, "role": "kernel", "footprint_mb": 900.0, "peak_footprint_mb": 950.0,
                        "cpu_ms_per_s": 40.0, "pageins_per_s": 300.0}],
             "system": {"free_pct": 20, "pressure_level": 4, "swap_used_mb": 900.0}},
            "torn {",
            {"kind": "fault", "t": 160.0, "reading": "power", "count": 1, "error": "OSError: no"}]
    if end:
        rows.append({"kind": "session_end", "t": 161.0, "ended": "crashed", "samples": 2,
                     "survivors": [{"pid": 7, "role": "kernel/ffmpeg", "footprint_mb": 50.0}],
                     "faults": {"power": 1}})
    path = tmp_path / "sovereign-x.jsonl"
    lines = [row if isinstance(row, str) else json.dumps(row) for row in rows]
    path.write_text("".join(line + "\n" for line in lines) + '{"kind": "sam', encoding="utf-8")
    return str(path)


def test_a_capture_reads_back_as_a_report(tmp_path, capsys):
    assert report.main([_capture(tmp_path)]) == 0
    text = capsys.readouterr().out
    assert "1.0 minutes, 5 rows" in text and "peak total JARVIS footprint: 900.0 MB" in text
    assert re.search(r"kernel\s+900\.0\s+500\.0\s+900\.0\s+950\.0\s+40\.0\s+300\.0", text)
    assert re.search(r"sampler\s+850\.0", text)
    assert re.search(r"highest pressure level.*4\.0", text) and re.search(r"under pressure %\s+50\.0", text)
    assert re.search(r"pressure\s+1", text) and re.search(r"kernel\s+1\s+torch\s+900", text)
    assert re.search(r"Safari\s+700\.0", text)
    assert "Ended: crashed after 2 samples" in text and "kernel/ffmpeg (pid 7, 50.0 MB)" in text
    assert "reading 'power' failed 1 time(s)" in text and "last power fault: OSError: no" in text


def test_a_capture_without_an_end_says_so(tmp_path, capsys):
    report.main([_capture(tmp_path, end=False)])
    assert "Ended: no end row" in capsys.readouterr().out


def test_an_empty_capture_and_a_bad_call(tmp_path, capsys):
    empty = tmp_path / "e.jsonl"
    empty.write_text("")
    assert report.report(report.load(str(empty)), "e").startswith("e: no rows\n\nEach JARVIS")
    assert report.main([]) == 2
    rows = [{"kind": "sample", "t": 1.0, "since_s": 0.0, "why": "first"}]
    text = report.report(rows, "p")
    assert "The machine\n  nothing recorded" in text and "peak total JARVIS footprint: -" in text


def test_quantile_and_show():
    assert report.quantile([], 0.5) is None and report.quantile([3.0, 1.0, 2.0], 0.5) == 2.0
    assert report.quantile([1.0, 2.0], 1.0) == 2.0 and report.quantile([1.0, 2.0], 0.0) == 1.0
    assert report.show(None) == "-" and report.show(2) == "2" and report.show(2.25) == "2.2"
