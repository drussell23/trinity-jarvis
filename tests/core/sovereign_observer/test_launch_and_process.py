"""The real thing: the kernel's launcher, the observer process, the pipes.

Every process started, signalled or killed here is the test's own: the
observer it launches and Python sleepers standing in for a kernel."""
from __future__ import annotations

import contextlib
import glob
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from backend.core.sovereign_observer import entry, launch, lock, platform_backend
from backend.core.sovereign_observer.protocol import EXIT_BAD_SETTINGS, EXIT_DUPLICATE, EXIT_NO_BACKEND
from backend.core.sovereign_observer.settings import handover

from .conftest import MARK, gone, quick, sleeper, wait_gone

pytestmark = [pytest.mark.skipif(platform_backend.load()[0] is None, reason="needs an observer backend for this OS"),
              pytest.mark.usefixtures("no_launch_state")]

def test_this_os_stop_signals_are_the_only_ones_asked_for(tmp_path, monkeypatch):
    """Windows has no SIGHUP: naming it ended the observer as it started."""
    monkeypatch.delattr(entry.signal, "SIGHUP", raising=False)
    monkeypatch.setattr(entry.signal, "SIGBREAK", entry.signal.SIGINT, raising=False)
    asked = []
    monkeypatch.setattr(entry.signal, "signal", lambda number, _handler: asked.append(number))
    monkeypatch.setattr(entry, "Observer", lambda *a, **k: type("Ran", (), {"run": lambda self: None})())
    assert entry.observe(quick(tmp_path), backend=object()) == 0
    assert asked == [entry.signal.SIGTERM, entry.signal.SIGINT, entry.signal.SIGINT]


@pytest.mark.skipif(not hasattr(signal, "SIGHUP"), reason="Windows has no SIGHUP")
def test_a_closed_terminal_ends_the_observer_too(tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(entry.signal, "signal", lambda number, _handler: asked.append(number))
    monkeypatch.setattr(entry, "Observer", lambda *a, **k: type("Ran", (), {"run": lambda self: None})())
    entry.observe(quick(tmp_path), backend=object())
    assert signal.SIGHUP in asked


def test_the_running_observers_control_pipe_never_waits(tmp_path, monkeypatch):
    made, real = [], launch._never_wait
    monkeypatch.setattr(launch, "_never_wait", lambda fd: (made.append(fd), real(fd)))
    launch.start(quick(tmp_path), adopt=NO_LEDGER)
    assert made == [launch._running["control"]]
    launch.stop()


def test_a_full_pipe_never_holds_the_kernel():
    reads, writes = os.pipe()
    try:
        launch._never_wait(writes)
        sent = 0
        with contextlib.suppress(OSError):              # full: an error on POSIX, nothing written on Windows
            while (now := os.write(writes, b"x" * 512)) and sent < 1 << 22:
                sent += now
        assert 0 < sent < 1 << 22
    finally:
        os.close(reads)
        os.close(writes)


NO_LEDGER = lambda pid: "test: not in the ledger"  # noqa: E731


def _rows(tmp_path):
    return [json.loads(line) for path in sorted(glob.glob(str(tmp_path / "sovereign-*.jsonl"))) for line in open(path)]


def _following(kernel_pid):
    def make(s, ready_fd, control_fd):
        argv = launch.command(s, ready_fd, control_fd)
        argv[argv.index("--kernel-pid") + 1] = str(kernel_pid)
        return argv
    return make


def test_start_returns_only_once_sample_zero_is_on_disk_then_stop_ends_it(tmp_path):
    before = time.monotonic_ns()
    said = launch.start(quick(tmp_path), adopt=NO_LEDGER)
    marks = [row["mono_ns"] for row in _rows(tmp_path)]
    assert before < marks[0] <= marks[-1] <= time.monotonic_ns() and marks == sorted(marks)   # one clock
    assert said.startswith("observer ") and "recording" in said, said
    rows = _rows(tmp_path)
    assert [r["kind"] for r in rows[:2]] == ["session_start", "sample"] and rows[1]["why"] == "first"
    observer = launch._running["proc"].pid
    if hasattr(os, "getsid"):                                           # Windows: a process group of its own
        assert os.getsid(observer) == observer != os.getsid(0)          # a session of its own
    assert rows[0]["kernel_pid"] == os.getpid() and rows[0]["observer_pid"] == launch._running["proc"].pid
    pid = launch._running["proc"].pid
    started = time.monotonic()
    assert launch.stop() == f"observer {pid} stopped (0)"
    assert time.monotonic() - started < 2 and gone(pid)
    assert _rows(tmp_path)[-1]["ended"] == "stopped" and _rows(tmp_path)[-2]["why"] == "final"
    assert launch.stop() == "no observer"


def test_the_observer_holds_the_lock_and_says_whose_it_is(tmp_path):
    launch.start(quick(tmp_path), adopt=NO_LEDGER)
    who = lock.holder(str(tmp_path / "observer.lock"))
    assert who == {"observer_pid": launch._running["proc"].pid, "kernel_pid": os.getpid()}
    launch.stop()
    assert lock.holder(str(tmp_path / "observer.lock")) is None


def test_an_observer_that_is_never_ready_is_ended_and_boot_goes_on(tmp_path):
    made = []
    def silent(s, ready_fd, control_fd):
        made.append(1)
        return [sys.executable, "-c", "import time; time.sleep(60)"]
    started = time.monotonic()
    said = launch.start(quick(tmp_path, observer_ready_timeout_ms=300.0), make=silent, adopt=NO_LEDGER)
    assert 0.25 < time.monotonic() - started < 3
    assert "was not ready within 300 ms; JARVIS boots without it" in said and made == [1]
    assert launch._running == {}
    pid = int(said.split()[1])
    assert wait_gone(pid, 5)


@pytest.mark.parametrize("code, reason", [(EXIT_DUPLICATE, "another observer holds the lock"),
                                          (EXIT_NO_BACKEND, "this OS has no observer backend yet"),
                                          (42, "unexpected")])
def test_an_observer_that_exits_before_ready_says_why(tmp_path, code, reason):
    def quits(s, ready_fd, control_fd):
        return [sys.executable, "-c", f"import sys; sys.exit({code})"]
    said = launch.start(quick(tmp_path), make=quits, adopt=NO_LEDGER)
    assert f"exited ({code}: {reason}) before it was ready" in said and launch._running == {}


def test_a_failure_to_start_is_said_and_never_raised(tmp_path):
    def broken(s, ready_fd, control_fd):
        return ["/nonexistent/python"]
    said = launch.start(quick(tmp_path), make=broken, adopt=NO_LEDGER)
    assert said.startswith("not started (FileNotFoundError") and said.endswith("JARVIS boots without it")


@pytest.mark.parametrize("changes, said", [
    ({"enabled": False}, "off (memory_sovereign.observer.enabled is false)"),
    ({"backend": "swift_native", "fallback_backend": "none"}, "backend swift_native is not built yet"),
])
def test_the_policy_can_keep_it_off(tmp_path, changes, said):
    made = []
    assert launch.start(quick(tmp_path, **changes), make=lambda *a: made.append(a) or [], adopt=NO_LEDGER) == said
    assert made == []


def test_an_os_without_a_backend_starts_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(platform_backend, "load", lambda platform="": (None, "no backend here"))
    made = []
    assert launch.start(quick(tmp_path), make=lambda *a: made.append(a) or [], adopt=NO_LEDGER) == "no backend here"
    assert made == []


def test_an_observer_started_by_hand_is_never_doubled(tmp_path):
    held = lock.hold(str(tmp_path / "observer.lock"), {"observer_pid": 4242, "kernel_pid": None})
    made = []
    try:
        said = launch.start(quick(tmp_path), make=lambda *a: made.append(a) or [], adopt=NO_LEDGER)
    finally:
        os.close(held)
    assert said == "observer 4242, started by hand, is already recording; it follows this kernel by its role"
    assert made == []
    held = lock.hold(str(tmp_path / "observer.lock"), {"observer_pid": 4242, "kernel_pid": None})
    try:                                                                    # settled: no fallback is tried
        said = launch.start(quick(tmp_path, fallback_backend="swift_native"), adopt=NO_LEDGER)
    finally:
        os.close(held)
    assert said.endswith("by its role")


def _holding_child(tmp_path, seconds):
    code = (f"import sys, time; sys.path.insert(0, {os.getcwd()!r}); "
            "from backend.core.sovereign_observer import lock; import os; "
            f"fd = lock.hold({str(tmp_path / 'observer.lock')!r}, {{'observer_pid': os.getpid(), 'kernel_pid': 1}}); "
            f"print('held', flush=True); time.sleep({seconds})")
    child = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE)
    assert child.stdout.readline().strip() == b"held"
    return child


def test_a_previous_kernels_observer_is_waited_for_until_it_exits(tmp_path):
    child = _holding_child(tmp_path, 0.4)
    started = time.monotonic()
    said = launch.start(quick(tmp_path), adopt=NO_LEDGER)
    assert "recording" in said and time.monotonic() - started >= 0.3
    child.wait()
    launch.stop()


def test_a_previous_kernels_observer_that_stays_is_left_alone(tmp_path):
    child = _holding_child(tmp_path, 30)
    try:
        said = launch.start(quick(tmp_path, observer_ready_timeout_ms=200.0), adopt=NO_LEDGER)
        assert said == f"observer {child.pid} of kernel 1 still holds the lock; this boot is not recorded"
        assert child.poll() is None
    finally:
        child.kill()
        child.wait()


def test_the_observer_itself_refuses_to_run_twice(tmp_path):
    s = quick(tmp_path)
    held = lock.hold(s.lock_path, {"observer_pid": 1})
    try:
        assert entry.observe(s) == EXIT_DUPLICATE
    finally:
        os.close(held)
    assert glob.glob(str(tmp_path / "sovereign-*")) == []


def test_bad_settings_and_no_backend_are_exit_codes(tmp_path, monkeypatch):
    assert entry.cli(["--settings", json.dumps({"enabled": True})]) == EXIT_BAD_SETTINGS
    for out_dir, lock_path in (("", str(tmp_path / "l")), ("rel", str(tmp_path / "l")), (str(tmp_path), "")):
        raw = {**handover(quick(tmp_path)), "out_dir": out_dir, "lock_path": lock_path}
        assert entry.cli(["--settings", json.dumps(raw)]) == EXIT_BAD_SETTINGS
    assert not list(tmp_path.glob("sovereign-*")) and not os.path.exists("rel")
    monkeypatch.setattr(platform_backend, "load", lambda platform="": (None, "none"))
    assert entry.observe(quick(tmp_path)) == EXIT_NO_BACKEND


def test_a_crashed_kernel_gets_a_bounded_tail_naming_what_it_left_and_the_observer_exits(tmp_path):
    kernel = subprocess.Popen([sys.executable, "-c",
                               "import subprocess, sys, time; "
                               f"c = subprocess.Popen([sys.executable, '-c', 'import sys; sys.stdin.read()', '{MARK}-child'], "
                               "stdin=sys.stdin); "
                               "print(c.pid, flush=True); time.sleep(60)", MARK],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    orphan = int(kernel.stdout.readline())
    try:
        said = launch.start(quick(tmp_path, postmortem_tail_s=0.8), make=_following(kernel.pid), adopt=NO_LEDGER)
        observer = launch._running["proc"]
        kernel.kill()
        kernel.wait()
        started = time.monotonic()
        observer.wait(10)
        assert 0.7 < time.monotonic() - started < 5, said
        end = _rows(tmp_path)[-1]
        assert end["ended"] == "crashed"
        assert [s["pid"] for s in end["survivors"]] == [orphan] and end["survivors"][0]["role"].startswith("kernel")
        assert gone(observer.pid)
    finally:
        kernel.stdin.close()                                            # the child it left ends here
        assert wait_gone(orphan, 10)
        launch._running.clear()


def test_an_observer_deaf_to_stop_is_left_to_the_ledger_after_the_wait(tmp_path):
    def deaf(s, ready_fd, control_fd):
        return [sys.executable, "-c", f"import os, sys, time; sys.path.insert(0, {os.getcwd()!r}); "
                "from backend.core.sovereign_observer.entry import descriptor; "
                f"os.write(descriptor({ready_fd}, os.O_WRONLY), b'R'); time.sleep(60)"]
    said = launch.start(quick(tmp_path, stop_wait_ms=200.0), make=deaf, adopt=NO_LEDGER)
    proc = launch._running["proc"]
    started = time.monotonic()
    assert launch.stop() == f"observer {proc.pid} still finishing; the children's ledger ends it"
    assert time.monotonic() - started < 2
    proc.kill()
    proc.wait()


def test_the_observer_reads_its_settings_as_the_launcher_hands_them(tmp_path):
    s = quick(tmp_path)
    argv = launch.command(s, 7, 8)
    assert argv[:3] == [sys.executable, "-I", "-S"] and argv[3].endswith(os.path.join("sovereign_observer", "__main__.py"))
    assert json.loads(argv[argv.index("--settings") + 1]) == handover(s)
    assert argv[argv.index("--ready-fd") + 1] == "7" and argv[argv.index("--control-fd") + 1] == "8"


def test_the_launched_observer_is_written_in_the_childrens_ledger(tmp_path):
    adopted = []
    said = launch.start(quick(tmp_path), adopt=lambda pid: adopted.append(pid) or "ledgered")
    assert adopted == [launch._running["proc"].pid] and said.endswith("(ledgered)")
    launch.stop()


@pytest.mark.skipif(sys.platform == "win32", reason="Windows ends a process outright; nothing can catch it")
def test_a_terminated_observer_takes_its_final_sample(tmp_path):
    launch.start(quick(tmp_path), adopt=NO_LEDGER)
    proc = launch._running.pop("proc")
    os.close(launch._running.pop("control"))
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(10) == 0
    assert _rows(tmp_path)[-2]["why"] == "final" and _rows(tmp_path)[-1]["ended"] == "stopped"


def test_a_kernel_that_simply_returns_still_stops_its_observer(tmp_path):
    from backend.core.sovereign_observer.settings import handover
    code = ("import json, sys; sys.path.insert(0, sys.argv[1]); "
            "from backend.core.sovereign_observer import launch; "
            "from backend.core.sovereign_observer.settings import parse; "
            "print(launch.start(parse(json.loads(sys.argv[2])), adopt=lambda pid: 'x'), flush=True)")
    done = subprocess.run([sys.executable, "-c", code, os.getcwd(), json.dumps(handover(quick(tmp_path)))],
                          capture_output=True, text=True, timeout=60)
    assert "recording" in done.stdout, done.stderr
    assert _rows(tmp_path)[-1]["ended"] == "stopped"                    # atexit said STOP


def test_the_real_ledger_step_records_an_owned_telemetry_child(monkeypatch):
    from backend.core import owned_process
    recorded = []
    class Ledger:
        def record(self, pid, *, owned, purpose=""):
            recorded.append((pid, owned, purpose))
            return object() if pid == 1 else None
    monkeypatch.setattr(owned_process, "child_ledger", lambda: Ledger())
    assert launch._adopted(1) == "in the children's ledger"
    assert launch._adopted(2) == "not in the children's ledger"
    assert recorded == [(1, True, "telemetry_observer"), (2, True, "telemetry_observer")]


def test_an_unbuilt_backend_falls_back_in_one_line(tmp_path):
    said = launch.start(quick(tmp_path, backend="swift_native", fallback_backend="python_bridge"), adopt=NO_LEDGER)
    pid = launch._running["proc"].pid
    assert said == (f"backend swift_native is not built yet; falling back to python_bridge; "
                    f"observer {pid} recording to {tmp_path} (test: not in the ledger)")
    launch.stop()


def test_a_bridge_that_is_never_ready_tries_the_fallback(tmp_path):
    def silent(s, ready_fd, control_fd):
        return [sys.executable, "-c", "import time; time.sleep(60)"]
    said = launch.start(quick(tmp_path, observer_ready_timeout_ms=200.0, fallback_backend="swift_native"),
                        make=silent, adopt=NO_LEDGER)
    assert said.endswith("was not ready within 200 ms; JARVIS boots without it; "
                         "falling back to swift_native; backend swift_native is not built yet")


def test_ctrl_c_while_waiting_kills_and_reaps_the_child_first(tmp_path, monkeypatch):
    made = []
    real = subprocess.Popen
    class Recorded(real):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            made.append(self)
    monkeypatch.setattr(launch.subprocess, "Popen", Recorded)
    def interrupted(*a):
        raise KeyboardInterrupt
    where = (launch, "_first_word") if sys.platform == "win32" else (launch.select, "select")
    monkeypatch.setattr(*where, interrupted)                            # what this OS waits in
    with pytest.raises(KeyboardInterrupt):
        launch.start(quick(tmp_path), adopt=NO_LEDGER)
    assert len(made) == 1 and made[0].returncode is not None and launch._running == {}
