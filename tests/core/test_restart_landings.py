"""Held work is applied at a restart, and the boot on it is witnessed.

Real git repositories, real processes for the "kernel" (a harmless sleeper)
and for the witness (run by its path, isolated, exactly as it is started),
and the operating system's own exit and file events. The one thing stood in
for is ``exec``: a test process cannot replace itself.
"""
from __future__ import annotations

import ast
import asyncio
import json
import os
import stat
import subprocess
import sys
import threading
import signal
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.core import landing_boot_watch as watch
from backend.core import policy_file
from backend.core import restart_landings as rl

ROOT = Path(__file__).resolve().parents[2]
SLEEPER = [sys.executable, "-c", "import time; time.sleep(120)"]


def git(root: Path, *args: str) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid", "GIT_CONFIG_GLOBAL": os.devnull,
           "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", *args], cwd=str(root), env=env, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def repo(tmp_path) -> Tuple[Path, str, str]:
    """A checkout on main at GOOD, then moved to TIP by an applied landing."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    (root / "a.py").write_text("X = 1\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "good")
    good = git(root, "rev-parse", "HEAD").strip()
    (root / "a.py").write_text("X = 2  # the landing\n")
    git(root, "commit", "-q", "-am", "landing")
    return root, good, git(root, "rev-parse", "HEAD").strip()


@pytest.fixture
def kernel():
    procs: List[subprocess.Popen] = []

    def start() -> subprocess.Popen:
        procs.append(subprocess.Popen(SLEEPER))
        return procs[-1]
    yield start
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


@pytest.fixture(autouse=True)
def restart_policy(monkeypatch):
    held = {"auto_apply_allowlist": [], "apply_at_restart": True, "boot_settle_window_s": 60,
            "boot_hold_s": 30, "start_again_when_put_back": False, "boot_last_words_bytes": 400}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda n, *a, **k: dict(held) if n == "landing_promotion" else real(n, *a, **k))
    return held


def record_for(tmp_path: Path, root: Path, good: str, tip: str, pid: int, window: float = 60.0) -> Path:
    return watch.write_record(tmp_path / "run" / rl.NAME, {
        "root": str(root), "target": "main", "good": good, "tip": tip, "applied": [tip], "pid": pid,
        "window_s": window, "settled": False})


# -- the witness depends on nothing it judges -----------------------------------------------------------------

def test_the_witness_imports_only_the_standard_library():
    tree = ast.parse(Path(watch.__file__).read_text())
    imported = {(n.module or "") if isinstance(n, ast.ImportFrom) else a.name
                for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
                for a in (n.names if isinstance(n, ast.Import) else [n])}
    assert imported <= set(sys.stdlib_module_names) | {"__future__"} and not any(m.startswith("backend") for m in imported)


# -- the record ------------------------------------------------------------------------------------------------

def test_the_record_is_private_whole_and_versioned(tmp_path):
    where = watch.write_record(tmp_path / "a" / "b" / rl.NAME, {"pid": 7, "settled": False})
    assert stat.S_IMODE(where.stat().st_mode) == 0o600 and [p.name for p in where.parent.iterdir()] == [rl.NAME]
    assert watch.read_record(where) == {"v": watch.VERSION, "pid": 7, "settled": False}
    assert watch.amend(where, settled=True) == {"v": watch.VERSION, "pid": 7, "settled": True}
    assert watch.read_record(where)["settled"] is True
    for bad in ("", "not json", "[]", json.dumps({"v": 2, "pid": 7}), json.dumps({"v": True}), json.dumps({"pid": 7})):
        where.write_text(bad)
        assert watch.read_record(where) is None and watch.amend(where, settled=True) is None
    assert watch.read_record(tmp_path / "missing.json") is None


# -- the way back ------------------------------------------------------------------------------------------------

def test_the_code_is_put_back_and_what_was_applied_stays_on_its_commit(repo):
    root, good, tip = repo
    assert watch.roll_back_to(root, target="main", good=good, tip=tip) == (
        True, f"main is back at its last known good {good[:12]}; what was applied is still on its branch")
    assert git(root, "rev-parse", "main").strip() == good and (root / "a.py").read_text() == "X = 1\n"
    assert git(root, "cat-file", "-t", tip).strip() == "commit"            # the landing itself is not destroyed
    assert watch.roll_back_to(root, target="main", good=good, tip=tip) == (
        True, f"main is already at its last known good {good[:12]}")


def test_work_committed_since_the_apply_is_never_thrown_away(repo):
    root, good, tip = repo
    (root / "b.py").write_text("Y = 1\n")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "the operator's own commit")
    now = git(root, "rev-parse", "main").strip()
    done, why = watch.roll_back_to(root, target="main", good=good, tip=tip)
    assert done is False and "has moved since the apply" in why and git(root, "rev-parse", "main").strip() == now


def test_an_edit_the_operator_has_not_committed_is_never_lost(repo):
    root, good, tip = repo
    (root / "a.py").write_text("X = 3  # the operator is editing this\n")
    done, why = watch.roll_back_to(root, target="main", good=good, tip=tip)
    assert done is False and why.startswith("git would not move main")
    assert (root / "a.py").read_text() == "X = 3  # the operator is editing this\n"
    assert git(root, "rev-parse", "main").strip() == tip


@pytest.mark.parametrize("arrange, why", [
    (lambda root: git(root, "checkout", "-q", "-b", "other"), "this checkout is on other, not main"),
    (lambda root: git(root, "checkout", "-q", "--detach"), "this checkout is on no branch, not main"),
])
def test_a_checkout_that_is_not_on_the_target_is_left_alone(repo, arrange, why):
    root, good, tip = repo
    arrange(root)
    assert watch.roll_back_to(root, target="main", good=good, tip=tip) == (False, why)
    assert git(root, "rev-parse", "main").strip() == tip


def test_a_target_that_cannot_be_read_or_a_git_that_fails_is_said_never_raised(repo, tmp_path):
    root, good, tip = repo
    assert watch.roll_back_to(root, target="nope", good=good, tip=tip) == (False, "the target 'nope' cannot be read")

    def broken(*_a):
        raise OSError("git is gone")
    assert watch.roll_back_to(root, target="main", good=good, tip=tip, git=broken) == (False, "OSError: git is gone")


def test_the_appliers_own_rollback_is_this_same_way_back(repo, monkeypatch):
    from backend.core.ouroboros.governance import landing_apply
    root, good, tip = repo
    landing_apply.record_path(root).parent.mkdir(parents=True, exist_ok=True)
    landing_apply._write_record(root, {"schema": landing_apply.SCHEMA, "sha": good, "target": "main", "tip": tip})
    monkeypatch.setattr(landing_apply, "_kernel_holds", lambda r: "")
    report = landing_apply.roll_back(root)
    assert report.ok and report.last_known_good == good and "back at its last known good" in report.said
    assert git(root, "rev-parse", "main").strip() == good
    source = Path(landing_apply.__file__).read_text()
    assert "landing_boot_watch.roll_back_to(" in source and '"reset", "--keep"' not in source


# -- waiting, on the system's own events ---------------------------------------------------------------------------

def test_a_kernel_that_exits_is_noticed_at_once_not_at_the_window(repo, tmp_path, kernel):
    root, good, tip = repo
    proc = kernel()
    where = record_for(tmp_path, root, good, tip, proc.pid)
    began = time.monotonic()
    import threading
    threading.Timer(0.3, proc.kill).start()
    assert watch.wait(proc.pid, where, 60.0) == watch.EXITED
    proc.wait()
    assert time.monotonic() - began < 10


def test_the_kernels_word_is_noticed_at_once(repo, tmp_path, kernel):
    root, good, tip = repo
    proc = kernel()
    where = record_for(tmp_path, root, good, tip, proc.pid)
    import threading
    threading.Timer(0.3, lambda: watch.amend(where, settled=True)).start()
    began = time.monotonic()
    assert watch.wait(proc.pid, where, 60.0) == watch.SETTLED and time.monotonic() - began < 10


def test_neither_within_the_window_is_not_settled_and_the_kernel_is_untouched(repo, tmp_path, kernel):
    root, good, tip = repo
    proc = kernel()
    where = record_for(tmp_path, root, good, tip, proc.pid)
    began = time.monotonic()
    assert watch.wait(proc.pid, where, 0.5) == watch.TIMED_OUT
    assert 0.45 <= time.monotonic() - began < 5 and proc.poll() is None


def test_a_kernel_already_gone_or_already_settled_needs_no_wait(repo, tmp_path, kernel):
    root, good, tip = repo
    gone = kernel()
    gone.kill()
    gone.wait()
    where = record_for(tmp_path, root, good, tip, gone.pid)
    assert watch.wait(gone.pid, where, 60.0) == watch.EXITED
    watch.amend(where, settled=True)
    assert watch.wait(gone.pid, where, 60.0) == watch.SETTLED              # it said so before it went


# -- the verdict ---------------------------------------------------------------------------------------------------

def test_a_kernel_that_dies_before_settling_has_its_code_put_back(repo, tmp_path, kernel):
    root, good, tip = repo
    proc = kernel()
    where = record_for(tmp_path, root, good, tip, proc.pid)
    proc.kill()
    proc.wait()
    assert watch.judge(where) == watch.ROLLED_BACK
    found = watch.read_record(where)
    assert found["verdict"] == watch.ROLLED_BACK and "stopped before it had come up" in found["said"]
    assert "back at its last known good" in found["said"] and found["judged_at"] > 0
    assert git(root, "rev-parse", "main").strip() == good


def test_a_way_back_that_is_refused_is_said_as_not_put_back(repo, tmp_path, kernel):
    root, good, tip = repo
    (root / "a.py").write_text("X = 3  # the operator is editing this\n")
    proc = kernel()
    where = record_for(tmp_path, root, good, tip, proc.pid)
    proc.kill()
    proc.wait()
    assert watch.judge(where) == watch.REFUSED
    assert "it was NOT put back: git would not move main" in watch.read_record(where)["said"]
    assert git(root, "rev-parse", "main").strip() == tip


def test_a_kernel_alive_but_silent_is_reported_and_nothing_moves_under_it(repo, tmp_path, kernel):
    root, good, tip = repo
    proc = kernel()
    where = record_for(tmp_path, root, good, tip, proc.pid, window=0.4)
    assert watch.judge(where) == watch.TIMED_OUT
    found = watch.read_record(where)
    assert "had not come up on the applied code after 0.4 s; it is still running" in found["said"]
    assert git(root, "rev-parse", "main").strip() == tip and proc.poll() is None


def test_a_kernel_that_settles_keeps_its_code(repo, tmp_path, kernel):
    root, good, tip = repo
    proc = kernel()
    where = record_for(tmp_path, root, good, tip, proc.pid)
    watch.amend(where, settled=True)
    assert watch.judge(where) == watch.SETTLED and git(root, "rev-parse", "main").strip() == tip
    assert watch.read_record(where)["said"] == "the kernel came up on the applied code"


# -- it stopped soon after it came up, or because it was asked to --------------------------------------------------

def gone(proc) -> None:
    proc.kill()
    proc.wait()


def held(where: Path, hold: float, **words) -> Path:
    watch.amend(where, hold_s=hold, **words)
    return where


def test_a_kernel_that_stops_by_itself_soon_after_settling_has_its_code_put_back(repo, tmp_path, kernel):
    root, good, tip = repo
    proc = kernel()
    where = held(record_for(tmp_path, root, good, tip, proc.pid), 60.0, settled=True)
    gone(proc)
    assert watch.judge(where) == watch.ROLLED_BACK and git(root, "rev-parse", "main").strip() == good
    assert watch.read_record(where)["said"] == (
        "the kernel stopped by itself within 60 s of coming up on the applied code; main is back at its last known "
        f"good {good[:12]}; what was applied is still on its branch, set aside until /landings approve")


@pytest.mark.parametrize("hold, asked", [(60.0, True), (0.0, False), (None, False)])
def test_a_settled_kernel_that_was_asked_to_stop_or_is_held_to_nothing_keeps_its_code(repo, tmp_path, kernel, hold, asked):
    root, good, tip = repo
    proc = kernel()
    where = held(record_for(tmp_path, root, good, tip, proc.pid), hold, settled=True, asked=asked)
    gone(proc)
    assert watch.judge(where) == watch.SETTLED and git(root, "rev-parse", "main").strip() == tip


def test_a_kernel_still_running_when_the_hold_ends_has_settled(repo, tmp_path, kernel):
    root, good, tip = repo
    proc = kernel()
    where = held(record_for(tmp_path, root, good, tip, proc.pid), 0.3, settled=True)
    began = time.monotonic()
    assert watch.judge(where) == watch.SETTLED and time.monotonic() - began >= 0.3
    assert git(root, "rev-parse", "main").strip() == tip and proc.poll() is None


def test_a_kernel_asked_to_stop_before_it_came_up_is_put_back_and_not_blamed(repo, tmp_path, kernel):
    root, good, tip = repo
    proc = kernel()
    where = held(record_for(tmp_path, root, good, tip, proc.pid), 60.0, asked=True)
    gone(proc)
    assert watch.judge(where) == watch.STOPPED and git(root, "rev-parse", "main").strip() == good
    said = watch.read_record(where)["said"]
    assert said.startswith("the kernel was asked to stop before it had come up") and "set aside" not in said
    assert said.endswith("still on its branch, and is applied again at the next restart")


def test_a_stop_that_was_asked_for_and_cannot_be_put_back_says_so(repo, tmp_path, kernel):
    root, good, tip = repo
    (root / "a.py").write_text("X = 3  # the operator is editing this\n")
    proc = kernel()
    where = held(record_for(tmp_path, root, good, tip, proc.pid), 60.0, asked=True)
    gone(proc)
    assert watch.judge(where) == watch.STOPPED
    assert "it was not put back: git would not move main" in watch.read_record(where)["said"]


def test_the_two_words_of_a_kernel_do_not_erase_each_other(tmp_path):
    where = watch.write_record(tmp_path / rl.NAME, {"pid": os.getpid(), "settled": False})
    assert rl.asked_to_stop(where) is True and rl.asked_to_stop(where) is False
    assert rl.settled(where) is True
    found = watch.read_record(where)
    assert (found["asked"], found["settled"]) == (True, True)
    other = watch.write_record(tmp_path / "other.json", {"pid": os.getpid() + 1})
    judged = watch.write_record(tmp_path / "judged.json", {"pid": os.getpid(), "verdict": watch.SETTLED})
    assert not any(rl.asked_to_stop(p) for p in (other, judged, tmp_path / "none.json"))


@pytest.mark.parametrize("enabled", ["true", "false"])
def test_a_shutdown_that_begins_tells_the_witness_off_the_calling_thread(monkeypatch, enabled):
    from backend.core import shutdown_deadline as sd
    monkeypatch.setenv(sd.ENABLED_ENV, enabled)
    armed, told, done = [], [], threading.Event()
    monkeypatch.setattr(sd, "get_deadline", lambda: type("D", (), {"arm": lambda _s, *a: armed.append(a) or True})())
    monkeypatch.setattr(rl, "asked_to_stop", lambda: (told.append(threading.current_thread()), done.set()))
    assert sd.arm("SIGINT", 130) is (enabled == "true") and done.wait(10)
    assert told[0] is not threading.current_thread() and told[0].daemon
    assert armed == ([("SIGINT", 130)] if enabled == "true" else [])


KERNEL = """
import os, signal, sys, threading
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from backend.core import landing_boot_watch as watch, restart_landings as rl, shutdown_deadline as sd
where = Path(sys.argv[2])
rl.record_path = lambda: where
stop = threading.Event()
def handler(sig, _frame):
    sd.arm(signal.Signals(sig).name, 128 + sig)
    stop.set()
signal.signal(signal.SIGTERM, handler)
watch.amend(where, pid=os.getpid())
rl.settled()
print("up", flush=True)
stop.wait()
for t in threading.enumerate():
    if t.name == "shutdown-asked":
        t.join()
"""


@pytest.mark.skipif(sys.platform == "win32", reason="signals")
@pytest.mark.parametrize("sig, verdict", [("SIGTERM", watch.SETTLED), ("SIGKILL", watch.ROLLED_BACK)])
def test_a_real_process_told_to_stop_keeps_its_code_and_one_that_just_dies_does_not(repo, tmp_path, sig, verdict):
    root, good, tip = repo
    where = held(record_for(tmp_path, root, good, tip, 0), 60.0)
    proc = subprocess.Popen([sys.executable, "-B", "-c", KERNEL, str(ROOT), str(where)], stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "up"
        proc.send_signal(getattr(signal, sig))
        proc.wait(timeout=60)
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()
    assert watch.judge(where) == verdict
    assert git(root, "rev-parse", "main").strip() == (tip if verdict == watch.SETTLED else good)


def test_no_record_or_a_malformed_one_is_judged_as_nothing(tmp_path):
    assert watch.judge(tmp_path / "none.json") == ""
    where = watch.write_record(tmp_path / rl.NAME, {"pid": "not a pid", "window_s": 1})
    assert watch.judge(where) == "" and "verdict" not in watch.read_record(where)
    assert watch.main([]) == 2 and watch.main([str(tmp_path / "none.json")]) == 1


def test_the_witness_run_as_it_is_started_puts_a_dead_kernels_code_back(repo, tmp_path, kernel):
    """End to end: the real witness process, by path and isolated; a real 'kernel' that is killed."""
    root, good, tip = repo
    proc = kernel()
    where = record_for(tmp_path, root, good, tip, proc.pid)
    witness = subprocess.Popen([sys.executable, "-I", str(Path(watch.__file__).resolve()), str(where)],
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    time.sleep(0.5)
    assert witness.poll() is None                                          # it is waiting on the kernel
    proc.kill()
    proc.wait()
    _out, err = witness.communicate(timeout=60)
    assert witness.returncode == 0, err.decode()[-500:]
    assert watch.read_record(where)["verdict"] == watch.ROLLED_BACK and git(root, "rev-parse", "main").strip() == good


# -- a frozen start is ended, and the last known good starts ----------------------------------------------------------

#: A "kernel" that writes a line, says it is up by a file, and then never settles.
FROZEN = ("import signal, sys, time, pathlib\n{extra}\nprint('stuck in the panel', flush=True)\n"
          "pathlib.Path(sys.argv[1]).write_text('up')\ntime.sleep(120)\n")


@pytest.fixture
def frozen(tmp_path):
    procs: List[subprocess.Popen] = []

    def start(extra: str = "") -> subprocess.Popen:
        up = tmp_path / "up"
        with open(tmp_path / "kernel.log", "wb") as log:
            procs.append(subprocess.Popen([sys.executable, "-c", FROZEN.format(extra=extra), str(up)],
                                          stdout=log, stderr=log))
        while not up.exists():
            assert procs[-1].poll() is None
            time.sleep(0.01)
        return procs[-1]
    yield start
    for proc in procs:
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def can_start_again(where: Path, tmp_path: Path, grace: float = 20.0, **words) -> Path:
    note = "import os, pathlib, sys; pathlib.Path(sys.argv[1]).write_text(repr((os.getcwd(), "\
           "os.environ.get('MARK'), os.environ.get('DROP'))))"
    watch.amend(where, log=str(tmp_path / "kernel.log"), words_bytes=400, grace_s=grace, again={
        "argv": [sys.executable, "-c", note, str(tmp_path / "again")], "cwd": str(tmp_path), "unset": ["DROP"],
        "mark": "MARK"}, **words)
    return where


def wrote(path: Path) -> str:
    until = time.monotonic() + 20
    while not (path.exists() and path.read_text()):
        assert time.monotonic() < until, f"{path} was never written"
        time.sleep(0.01)
    return path.read_text()


def test_a_frozen_start_is_ended_put_back_and_started_again_with_what_it_last_said(repo, tmp_path, frozen, monkeypatch):
    root, good, tip = repo
    monkeypatch.setenv("DROP", "from the old kernel")
    # As the kernel: it handles being asked to stop, and writes its stack on SIGUSR1 (core.fault_reporting).
    proc = frozen("signal.signal(signal.SIGTERM, lambda *_: sys.exit(3))" + (
        "; import faulthandler; faulthandler.register(signal.SIGUSR1)" if hasattr(signal, "SIGUSR1") else ""))
    where = can_start_again(record_for(tmp_path, root, good, tip, proc.pid, window=0.3), tmp_path)
    assert watch.judge(where) == watch.ROLLED_BACK and git(root, "rev-parse", "main").strip() == good
    found = watch.read_record(where)
    assert proc.wait(timeout=10) != 0
    assert found["said"].startswith("the kernel stopped (ended: still silent after 0.3 s) before it had come up")
    assert "stuck in the panel" in found["last_words"] and found["again_said"] == "JARVIS was started again on it"
    if hasattr(signal, "SIGUSR1"):
        assert 'File "<string>"' in found["last_words"]                     # where it was stuck
    assert wrote(tmp_path / "again") == repr((os.path.realpath(tmp_path), "put back", None))


def test_a_frozen_start_that_says_it_was_asked_when_ended_is_still_blamed(repo, tmp_path, frozen):
    root, good, tip = repo
    proc = frozen()
    where = can_start_again(record_for(tmp_path, root, good, tip, proc.pid, window=0.3), tmp_path)

    def ends(pid, signum):
        if signum == signal.SIGTERM:
            watch.amend(where, asked=True)                                  # what the kernel's shutdown writes
        os.kill(pid, signum)
    real = watch.end
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(watch, "end", lambda *a, **k: real(*a, send=ends, **k))
        seen = []
        assert watch.judge(where, again=lambda _f: seen.append(watch.read_record(where)["verdict"])) == watch.ROLLED_BACK
        assert seen == [watch.ROLLED_BACK]                                  # written down before JARVIS starts again


@pytest.mark.skipif(not hasattr(signal, "SIGKILL"), reason="one way to end a process here")
def test_a_frozen_start_that_ignores_being_asked_is_made_to_stop(tmp_path, frozen):
    proc = frozen("signal.signal(signal.SIGTERM, signal.SIG_IGN); signal.signal(signal.SIGUSR1, signal.SIG_IGN)")
    where = watch.write_record(tmp_path / rl.NAME, {"pid": proc.pid})
    assert watch.end(proc.pid, where, 0.3) is True and proc.wait(timeout=10) == -signal.SIGKILL


def test_a_kernel_that_cannot_be_ended_keeps_its_code(repo, tmp_path, kernel, monkeypatch):
    root, good, tip = repo
    proc = kernel()
    where = can_start_again(record_for(tmp_path, root, good, tip, proc.pid, window=0.2), tmp_path, grace=0.1)
    real = watch.end

    def refused(*_a):
        raise PermissionError("not ours")
    monkeypatch.setattr(watch, "end", lambda *a, **k: real(*a, send=refused, **k))
    assert watch.judge(where, again=lambda _f: pytest.fail("started")) == watch.TIMED_OUT
    assert proc.poll() is None and git(root, "rev-parse", "main").strip() == tip
    assert real(proc.pid, where, 0.1, send=lambda *_a: None) is False       # asked, made to, and still there


def test_a_silent_kernel_already_asked_to_stop_is_left_to_its_shutdown(repo, tmp_path, kernel):
    root, good, tip = repo
    proc = kernel()
    where = can_start_again(record_for(tmp_path, root, good, tip, proc.pid, window=0.2), tmp_path, asked=True)
    assert watch.judge(where, again=lambda _f: pytest.fail("started")) == watch.TIMED_OUT
    assert proc.poll() is None and git(root, "rev-parse", "main").strip() == tip


def test_a_start_that_died_is_started_again_only_when_its_code_is_back_and_nobody_asked(repo, tmp_path, kernel):
    root, good, tip = repo
    proc = kernel()
    (tmp_path / "kernel.log").write_text("Traceback: NameError: name 'panel'")
    where = can_start_again(record_for(tmp_path, root, good, tip, proc.pid), tmp_path)
    gone(proc)
    asked = can_start_again(record_for(tmp_path / "other", root, good, tip, proc.pid), tmp_path, asked=True)
    (root / "a.py").write_text("X = 3  # the operator is editing this\n")
    assert watch.judge(where, again=lambda _f: pytest.fail("started")) == watch.REFUSED
    assert watch.read_record(where)["last_words"].endswith("name 'panel'")
    git(root, "checkout", "a.py")
    assert watch.judge(asked, again=lambda _f: pytest.fail("started")) == watch.STOPPED
    assert "last_words" not in watch.read_record(asked)


def test_the_last_words_are_the_end_of_the_log_and_a_start_that_fails_is_said(tmp_path):
    (tmp_path / "log").write_bytes(b"early " + b"\xff late")
    assert watch.last_words(tmp_path / "log", 5) == " late" and watch.last_words(tmp_path / "no", 5) == ""
    assert watch.start_again({}).startswith("JARVIS could not be started again (KeyError")


def test_the_record_carries_how_to_start_again_when_the_policy_says_so(tmp_path, monkeypatch, restart_policy):
    from backend.core import daemon_handover, session_log
    restart_policy["start_again_when_put_back"] = True
    monkeypatch.setattr(session_log, "active_path", lambda: tmp_path / "supervisor.log")
    Applier(monkeypatch, applied=["a" * 40])
    boot(tmp_path)
    found = watch.read_record(tmp_path / "run" / rl.NAME)
    assert found["again"] == {
        "argv": [sys.executable, os.path.abspath("unified_supervisor.py"), "--restart"], "cwd": os.getcwd(),
        "unset": ["_JARVIS_RESTART_REEXEC", "JARVIS_PARENT_PID"], "mark": rl.APPLIED_ENV}
    assert (found["log"], found["words_bytes"]) == (str(tmp_path / "supervisor.log"), 400)
    assert found["grace_s"] == daemon_handover.shutdown_budget_s() + daemon_handover.kill_grace_s()


# -- the restart step ------------------------------------------------------------------------------------------------

class Applier:
    """Stands in for ``landing_apply`` (its own behaviour is pinned by its own tests)."""

    def __init__(self, monkeypatch, *, ok: bool = True, applied: Optional[List[str]] = None, said: str = "",
                 good: str = "g" * 40, tip: str = "t" * 40) -> None:
        from backend.core.ouroboros.governance import landing_apply
        self.calls: List[Path] = []
        report = landing_apply.Report(ok, said)
        report.applied = list(applied or [])

        def apply_ready(root):
            self.calls.append(Path(root))
            return report
        monkeypatch.setattr(landing_apply, "apply_ready", apply_ready)
        monkeypatch.setattr(landing_apply, "last_known_good", lambda root: {"sha": good, "tip": tip, "target": "main"})


def boot(tmp_path: Path, *, env: Optional[Dict[str, str]] = None, witness: Any = None):
    said: List[str] = []
    started: List[Path] = []
    execs: List[Tuple[str, List[str]]] = []
    environment = {} if env is None else env

    def default_witness(record: Path) -> None:
        started.append(record)
    why = asyncio.run(rl.before_boot(["unified_supervisor.py", "--restart"], env=environment, root=tmp_path / "repo",
                                     record=tmp_path / "run" / rl.NAME, witness=witness or default_witness,
                                     execv=lambda exe, argv: execs.append((exe, list(argv))), say=said.append))
    return why, said, started, execs, environment


def test_with_landings_applied_it_records_starts_the_witness_and_starts_over_as_the_same_command(tmp_path, monkeypatch):
    applier = Applier(monkeypatch, applied=["a" * 40, "b" * 40], said="2 landing(s) applied onto main")
    why, said, started, execs, env = boot(tmp_path)
    assert applier.calls == [tmp_path / "repo"] and why == "started over"
    assert execs == [(sys.executable, [sys.executable, "unified_supervisor.py", "--restart"])]
    assert env == {rl.APPLIED_ENV: "t" * 40}                               # so the new process applies nothing again
    assert started == [tmp_path / "run" / rl.NAME]
    assert watch.read_record(started[0]) == {
        "v": watch.VERSION, "root": str(tmp_path / "repo"), "target": "main", "good": "g" * 40, "tip": "t" * 40,
        "applied": ["a" * 40, "b" * 40], "pid": os.getpid(), "window_s": 60.0, "hold_s": 30.0,
        "settled": False}
    assert said == ["[Restart] 2 landing(s) applied onto main. Starting over on the new code; a witness will put "
                    "it back if the kernel cannot come up on it."]


def test_the_process_that_started_over_does_not_apply_again(tmp_path, monkeypatch):
    applier = Applier(monkeypatch, applied=["a" * 40])
    why, _said, started, execs, _env = boot(tmp_path, env={rl.APPLIED_ENV: "t" * 40})
    assert why == "this invocation has already applied its landings" and (applier.calls, started, execs) == ([], [], [])


@pytest.mark.parametrize("applier_kw, why, told", [
    ({"applied": [], "said": "no landing is waiting"}, "no landing is waiting", []),
    ({"ok": False, "said": "nothing applied: a kernel holds the checkout"},
     "not applied: nothing applied: a kernel holds the checkout",
     ["[Restart] held landings were not applied: nothing applied: a kernel holds the checkout"]),
])
def test_with_nothing_applied_the_boot_simply_goes_on(tmp_path, monkeypatch, applier_kw, why, told):
    Applier(monkeypatch, **applier_kw)
    got, said, started, execs, env = boot(tmp_path)
    assert (got, said, started, execs, env) == (why, told, [], [], {})
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("change, why", [
    ({"apply_at_restart": False}, "switched off (landing_promotion.apply_at_restart)"),
    ({"apply_at_restart": "yes"}, "landing_promotion's restart keys are not in the policy"),
    ({"boot_settle_window_s": 0}, "landing_promotion's restart keys are not in the policy"),
    ({"boot_hold_s": -1}, "landing_promotion's restart keys are not in the policy"),
    ({"start_again_when_put_back": "yes"}, "landing_promotion's restart keys are not in the policy"),
    ({"boot_last_words_bytes": 0}, "landing_promotion's restart keys are not in the policy"),
    ({"boot_last_words_bytes": True}, "landing_promotion's restart keys are not in the policy"),
])
def test_switched_off_or_a_policy_that_does_not_hold_applies_nothing(tmp_path, monkeypatch, restart_policy, change, why):
    applier = Applier(monkeypatch, applied=["a" * 40])
    restart_policy.update(change)
    got, _said, started, execs, _env = boot(tmp_path)
    assert got == why and (applier.calls, started, execs) == ([], [], [])


def no_witness(record):
    raise OSError("cannot fork")


def test_with_no_witness_what_was_applied_is_put_back_and_the_boot_goes_on(repo, tmp_path, monkeypatch):
    root, good, tip = repo                                                 # boot() applies to tmp_path / "repo"
    Applier(monkeypatch, applied=[tip], good=good, tip=tip)
    why, said, _started, execs, env = boot(tmp_path, witness=no_witness)
    assert why == "not applied: no witness could be started (OSError: cannot fork)" and (execs, env) == ([], {})
    assert git(root, "rev-parse", "main").strip() == good
    assert said[-1].startswith("[Restart] no witness could be started (OSError: cannot fork); main is back at")
    assert said[-1].endswith("still on its branch, and is tried again at the next restart")


def test_with_no_witness_and_no_way_back_it_is_said_and_the_boot_still_starts_over(tmp_path, monkeypatch):
    Applier(monkeypatch, applied=["a" * 40], said="1 landing(s) applied onto main")
    why, said, _started, execs, env = boot(tmp_path, witness=no_witness)
    assert why == "started over" and len(execs) == 1 and env[rl.APPLIED_ENV] == "t" * 40
    assert "is NOT witnessed (no witness could be started (OSError: cannot fork)) and it could not be put" in said[-1]
    assert said[-1].endswith("`landing_apply rollback` puts it back by hand")


def test_a_fault_never_fails_the_restart_and_a_cancellation_passes_through(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance import landing_apply

    def broken(root):
        raise RuntimeError("ledger unreadable")
    monkeypatch.setattr(landing_apply, "apply_ready", broken)
    why, _said, _started, execs, _env = boot(tmp_path)
    assert why == "not applied: RuntimeError: ledger unreadable" and execs == []

    def cancelled(root):
        raise asyncio.CancelledError()
    monkeypatch.setattr(landing_apply, "apply_ready", cancelled)
    with pytest.raises(asyncio.CancelledError):
        boot(tmp_path)


def test_the_real_witness_is_started_detached_isolated_and_by_its_path(tmp_path, monkeypatch):
    from backend.core import process_identity
    seen: List[Any] = []
    monkeypatch.setattr(process_identity, "spawn_detached", lambda argv, **kw: seen.append((list(argv), kw)) or "proc")
    assert rl._witness(tmp_path / rl.NAME) == "proc"
    [(argv, kw)] = seen
    assert argv == [sys.executable, "-I", str(Path(watch.__file__).resolve()), str(tmp_path / rl.NAME)]
    assert kw["stdin"] == subprocess.DEVNULL and kw["stdout"] == subprocess.DEVNULL


# -- the kernel's word, and what the next boot says ------------------------------------------------------------------

def test_only_the_kernel_the_record_is_about_says_it_settled_and_only_once(tmp_path):
    where = watch.write_record(tmp_path / rl.NAME, {"pid": os.getpid(), "settled": False})
    assert rl.settled(where) is True and watch.read_record(where)["settled"] is True
    assert rl.settled(where) is False                                      # already said
    other = watch.write_record(tmp_path / "other.json", {"pid": os.getpid() + 1, "settled": False})
    assert rl.settled(other) is False and watch.read_record(other)["settled"] is False
    judged = watch.write_record(tmp_path / "judged.json", {"pid": os.getpid(), "settled": False, "verdict": "rolled_back"})
    assert rl.settled(judged) is False                                     # a verdict is not overwritten
    assert rl.settled(tmp_path / "none.json") is False


@pytest.mark.parametrize("verdict, level", [(watch.SETTLED, "INFO"), (watch.ROLLED_BACK, "WARNING"),
                                            (watch.REFUSED, "WARNING"), (watch.TIMED_OUT, "WARNING"),
                                            (watch.STOPPED, "INFO")])
def test_the_next_boot_says_the_verdict_once_and_a_bad_one_as_a_warning(tmp_path, caplog, verdict, level):
    where = watch.write_record(tmp_path / rl.NAME, {"pid": 1, "verdict": verdict, "said": "what happened"})
    with caplog.at_level("INFO", logger=rl.logger.name):
        assert rl.said_once(record=where) == "[RestartLandings] what happened"
        assert rl.said_once(record=where) == ""
    [line] = [r for r in caplog.records if "what happened" in r.getMessage()]
    assert line.levelname == level and watch.read_record(where)["said_at_boot"] is True


def test_with_no_verdict_yet_nothing_is_said(tmp_path):
    where = watch.write_record(tmp_path / rl.NAME, {"pid": 1, "settled": False})
    assert rl.said_once(record=where) == "" and rl.said_once(record=tmp_path / "none.json") == ""


def test_the_default_record_is_in_the_runtime_folder_and_the_shipped_policy_holds(monkeypatch):
    from backend.core.state_dirs import get as state_dirs
    monkeypatch.undo()
    assert rl.record_path() == state_dirs().runtime_dir / rl.NAME
    found = rl.policy()
    assert found is not None and isinstance(found["apply_at_restart"], bool) and found["boot_settle_window_s"] > 0
    assert found["boot_hold_s"] > 0


# -- where it stands in the supervisor ---------------------------------------------------------------------------------

def test_it_runs_after_the_handover_and_the_kernel_says_settled_when_its_components_are_up():
    source = (ROOT / "unified_supervisor.py").read_text()
    restart = source[source.index("    if args.restart:"):source.index("    # v220.3: Handle --force flag")]
    assert restart.index("await hand_over(") < restart.index("await _restart_landings.before_boot(sys.argv)")
    assert restart.index('return 1') < restart.index("await _restart_landings.before_boot(sys.argv)")
    assert source.count("_restart_landings.settled()") == 1 and source.count("_restart_landings.said_once(self.logger)") == 1
    # Said when the KERNEL's boot completes (STARTUP_COMPLETE), whatever Trinity did: on a boot where
    # Trinity is off or has nothing left to start, its own completion never comes, and the witness
    # would hear nothing (2026-11-30 audit).
    settled = source[source.index("        def _boot_settled(event: SupervisorEvent) -> None:"):
                     source.index("        _event_bus.subscribe(_boot_settled)")]
    assert "if event.event_type != SupervisorEventType.STARTUP_COMPLETE:" in settled
    assert settled.index("_restart_landings.said_once(self.logger)") < settled.index("_restart_landings.settled()")
    assert settled.index("if getattr(self, \"_boot_settled_done\", False):") < settled.index("_restart_landings.settled()")
    trinity = source[source.index("    async def start_components("):source.index("[Trinity] Parallel startup complete")]
    assert "_restart_landings" not in trinity
