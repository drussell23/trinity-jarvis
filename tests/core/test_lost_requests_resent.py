"""A command whose answer is lost is sent again, when its answer is overdue
by what has been measured -- never waited out for the whole of its time.

2026-11-28..30: the ghost display's holder ran BetterDisplay's
``set -connected=off`` at shutdown and waited all 8 s for an answer that
never came; the same command sent next answered in 50 ms. BetterDisplay's
command line asks the running app over distributed notifications, and a
request (or its answer) is lost now and then. The display stayed attached.

Every command run here is harmless: ``/bin/sh`` writing to the test's own
temporary directory, sleeping, or exiting.
"""
from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import textwrap
import time
import types
from pathlib import Path
from typing import Any, List, Optional

import pytest

from backend.core import bounded_subprocess as bs
from backend.core import last_act
from backend.core.ouroboros.governance.link_transport import RttEstimator
from backend.system import ghost_display_reconciler as gdr

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _fresh_breakers():
    bs.reset_for_tests()
    yield
    bs.reset_for_tests()


def _lossy(tmp_path: Path, lost: int) -> List[str]:
    """A command whose first *lost* sends never answer (they sleep far past
    any bound here) and whose next one answers at once. Each send is counted
    in ``sends``."""
    count = tmp_path / "sends"
    return ["/bin/sh", "-c",
            f'n=$(cat "{count}" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "{count}"; '
            f'if [ $n -le {lost} ]; then exec sleep 60; fi; echo answered']


def _sends(tmp_path: Path) -> int:
    path = tmp_path / "sends"
    return int(path.read_text().strip()) if path.exists() else 0


# -- the schedule ---------------------------------------------------------------------------------

@pytest.mark.parametrize("first, budget, given", [
    (None, 8.0, [8.0]),                       # not to be resent: all of it, once
    (0.0, 8.0, [8.0]),
    (-1.0, 8.0, [8.0]),
    (8.0, 8.0, [8.0]),                        # overdue no sooner than the budget ends
    (9.0, 8.0, [8.0]),
    (1.0, 8.0, [1.0, 2.0, 4.0, 1.0]),         # doubled per send, the last given what is left
    (1.0, 7.0, [1.0, 2.0, 4.0]),
    (0.5, 2.0, [0.5, 1.0, 0.5]),
    (1.0, 0.0, [0.0]),
])
def test_each_send_is_given_twice_the_last_within_the_budget(first, budget, given):
    assert list(last_act.attempts(first, budget)) == given
    assert sum(last_act.attempts(first, budget)) == pytest.approx(max(0.0, budget))


@pytest.mark.parametrize("raw, want", [("", None), ("soon", None), ("0", None), ("-2", None), ("0.75", 0.75)])
def test_the_holder_resends_only_when_its_owner_said_when(monkeypatch, raw, want):
    monkeypatch.setenv(last_act.RESEND_ENV, raw)
    assert last_act.resend_after_s() == want


def test_a_heartbeat_deadline_is_the_timeout_never_under_the_heartbeat(monkeypatch):
    from backend.core.ouroboros.governance import link_transport as lt
    monkeypatch.setattr(lt, "heartbeat_interval_s", lambda: 2.0)
    est = RttEstimator()
    assert est.deadline_s() == 2.0                                            # nothing measured
    est.observe(0.1)
    assert est.deadline_s() == 2.0                                            # measured under the floor
    est.observe(9.0)
    assert est.deadline_s() == pytest.approx(est.rto_s()) and est.deadline_s() > 2.0


def test_the_timeout_is_srtt_plus_four_deviations_and_none_before_anything_is_measured():
    est = RttEstimator()
    assert est.rto_s() is None and est.rto_s(1.0) is None
    est.observe(0.2)
    assert est.rto_s() == pytest.approx(0.2 + 4 * 0.1)
    assert est.rto_s(5.0) == 5.0
    est.observe(0.4)
    srtt = est.srtt
    assert srtt is not None and est.rto_s() == pytest.approx(srtt + 4 * (0.75 * 0.1 + 0.25 * 0.2))


# -- the holder --------------------------------------------------------------------------------

def test_the_holder_sends_a_lost_command_again_and_its_answer_is_the_exit_code(tmp_path, capfd):
    began = time.monotonic()
    assert last_act.act(_lossy(tmp_path, lost=2), 20.0, 0.5) == 0
    assert _sends(tmp_path) == 3 and time.monotonic() - began < 10.0       # 0.5 + 1 + an answer, not 20
    err = capfd.readouterr().err
    assert err.count("gave no answer: sent again") == 2
    assert "given 1s" in err and "given 2s" in err


def test_a_holder_not_told_when_to_resend_sends_once(tmp_path):
    assert last_act.act(_lossy(tmp_path, lost=1), 1.0) == last_act.OVERRAN
    assert _sends(tmp_path) == 1


def test_a_command_never_answered_is_overrun_after_every_send(tmp_path):
    assert last_act.act(_lossy(tmp_path, lost=99), 1.5, 0.5) == last_act.OVERRAN
    assert _sends(tmp_path) == 2                                             # 0.5, then the 1.0 left


def test_a_command_that_cannot_be_started_is_not_sent_again(tmp_path):
    assert last_act.act([str(tmp_path / "no-such-program")], 5.0, 0.2) == last_act.NOT_STARTED


def test_a_failing_answer_is_an_answer_and_not_sent_again(tmp_path):
    count = tmp_path / "sends"
    assert last_act.act(["/bin/sh", "-c", f'echo x >> "{count}"; exit 3'], 5.0, 0.2) == 3
    assert count.read_text().count("x") == 1


# -- the kernel's runner -----------------------------------------------------------------------

def test_the_runner_sends_a_lost_command_again_and_says_how_long_the_answer_took(tmp_path):
    cmd = _lossy(tmp_path, lost=1)
    done, took = bs.run_resending(cmd, budget_s=20.0, first_attempt_s=0.5, key="t:resend")
    assert done is not None and done.returncode == 0 and b"answered" in done.stdout
    assert _sends(tmp_path) == 2 and took is not None and took < 0.9           # the answering send's own time
    assert not bs.breaker_open(cmd, key="t:resend")


def test_a_lost_send_is_not_a_hang_but_a_call_no_send_answered_is_one(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_SUBPROC_BREAKER_TRIPS", "2")
    cmd = _lossy(tmp_path, lost=99)
    for _ in range(2):
        assert bs.run_resending(cmd, budget_s=0.6, first_attempt_s=0.2, key="t:hang") == (None, None)
    assert _sends(tmp_path) == 4                                             # 0.2 + 0.4, twice
    assert bs.breaker_open(cmd, key="t:hang")                                # two CALLS, not four sends
    assert bs.run_resending(cmd, budget_s=0.6, first_attempt_s=0.2, key="t:hang") == (None, None)
    assert _sends(tmp_path) == 4                                             # refused: nothing sent


def test_answers_after_lost_sends_keep_the_breaker_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_SUBPROC_BREAKER_TRIPS", "1")
    for n in range(3):
        sub = tmp_path / str(n)
        sub.mkdir()
        cmd = _lossy(sub, lost=1)
        done, _ = bs.run_resending(cmd, budget_s=10.0, first_attempt_s=0.3, key="t:lossy")
        assert done is not None and _sends(sub) == 2
        assert not bs.breaker_open(cmd, key="t:lossy")                       # one trip would open it


def test_a_call_without_a_key_runs_under_its_commands_own_breaker(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("JARVIS_SUBPROC_BREAKER_TRIPS", "1")
    caplog.set_level("INFO", logger=bs.logger.name)
    cmd = _lossy(tmp_path, lost=99)
    assert bs.run_resending(cmd, budget_s=0.6, first_attempt_s=0.2) == (None, None)
    assert bs.breaker_open(cmd)
    said = [r.getMessage() for r in caplog.records if "sent again" in r.getMessage()]
    assert said == [f"[BoundedSubprocess] {bs._key(cmd)!r} gave no answer: sent again, given 0.40s"]
    assert "run_resending" in bs.__all__


def test_an_answer_clears_the_lost_calls_before_it(tmp_path, monkeypatch):
    """Consecutive is consecutive: a call that answered resets the count."""
    monkeypatch.setenv("JARVIS_SUBPROC_BREAKER_TRIPS", "2")
    lost, lossy = tmp_path / "lost", tmp_path / "lossy"
    lost.mkdir()
    lossy.mkdir()
    assert bs.run_resending(_lossy(lost, lost=99), budget_s=0.3, first_attempt_s=None, key="t:k")[0] is None
    assert bs.run_resending(_lossy(lossy, lost=0), budget_s=5.0, first_attempt_s=None, key="t:k")[0] is not None
    assert bs.run_resending(_lossy(lost, lost=99), budget_s=0.3, first_attempt_s=None, key="t:k")[0] is None
    assert not bs.breaker_open(["x"], key="t:k")                             # 1, reset, 1 -- not 2


def test_a_command_that_cannot_run_is_neither_sent_again_nor_counted(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_SUBPROC_BREAKER_TRIPS", "1")
    missing = [str(tmp_path / "no-such-program")]
    began = time.monotonic()
    assert bs.run_resending(missing, budget_s=30.0, first_attempt_s=5.0, key="t:missing") == (None, None)
    assert time.monotonic() - began < 5.0
    assert not bs.breaker_open(missing, key="t:missing")


# -- what may be sent again, and what is learned -------------------------------------------------

@pytest.mark.parametrize("args, may", [
    (("get", "-identifiers"), True),
    (("GET", "-tagID=153", "-connected"), True),
    (("set", "-tagID=153", "-connected=off"), True),
    (("create", "-type=VirtualScreen", "-virtualScreenName=JARVIS GHOST"), False),
    (("discard", "-tagID=153"), False),
    (("help",), False),
    ((), False),
    ((None,), False),
])
def test_only_reading_or_setting_a_state_is_sent_again(args, may):
    assert gdr.resendable(args) is may


class _Unreadable:
    def __str__(self) -> str:
        raise RuntimeError("no words")


def test_an_unreadable_command_is_not_repeated_and_has_no_kind():
    assert gdr.resendable((_Unreadable(), "-x")) is False
    assert gdr.command_shape((_Unreadable(), "-x")) == ()


def test_a_commands_kind_is_what_it_asks_without_which_display():
    assert gdr.command_shape(("set", "-tagID=153", "-connected=off")) == ("set", "-connected=off", "-tagid")
    assert gdr.command_shape(("set", "-connected=off", "-tagID=201")) == ("set", "-connected=off", "-tagid")
    assert gdr.command_shape(("set", "-tagID=1", "-connected=on")) != gdr.command_shape(("set", "-tagID=1",
                                                                                         "-connected=off"))
    assert gdr.command_shape(("get", "-UUID=x", "-connected")) == ("get", "-connected", "-uuid")
    assert gdr.command_shape(("Get", "-identifiers")) == ("get", "-identifiers")
    assert gdr.command_shape(()) == ()


def _bare_manager(monkeypatch: Any) -> Any:
    from backend.system import phantom_hardware_manager as phm
    monkeypatch.setenv("JARVIS_BETTERDISPLAY_RESEND_FLOOR_S", "1.0")
    return object.__new__(phm.PhantomHardwareManager)


def test_the_floor_is_a_second_unless_set_and_bounded(monkeypatch):
    from backend.system import phantom_hardware_manager as phm
    monkeypatch.delenv("JARVIS_BETTERDISPLAY_RESEND_FLOOR_S", raising=False)
    assert phm.betterdisplay_resend_floor_s() == 1.0
    monkeypatch.setenv("JARVIS_BETTERDISPLAY_RESEND_FLOOR_S", "2.5")
    assert phm.betterdisplay_resend_floor_s() == 2.5
    monkeypatch.setenv("JARVIS_BETTERDISPLAY_RESEND_FLOOR_S", "5000")
    assert phm.betterdisplay_resend_floor_s() == 600.0


def test_an_unreadable_measure_is_the_floor(monkeypatch):
    manager = _bare_manager(monkeypatch)
    manager._latency = object()                                               # nothing a measure can be read from
    assert manager._resend_after(("set", "-tagID=7", "-connected=off")) == 1.0


def test_an_answer_is_overdue_by_its_kinds_measure_else_the_slowest_kinds_else_the_floor(monkeypatch):
    manager = _bare_manager(monkeypatch)
    off = ("set", "-tagID=7", "-connected=off")
    assert manager._resend_after(off) == 1.0                                  # nothing measured
    manager._observe(("get", "-identifiers"), 0.1)
    manager._observe(("set", "-tagID=9", "-connected=on"), 2.0)
    assert manager._resend_after(off) == pytest.approx(2.0 + 4 * 1.0)         # the slowest kind measured
    manager._observe(("set", "-tagID=153", "-connected=off"), 0.5)            # its own kind, any display
    assert manager._resend_after(off) == pytest.approx(0.5 + 4 * 0.25)
    manager._observe(("get", "-tagID=1", "-connected"), 0.01)
    assert manager._resend_after(("get", "-tagID=2", "-connected")) == 1.0    # never under the floor


def test_every_betterdisplay_answer_is_learned_and_what_may_be_repeated_is_resent(monkeypatch):
    manager = _bare_manager(monkeypatch)
    manager._cli_ready = True
    manager._cached_cli_path = "/opt/homebrew/bin/betterdisplaycli"
    calls: List[tuple] = []

    async def ready(*, launch: bool = True) -> None:
        return None
    manager._ensure_cli_ready = ready
    manager._observe(("set", "-tagID=7", "-connected=off"), 0.5)
    manager._observe(("get", "-identifiers"), 3.0)                            # slower, and not its kind

    def resending(cmd, *, budget_s, first_attempt_s, key=None, text=False):
        calls.append(("resend", tuple(cmd), budget_s, first_attempt_s))
        return subprocess.CompletedProcess(cmd, 0, b"", b""), 0.4

    def once(cmd, *, timeout, key=None, **_kw):
        calls.append(("once", tuple(cmd), timeout))
        return subprocess.CompletedProcess(cmd, 0, b"", b"")
    monkeypatch.setattr(bs, "run_resending", resending)
    monkeypatch.setattr(bs, "run_bounded", once)
    cli = "/opt/homebrew/bin/betterdisplaycli"

    asyncio.run(manager._exec(cli, "set", "-tagID=7", "-connected=off", timeout=10.0))
    assert calls[-1] == ("resend", (cli, "set", "-tagID=7", "-connected=off"), 10.0,
                         pytest.approx(0.5 + 4 * 0.25))
    asyncio.run(manager._exec(cli, "discard", "-tagID=7", timeout=10.0))
    assert calls[-1][0] == "once"                                             # never repeated
    shapes = manager._latency
    assert shapes[("set", "-connected=off", "-tagid")].srtt == pytest.approx(0.5 * 0.875 + 0.4 * 0.125)
    assert ("discard", "-tagid") in shapes                                    # its time is learned too
    asyncio.run(manager._exec("/bin/echo", "x", timeout=1.0))
    assert calls[-1][0] == "once" and ("x",) not in shapes                    # not BetterDisplay's: not learned


def test_the_holder_is_told_when_its_detach_is_overdue_by_what_was_measured(monkeypatch):
    from backend.system import phantom_hardware_manager as phm
    seen: dict = {}

    def start(argv: List[str], resend_after_s: Optional[float] = None) -> Any:
        seen.update(argv=argv, resend_after_s=resend_after_s)
        return None
    manager = _bare_manager(monkeypatch)
    monkeypatch.setenv("JARVIS_GHOST_DISPLAY_LEAVES_WITH_JARVIS", "true")
    monkeypatch.setattr(phm.PhantomHardwareManager, "_start_holder", staticmethod(start))
    manager._cached_cli_path, manager._spawn_holder = "/opt/homebrew/bin/betterdisplaycli", None

    async def named(**_kw: Any) -> str:
        return "-tagID=7"
    manager._ghost_selector = named
    manager._observe(("set", "-tagID=7", "-connected=on"), 1.5)
    asyncio.run(manager._hold_for_owner())
    assert seen["argv"] == ["/opt/homebrew/bin/betterdisplaycli", "set", "-tagID=7", "-connected=off"]
    assert seen["resend_after_s"] == pytest.approx(1.5 + 4 * 0.75)            # its kind unmeasured: the slowest
    manager._observe(("set", "-tagID=7", "-connected=off"), 0.5)
    manager._holder = None
    asyncio.run(manager._hold_for_owner())
    assert seen["resend_after_s"] == pytest.approx(0.5 + 4 * 0.25)            # its own kind, once measured


def test_the_holder_is_started_with_when_to_resend_in_its_environment(monkeypatch, tmp_path):
    from backend.core.ouroboros.cli import audio_daemon_reflex
    from backend.system import phantom_hardware_manager as phm
    envs: List[dict] = []

    def spawn(argv: List[str], *, cwd: Any = None, env: Any = None, log: Any = None, pass_fds: Any = ()) -> Any:
        envs.append(dict(env))
        return types.SimpleNamespace(pid=1)
    monkeypatch.setattr(audio_daemon_reflex, "spawn_detached", spawn)
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path))
    monkeypatch.delenv(last_act.RESEND_ENV, raising=False)
    phm.PhantomHardwareManager._start_holder(["/bin/true"], resend_after_s=1.25)
    phm.PhantomHardwareManager._start_holder(["/bin/true"])
    assert envs[0][last_act.RESEND_ENV] == "1.25" and last_act.RESEND_ENV not in envs[1]


# -- the holder's account stays in its own log ---------------------------------------------------

_DETACH = textwrap.dedent("""
    import os, sys
    sys.path.insert(0, sys.argv[1])
    from brainstem import parent_watch as pw
    print(repr(pw._detach_dead_output()), file=sys.stderr, flush=True)
    os.write(1, b"out-after\\n")
    os.write(2, b"err-after\\n")
    pw._record("recorded")
""")


def _detach_with(stdout: Any, stderr: Any, log: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "JARVIS_PARENT_WATCH_LOG": str(log)}
    return subprocess.run([sys.executable, "-c", _DETACH, str(ROOT)], stdout=stdout, stderr=stderr,
                          env=env, timeout=60)


def _recorded(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.endswith("[ParentWatch] recorded"))


def test_output_to_a_file_is_left_where_its_owner_sent_it(tmp_path):
    log, out, err = tmp_path / "watch.log", tmp_path / "out.log", tmp_path / "err.log"
    with open(out, "wb") as o, open(err, "wb") as e:
        _detach_with(o, e, log)
    assert out.read_text() == "out-after\n"
    assert err.read_text().startswith("False\nerr-after\n") and _recorded(err.read_text()) == 1
    assert _recorded(log.read_text()) == 1 and "after" not in log.read_text()


def test_output_to_a_pipe_is_severed_into_the_watchs_log_and_a_file_beside_it_is_not(tmp_path):
    log, err = tmp_path / "watch.log", tmp_path / "err.log"
    with open(err, "wb") as e:
        done = _detach_with(subprocess.PIPE, e, log)
    assert done.stdout == b""                                                 # the pipe: severed
    assert log.read_text().startswith("out-after\n") and _recorded(log.read_text()) == 1
    assert err.read_text().startswith("True\nerr-after\n")                   # the file: kept
    assert _recorded(err.read_text()) == 1                                    # and still told


def test_a_pipe_on_stderr_is_severed_and_each_record_written_once(tmp_path):
    log = tmp_path / "watch.log"
    with open(tmp_path / "out.log", "wb") as o:
        done = _detach_with(o, subprocess.PIPE, log)
    assert done.stderr == b""
    assert log.read_text().startswith("True\nerr-after\n") and _recorded(log.read_text()) == 1


def test_a_closed_or_unreadable_descriptor_is_not_a_reader_to_sever():
    from brainstem import parent_watch as pw
    read_fd, write_fd = os.pipe()
    try:
        assert pw._drained_by_a_reader(write_fd) is True
    finally:
        os.close(read_fd)
        os.close(write_fd)
    assert pw._drained_by_a_reader(write_fd) is False
    with open(os.devnull, "wb") as f:
        assert pw._drained_by_a_reader(f.fileno()) is False
