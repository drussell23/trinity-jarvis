"""The terminal that ran --restart owns the kernel it started (S4, 2026-11-27).

The restart runner ignored every signal in a session of its own, and the
terminal only watched, so Ctrl+C detached and closing the terminal did
nothing: only ``--shutdown`` stopped a restarted kernel. Now the runner
forwards INT/TERM/HUP to the kernel, the kernel ends when its runner is gone,
and the viewer that ran --restart asks the runner to stop it (an attached-only
viewer still detaches). Every subject here is a process this test started.
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals")

from backend.core import daemon_handover as dh  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]

#: A stand-in kernel: says it is ready (and who it was told its parent is),
#: writes the signal that reached it, and exits with it.
KERNEL = ("import os, signal, sys, time\n"
          "def got(n, f):\n"
          "    open(os.environ['MARK'], 'w').write(str(n)); sys.exit(100 + n)\n"
          "signal.signal(signal.SIGTERM, got); signal.signal(signal.SIGINT, got)\n"
          "print('ready parent=' + os.environ.get('JARVIS_PARENT_PID', ''), flush=True)\n"
          "time.sleep(120)\n")


def _runner(session_log, argv, result_path) -> str:
    src = (ROOT / "unified_supervisor.py").read_text(encoding="utf-8")
    template = re.search(r"_script_content = (f'''.*?''')\n", src, re.S).group(1)
    fake_sys = type("S", (), {"executable": sys.executable, "argv": argv})
    return eval(template, {"_reexec_marker": "_JARVIS_RESTART_REEXEC", "_early_sys": fake_sys,
                           "__file__": str(ROOT / "unified_supervisor.py"), "_early_os": os,
                           "_result_path": str(result_path),
                           "_session_log": None if session_log is None else str(session_log)})


def _start(tmp_path):
    log, result, mark = tmp_path / "supervisor-x.log", tmp_path / "r.result", tmp_path / "mark"
    script = tmp_path / "runner.py"
    script.write_text(_runner(log, ["-c", KERNEL], result))
    runner = subprocess.Popen([sys.executable, str(script)], env=dict(os.environ, MARK=str(mark)),
                              start_new_session=True)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if log.exists() and "ready parent=" in log.read_text():
            return runner, log, result, mark
        time.sleep(0.05)
    runner.kill()
    raise AssertionError("the stand-in kernel never started")


@pytest.mark.parametrize("sent, arrives", [(signal.SIGTERM, signal.SIGTERM), (signal.SIGINT, signal.SIGINT)]
                         + ([(signal.SIGHUP, signal.SIGTERM)] if hasattr(signal, "SIGHUP") else []))
def test_a_signal_to_the_runner_reaches_the_kernel(tmp_path, sent, arrives) -> None:
    runner, log, result, mark = _start(tmp_path)
    try:
        runner.send_signal(sent)
        assert runner.wait(timeout=60) == 0
        assert mark.read_text() == str(int(arrives))
        assert result.read_text().splitlines()[0] == str(100 + int(arrives))
    finally:
        if runner.poll() is None:
            runner.kill()
            runner.wait()


def test_noise_signals_do_not_end_a_restart(tmp_path) -> None:
    runner, log, result, mark = _start(tmp_path)
    try:
        runner.send_signal(signal.SIGUSR1)
        runner.send_signal(signal.SIGPIPE)
        time.sleep(0.5)                                  # a signal that is acted on is acted on at once
        assert runner.poll() is None and not mark.exists()
        runner.send_signal(signal.SIGTERM)
        assert runner.wait(timeout=60) == 0
    finally:
        if runner.poll() is None:
            runner.kill()
            runner.wait()


def test_the_kernel_is_told_its_runner_is_its_parent(tmp_path) -> None:
    runner, log, result, mark = _start(tmp_path)
    try:
        assert f"ready parent={runner.pid}" in log.read_text()
    finally:
        runner.send_signal(signal.SIGTERM)
        runner.wait(timeout=60)


def test_the_kernels_grace_is_its_own_shutdown_budget_and_kill_grace(monkeypatch) -> None:
    monkeypatch.delenv(dh.PARENT_GRACE_ENV, raising=False)
    monkeypatch.setenv("JARVIS_FINALLY_SHUTDOWN_TIMEOUT", "40")
    monkeypatch.setenv("JARVIS_DAEMON_HANDOVER_KILL_GRACE_S", "7")
    env = dh.runner_bound({"KEEP": "1"}, 4321)
    assert env == {"KEEP": "1", dh.PARENT_ENV: "4321", dh.PARENT_GRACE_ENV: "47.0"}
    assert dh.runner_bound({dh.PARENT_GRACE_ENV: "300"}, 1)[dh.PARENT_GRACE_ENV] == "300"


def test_the_watch_is_armed_only_with_a_runner_and_leaves_no_variable_behind(monkeypatch) -> None:
    import brainstem.parent_watch as pw
    armed = []
    monkeypatch.setattr(pw, "install", lambda: armed.append(os.environ.get(dh.PARENT_ENV)) or "watch")
    monkeypatch.delenv(dh.PARENT_ENV, raising=False)
    assert dh.watch_runner() is None and armed == []
    monkeypatch.setenv(dh.PARENT_ENV, "4321")
    assert dh.watch_runner() == "watch" and armed == ["4321"]
    assert dh.PARENT_ENV not in os.environ


def test_a_watch_that_cannot_be_armed_never_raises(monkeypatch, caplog) -> None:
    import brainstem.parent_watch as pw

    def broken():
        raise RuntimeError("no kqueue")
    monkeypatch.setattr(pw, "install", broken)
    monkeypatch.setenv(dh.PARENT_ENV, "4321")
    assert dh.watch_runner() is None and "no kqueue" in caplog.text
    assert dh.PARENT_ENV not in os.environ


@pytest.fixture
def sleeper():
    p = subprocess.Popen(["/bin/sleep", "60"], start_new_session=True)
    yield p
    if p.poll() is None:
        p.kill()
    p.wait()


def test_the_owned_runner_is_that_very_process(monkeypatch, sleeper) -> None:
    ident = dh.runner_identity(sleeper.pid)
    monkeypatch.setenv(dh.OWNED_RUNNER_ENV, ident)
    assert dh.owned_runner() == sleeper.pid
    pid, started = ident.split(":")
    monkeypatch.setenv(dh.OWNED_RUNNER_ENV, f"{pid}:{float(started) - 50}")   # a reused pid
    assert dh.owned_runner() is None
    for raw in ("", "garbage", "12:x", ":1.0"):
        monkeypatch.setenv(dh.OWNED_RUNNER_ENV, raw)
        assert dh.owned_runner() is None


def test_asking_the_owned_runner_signals_it_and_no_one_else(monkeypatch, sleeper) -> None:
    monkeypatch.delenv(dh.OWNED_RUNNER_ENV, raising=False)
    assert dh.ask_owned_kernel_to_stop(signal.SIGTERM) is None and sleeper.poll() is None
    monkeypatch.setenv(dh.OWNED_RUNNER_ENV, dh.runner_identity(sleeper.pid))
    assert dh.ask_owned_kernel_to_stop(signal.SIGTERM) == sleeper.pid
    assert sleeper.wait(timeout=30) == -signal.SIGTERM


def test_a_process_that_is_gone_has_no_identity() -> None:
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    assert dh.runner_identity(p.pid) is None


# ------------------------------------------------------------------ the viewer
def _viewer(monkeypatch, follows):
    from backend.core import supervisor_ipc as ipc
    viewer = ipc.SupervisorIPC.__new__(ipc.SupervisorIPC)
    viewer._is_tty = False
    script = list(follows)

    async def follow():
        step = script.pop(0)
        if step == "interrupt":
            raise KeyboardInterrupt
        return step
    viewer.follow = follow  # type: ignore[assignment]
    monkeypatch.setattr("backend.core.resilience.graceful_shutdown.set_cli_only_mode", lambda on: None)
    monkeypatch.setattr("backend.core.process_roles.declare_role", lambda role: None)
    return viewer


def test_ctrl_c_in_the_terminal_that_restarted_stops_jarvis_and_follows_it_down(monkeypatch, capsys) -> None:
    asked = []
    monkeypatch.setattr(dh, "ask_owned_kernel_to_stop", lambda sig: asked.append(sig) or 4321)
    monkeypatch.setattr(dh, "owned_runner", lambda: None)
    viewer = _viewer(monkeypatch, ["interrupt", "shutdown"])
    assert viewer.attach() == 0
    out = capsys.readouterr().out
    assert asked == [signal.SIGINT] and "Stopping JARVIS (this terminal started it)" in out
    assert "Detached" not in out


def test_a_second_ctrl_c_only_stops_watching(monkeypatch, capsys) -> None:
    monkeypatch.setattr(dh, "ask_owned_kernel_to_stop", lambda sig: 4321)
    monkeypatch.setattr(dh, "owned_runner", lambda: None)
    viewer = _viewer(monkeypatch, ["interrupt", "interrupt"])
    viewer.attach()
    assert "Detached — JARVIS finishes shutting down on its own." in capsys.readouterr().out


def test_ctrl_c_in_a_viewer_that_only_attached_detaches(monkeypatch, capsys) -> None:
    monkeypatch.setattr(dh, "ask_owned_kernel_to_stop", lambda sig: None)
    monkeypatch.setattr(dh, "owned_runner", lambda: None)
    viewer = _viewer(monkeypatch, ["interrupt"])
    viewer.attach()
    out = capsys.readouterr().out
    assert "Detached — the daemon keeps running." in out and "Stopping" not in out


def test_the_terminal_closing_stops_the_kernel_only_for_its_owner(monkeypatch) -> None:
    from backend.core import supervisor_ipc as ipc
    before = signal.getsignal(signal.SIGHUP)
    monkeypatch.setattr(dh, "owned_runner", lambda: None)
    with ipc._owner_hangs_up():
        assert signal.getsignal(signal.SIGHUP) == before
    asked, raised = [], []
    monkeypatch.setattr(dh, "owned_runner", lambda: 4321)
    monkeypatch.setattr(dh, "ask_owned_kernel_to_stop", lambda sig: asked.append(sig) or 4321)
    monkeypatch.setattr(ipc.os, "kill", lambda pid, sig: raised.append((pid, sig)))
    with ipc._owner_hangs_up():
        handler = signal.getsignal(signal.SIGHUP)
        assert handler not in (before, signal.SIG_DFL)
    assert signal.getsignal(signal.SIGHUP) == before            # given back on the way out
    with ipc._owner_hangs_up():
        handler = signal.getsignal(signal.SIGHUP)
        try:
            handler(signal.SIGHUP, None)
            assert asked == [signal.SIGTERM] and raised == [(os.getpid(), signal.SIGHUP)]
            assert signal.getsignal(signal.SIGHUP) == signal.SIG_DFL   # the hang-up ends it as one would
        finally:
            signal.signal(signal.SIGHUP, handler)
    assert signal.getsignal(signal.SIGHUP) == before


def test_the_restart_terminal_hands_its_viewer_the_runner() -> None:
    src = (ROOT / "unified_supervisor.py").read_text(encoding="utf-8")
    assert "_viewer_env[OWNED_RUNNER_ENV] = _owned" in src and "env=_viewer_env))" in src
    assert 'if os.environ.get("_JARVIS_RESTART_REEXEC"):' in src and "_watch_runner()" in src


def test_off_the_main_thread_the_hang_up_is_left_alone(monkeypatch) -> None:
    import threading
    from backend.core import supervisor_ipc as ipc
    monkeypatch.setattr(dh, "owned_runner", lambda: 4321)
    ran, raised = [], []

    def watch():
        try:
            with ipc._owner_hangs_up():
                ran.append(signal.getsignal(signal.SIGHUP))
        except BaseException as exc:  # noqa: BLE001 -- the thread's own failure is the subject
            raised.append(exc)
    before = signal.getsignal(signal.SIGHUP)
    t = threading.Thread(target=watch)
    t.start()
    t.join(timeout=30)
    assert ran == [before] and raised == []


def test_on_a_terminal_the_lines_are_coloured_as_the_viewers_are(monkeypatch, capsys) -> None:
    from backend.core import supervisor_ipc as ipc
    monkeypatch.setattr(dh, "ask_owned_kernel_to_stop", lambda sig: 4321)
    monkeypatch.setattr(dh, "owned_runner", lambda: None)
    viewer = _viewer(monkeypatch, ["interrupt", "interrupt"])
    viewer._is_tty = True
    viewer.attach()
    out = capsys.readouterr().out
    assert f"\n{ipc._CYAN}[JARVIS]{ipc._RESET} Stopping JARVIS (this terminal started it)" in out
    assert f"\n{ipc._DIM}[JARVIS] Detached — JARVIS finishes shutting down on its own.{ipc._RESET}" in out


def test_on_a_terminal_an_attached_viewer_detaches_dimmed(monkeypatch, capsys) -> None:
    from backend.core import supervisor_ipc as ipc
    monkeypatch.setattr(dh, "ask_owned_kernel_to_stop", lambda sig: None)
    monkeypatch.setattr(dh, "owned_runner", lambda: None)
    viewer = _viewer(monkeypatch, ["interrupt"])
    viewer._is_tty = True
    viewer.attach()
    assert f"\n{ipc._DIM}[JARVIS] Detached — the daemon keeps running.{ipc._RESET}" in capsys.readouterr().out


# -- the terminal's Ctrl+C reaches the viewer itself (2026-11-28, live) ----------------------------
#
# The launcher waited on its viewer with subprocess.call. A terminal's Ctrl+C
# goes to the whole foreground group, and subprocess.call answers it by
# killing its child 0.25 s later: the viewer died before it had asked the
# kernel to stop, and JARVIS kept running with no terminal. These drive the
# launcher's real helper under a real terminal (a pty) with a stand-in viewer
# that takes longer than that to answer, as the real one does.

def _helper_source() -> str:
    """The launcher's real helper (``body_interpreter.hand_terminal_to``, which
    the kernel's ``_hand_terminal_to`` hands to), named as the launcher calls it."""
    import ast
    src = (ROOT / "backend" / "core" / "body_interpreter.py").read_text(encoding="utf-8")
    [fn] = [n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "hand_terminal_to"]
    return ("import os, sys\nfrom typing import Any, Optional, Sequence\n"
            + ast.get_source_segment(src, fn) + "\n_hand_terminal_to = hand_terminal_to\n")


_SLOW_VIEWER = """
import os, signal, sys, time
out = sys.argv[1]
def asked(signum, frame):
    time.sleep(0.8)                      # longer than subprocess.call's 0.25 s
    open(out, "a").write(f"asked pid={os.getpid()} runner={os.environ.get('JARVIS_OWNED_RESTART_RUNNER', '')}\\n")
    sys.exit(0)
signal.signal(signal.SIGINT, asked)
open(out, "a").write(f"watching pid={os.getpid()}\\n")
time.sleep(60)
"""


def _under_a_terminal(tmp_path, launcher_body: str):
    """Run a launcher in its own terminal, press Ctrl+C once the viewer
    watches; what the viewer wrote, and the launcher's pid."""
    import pty
    out = tmp_path / "viewer.out"
    viewer = tmp_path / "viewer.py"
    viewer.write_text(_SLOW_VIEWER)
    launcher = tmp_path / "launcher.py"
    launcher.write_text(
        "import os as _early_os, signal as _early_signal, sys as _early_sys\n" + _helper_source() + "\n"
        f"ARGV = [{sys.executable!r}, {str(viewer)!r}, {str(out)!r}]\n"
        "ENV = dict(_early_os.environ, JARVIS_OWNED_RESTART_RUNNER='4242:1.5')\n" + launcher_body)
    pid, master = pty.fork()
    if pid == 0:                                             # the terminal's foreground process
        os.execv(sys.executable, [sys.executable, str(launcher)])
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not (out.exists() and "watching" in out.read_text()):
            time.sleep(0.05)
        assert out.exists(), "the viewer never started"
        os.write(master, b"\x03")                            # Ctrl+C, as the terminal sends it: to the group
        deadline = time.monotonic() + 15
        import select
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.05)[0]:     # read what it prints: a full terminal blocks its writer
                try:
                    os.read(master, 4096)
                except OSError:
                    pass
            done, _status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
        else:
            raise AssertionError("the launcher did not end")
        time.sleep(1.2)                                      # a viewer that outlived a killed-off waiter would write now
    finally:
        os.close(master)
    return out.read_text(), pid


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX terminal")
def test_ctrl_c_in_the_restart_terminal_is_answered_by_the_viewer_itself(tmp_path) -> None:
    said, launcher_pid = _under_a_terminal(tmp_path, "_early_os._exit(_hand_terminal_to(ARGV, env=ENV))\n")
    assert f"watching pid={launcher_pid}" in said            # the viewer IS the terminal's process: no waiter
    assert f"asked pid={launcher_pid} runner=4242:1.5" in said   # it answered Ctrl+C, with the runner it owns


@pytest.mark.skipif(sys.platform == "win32", reason="a POSIX terminal")
def test_a_waiting_launcher_kills_the_viewer_before_it_can_ask(tmp_path) -> None:
    """The defect itself, kept as the reason the launcher does not wait."""
    said, launcher_pid = _under_a_terminal(
        tmp_path, "import subprocess\n_early_os._exit(subprocess.call(ARGV, env=ENV))\n")
    assert "watching" in said and "asked" not in said and f"watching pid={launcher_pid}" not in said


def test_both_handovers_of_the_terminal_use_the_one_helper() -> None:
    src = (ROOT / "unified_supervisor.py").read_text(encoding="utf-8")
    assert src.count("_hand_terminal_to(") == 2              # its definition, the --restart viewer
    assert "_body_interpreter().hand_terminal_to(" in src     # which is the trampoline's own
    trampoline = (ROOT / "backend" / "core" / "body_interpreter.py").read_text(encoding="utf-8")
    assert "code = hand_terminal_to(" in trampoline           # the venv relaunch uses the same one
    assert "_sp.call(argv)" not in src and "_early_os._exit(_sp.call(" not in src


def test_the_kernels_handover_passes_its_environment_to_the_one_helper(monkeypatch) -> None:
    """The --restart viewer is handed the environment that names its runner
    (JARVIS_OWNED_RESTART_RUNNER): the kernel's _hand_terminal_to must pass it on."""
    import ast
    import types
    src = (ROOT / "unified_supervisor.py").read_text(encoding="utf-8")
    picked = [n for n in ast.parse(src).body
              if isinstance(n, ast.FunctionDef) and n.name in ("_body_interpreter", "_hand_terminal_to")]
    ns = {"__file__": str(ROOT / "unified_supervisor.py")}
    exec(compile(ast.Module(body=picked, type_ignores=[]), "unified_supervisor.py", "exec"), ns)  # noqa: S102
    seen = []
    fake = types.SimpleNamespace(hand_terminal_to=lambda argv, env=None: seen.append((argv, env)) or 7)
    monkeypatch.setitem(sys.modules, "_jarvis_body_interpreter", fake)
    assert ns["_hand_terminal_to"](["viewer"], env={"JARVIS_OWNED_RESTART_RUNNER": "1:2"}) == 7
    assert seen == [(["viewer"], {"JARVIS_OWNED_RESTART_RUNNER": "1:2"})]
