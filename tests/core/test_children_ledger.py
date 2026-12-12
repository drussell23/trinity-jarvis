"""backend.core.owned_process.ChildLedger -- a dead kernel's own children end;
nothing else is ever signalled.

2026-11-25: a ``say`` started at the 10:52 boot outlived its kernel by 12 hours,
holding CoreAudio. The ledger writes down every child the spawn seam makes;
the kernel's OWN ones end at its exit, and are swept at the next boot if it
died first -- verified by start time and executable, never across a reboot,
never one whose supervisor still runs, never this process's own group. Every
subject here is a ``sleep`` this test started (harmless if signalled).
"""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path
from typing import List

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")

from backend.core import owned_process as op  # noqa: E402

SLEEP = "/bin/sleep"


@pytest.fixture
def ledger(tmp_path):
    (tmp_path / "children").mkdir()
    led = op.ChildLedger(tmp_path / "children" / "ledger.json")
    op.reset_child_ledger(led)
    yield led
    op.reset_child_ledger(None)


@pytest.fixture
def children():
    made: List[subprocess.Popen] = []

    def make(*args: str, session: bool = True, **popen) -> subprocess.Popen:
        p = subprocess.Popen(list(args) or [SLEEP, "60"], start_new_session=session, **popen)
        made.append(p)
        return p
    yield make
    for p in made:
        if p.poll() is None:
            p.kill()
        p.wait()
        for stream in (p.stdin, p.stdout):
            if stream is not None:
                stream.close()


def group_with_member(children, member: str = f"{SLEEP} 60"):
    """A session leader (``sh``) that starts *member* in its group, says the
    member's pid, and holds until its stdin closes: no timing guesses."""
    leader = children("/bin/sh", "-c", f"{member} & echo $!; read x", stdin=subprocess.PIPE,
                      stdout=subprocess.PIPE)
    member_pid = int(leader.stdout.readline())
    return leader, member_pid


def let_go(leader: subprocess.Popen) -> None:
    """The leader exits (its stdin closes); the member stays in its group."""
    leader.stdin.close()
    leader.wait()


def alive(pid: int) -> bool:
    return op._identity(pid) is not None


def dead_owner(led: op.ChildLedger) -> None:
    """Make every record look like it belongs to a supervisor that died: the
    pid is this one, but its recorded start time is not this process's."""
    raw = json.loads(led.path().read_text())
    for c in raw["children"]:
        c["supervisor_started"] = 1.0
    led.path().write_text(json.dumps(raw))


def edit(led: op.ChildLedger, **fields) -> None:
    raw = json.loads(led.path().read_text())
    for c in raw["children"]:
        c.update(fields)
    led.path().write_text(json.dumps(raw))


def wait_gone(pid: int) -> bool:
    """Polled on the evidence (the repo's adaptive poll), bounded by the reap
    budget the ledger itself uses."""
    from backend.core import adaptive_poll
    from backend.core.bounded_subprocess import _reap_budget_s, _reap_grace_s
    return bool(adaptive_poll.until_sync(lambda: not alive(pid), budget_s=_reap_grace_s() + _reap_budget_s(),
                                         first_pause_s=op._EXIT_FIRST_PAUSE_S))


# ---------------------------------------------------------------- writing it down
def test_a_child_is_written_down_by_who_it_is(ledger, children) -> None:
    p = children()
    rec = ledger.record(p.pid, owned=True, purpose="say")
    assert rec is not None and rec.pid == p.pid and rec.pgid == p.pid and rec.owned and rec.purpose == "say"
    assert os.path.basename(rec.exe) == "sleep" and rec.started > 0 and rec.boot > 0
    assert rec.supervisor_pid == os.getpid() and rec.supervisor_started > 0
    assert [r.pid for r in ledger._load()] == [p.pid]


def test_the_ledger_file_is_private(ledger, children) -> None:
    ledger.record(children().pid, owned=False)
    assert stat.S_IMODE(ledger.path().stat().st_mode) == 0o600


def test_a_child_already_gone_is_not_written_down(ledger) -> None:
    p = subprocess.Popen(["/usr/bin/true"])
    p.wait()
    assert ledger.record(p.pid, owned=True) is None and ledger._load() == []


def test_gone_children_are_forgotten_on_the_next_write(ledger, children) -> None:
    first, second = children(), children()
    ledger.record(first.pid, owned=True)
    first.kill()
    first.wait()
    ledger.record(second.pid, owned=True)
    assert [r.pid for r in ledger._load()] == [second.pid]


def test_writes_from_many_threads_lose_none(ledger, children) -> None:
    procs = [children() for _ in range(12)]
    threads = [threading.Thread(target=ledger.record, args=(p.pid,), kwargs={"owned": True}) for p in procs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(r.pid for r in ledger._load()) == sorted(p.pid for p in procs)


@pytest.mark.parametrize("content", ["{not json", json.dumps({"schema": "other", "children": []}),
                                     json.dumps([1, 2, 3])])
def test_an_unreadable_ledger_starts_afresh(ledger, children, content) -> None:
    ledger.path().write_text(content)
    p = children()
    assert ledger.record(p.pid, owned=True) is not None
    assert [r.pid for r in ledger._load()] == [p.pid]


def test_a_malformed_entry_is_skipped_not_fatal(ledger, children) -> None:
    p = children()
    ledger.record(p.pid, owned=True)
    raw = json.loads(ledger.path().read_text())
    raw["children"].append({"pid": "x"})
    ledger.path().write_text(json.dumps(raw))
    assert [r.pid for r in ledger._load()] == [p.pid]


# ------------------------------------------------------------------ at exit
def test_at_exit_the_kernels_own_children_end_and_others_are_only_said(ledger, children) -> None:
    mine, theirs = children(), children()
    ledger.record(mine.pid, owned=True, purpose="say")
    ledger.record(theirs.pid, owned=False, purpose="watchdog sentinel")
    report = ledger.reap_mine()
    assert wait_gone(mine.pid) and alive(theirs.pid)
    assert len(report.reaped) == 1 and "say" in report.reaped[0]
    assert len(report.reported) == 1 and "watchdog sentinel" in report.reported[0]


def test_at_exit_another_supervisors_children_are_left_alone(ledger, children) -> None:
    p = children()
    ledger.record(p.pid, owned=True)
    edit(ledger, supervisor_pid=1)                                  # recorded by some other supervisor
    report = ledger.reap_mine()
    assert alive(p.pid) and report.reaped == []
    assert [r.pid for r in ledger._load()] == [p.pid]


def test_at_exit_a_whole_owned_group_ends(ledger, children) -> None:
    leader, member = group_with_member(children)
    ledger.record(leader.pid, owned=True)
    ledger.reap_mine()
    assert wait_gone(leader.pid) and wait_gone(member)


def test_a_group_member_that_ignores_term_is_still_ended(ledger, children) -> None:
    # The leader ends on TERM; its member ignores TERM. The group is waited on
    # whole -- not just the leader -- so the member gets the KILL.
    leader, member = group_with_member(children, f"(trap '' TERM; exec {SLEEP} 60)")
    ledger.record(leader.pid, owned=True)
    ledger.reap_mine()
    assert wait_gone(leader.pid) and wait_gone(member)


def test_a_child_in_this_process_group_is_ended_alone_never_its_group(ledger, children) -> None:
    p = children(session=False)                                     # shares the test's own group
    ledger.record(p.pid, owned=True)
    assert ledger._load()[0].pgid == os.getpgrp()
    ledger.reap_mine()                                              # must not killpg our own group
    assert wait_gone(p.pid)


# ------------------------------------------------------------------- at boot
def test_at_boot_a_dead_kernels_own_child_ends(ledger, children) -> None:
    p = children()
    ledger.record(p.pid, owned=True, purpose="say")
    dead_owner(ledger)
    report = ledger.sweep()
    assert wait_gone(p.pid) and ledger._load() == []
    assert report.reaped == [f"sleep[{p.pid}] (say)"] and report.dropped == 0   # ended, not "would not end"


def test_at_boot_a_child_whose_supervisor_still_runs_is_left_to_it(ledger, children) -> None:
    p = children()
    ledger.record(p.pid, owned=True)
    report = ledger.sweep()                                         # its supervisor (this process) runs
    assert alive(p.pid) and len(report.skipped) == 1 and [r.pid for r in ledger._load()] == [p.pid]


def test_at_boot_nothing_from_before_a_reboot_is_signalled(ledger, children, monkeypatch) -> None:
    p = children()
    ledger.record(p.pid, owned=True)
    dead_owner(ledger)
    edit(ledger, boot=1.0)                                          # recorded under another boot
    report = ledger.sweep()
    assert alive(p.pid) and report.reaped == [] and report.dropped == 1 and ledger._load() == []


def test_at_boot_a_reused_pid_is_never_signalled(ledger, children) -> None:
    # The recorded child is gone and an unrelated session leader now holds its
    # pid -- and so its group id: neither it nor its group is signalled.
    p = children()                                                  # a session leader (pgid == pid)
    ledger.record(p.pid, owned=True)
    dead_owner(ledger)
    edit(ledger, started=1.0)                                       # the pid now names another process
    report = ledger.sweep()
    assert alive(p.pid) and report.reaped == [] and report.dropped == 1


def test_at_boot_a_different_program_under_the_pid_is_never_signalled(ledger, children) -> None:
    p = children()
    ledger.record(p.pid, owned=True)
    dead_owner(ledger)
    edit(ledger, exe="/usr/bin/say")
    report = ledger.sweep()
    assert alive(p.pid) and report.reaped == []


def test_at_boot_a_start_time_within_the_platforms_resolution_is_the_same_process(ledger, children) -> None:
    p = children()
    rec = ledger.record(p.pid, owned=True)
    dead_owner(ledger)
    edit(ledger, started=rec.started + op.start_resolution_s() / 2)
    ledger.sweep()
    assert wait_gone(p.pid)


def test_at_boot_not_owned_children_are_said_and_never_signalled(ledger, children) -> None:
    p = children()
    ledger.record(p.pid, owned=False, purpose="training hand-off")
    dead_owner(ledger)
    report = ledger.sweep()
    assert alive(p.pid) and report.reaped == [] and "training hand-off" in report.reported[0]
    assert ledger._load() == []


def test_at_boot_the_group_a_dead_leader_left_behind_ends(ledger, children) -> None:
    # The leader exits; the child it started stays in the group it led.
    leader, member = group_with_member(children)
    ledger.record(leader.pid, owned=True)
    let_go(leader)
    assert _pgid(member) == leader.pid, "the member should still be in the leader's group"
    dead_owner(ledger)
    report = ledger.sweep()
    assert wait_gone(member) and "its group, after it" in report.reaped[0]


def test_at_boot_a_group_member_older_than_the_record_is_never_signalled(ledger, children) -> None:
    leader, member = group_with_member(children)
    rec = ledger.record(leader.pid, owned=True)
    let_go(leader)
    dead_owner(ledger)
    edit(ledger, started=rec.started + 3600)                        # the member predates what was recorded
    try:
        report = ledger.sweep()
        assert alive(member) and report.reaped == []
    finally:
        os.kill(member, 9)


def test_at_boot_a_gone_owned_child_is_simply_forgotten(ledger, children) -> None:
    p = children(session=False)
    ledger.record(p.pid, owned=True)
    p.kill()
    p.wait()
    dead_owner(ledger)
    report = ledger.sweep()
    assert report.reaped == [] and report.dropped == 1 and ledger._load() == []


def test_this_processs_own_group_is_never_signalled_whole() -> None:
    assert not op.ChildLedger._signallable_group(os.getpgrp())
    assert not op.ChildLedger._signallable_group(1) and not op.ChildLedger._signallable_group(0)


def test_a_sweep_that_fails_says_so_and_never_raises(ledger, monkeypatch, caplog) -> None:
    import logging
    monkeypatch.setattr(op, "_boot_time", lambda: (_ for _ in ()).throw(RuntimeError("no boot time")))
    with caplog.at_level(logging.WARNING, logger="JARVIS.OwnedProcess"):
        report = ledger.sweep()
    assert report.reaped == [] and any("boot sweep failed" in r.getMessage() for r in caplog.records)


def test_the_kernel_installs_the_seam_and_sweeps_before_its_loop_and_reaps_after() -> None:
    import ast
    src = (Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text()
    lines = src.splitlines()
    run_at = next(i for i, l in enumerate(lines) if "asyncio.run(_run_kernel_with_bounded_teardown(args))" in l)
    install_at = next(i for i, l in enumerate(lines) if l.strip() == "_spawn_seam.install()")
    sweep_at = next(i for i, l in enumerate(lines) if "_owned_process.child_ledger().sweep()" in l)
    end_at = next(i for i, l in enumerate(lines) if l.strip() == "_end_own_children()")
    assert install_at < sweep_at < run_at < end_at
    ast.parse(src)


# ------------------------------------- the kernel's exit: observer first, reap always
class _Ledger:
    def __init__(self, said: List[str]) -> None:
        self.said = said

    def reap_mine(self) -> None:
        self.said.append("reap")


def _exit_with(monkeypatch, stop):
    import unified_supervisor
    from backend.core import owned_process
    from backend.core.sovereign_observer import launch
    said: List[str] = []
    monkeypatch.setattr(owned_process, "child_ledger", lambda: _Ledger(said))
    monkeypatch.setattr(launch, "stop", lambda: stop(said))
    return said, unified_supervisor._end_own_children


def test_the_observer_takes_its_final_sample_before_the_kernel_reaps() -> None:
    def stop(said):
        said.append("stop")
        return "observer 1 stopped (0)"
    with pytest.MonkeyPatch.context() as mp:
        said, end = _exit_with(mp, stop)
        end()
    assert said == ["stop", "reap"]


@pytest.mark.parametrize("failure", [OSError(9, "Bad file descriptor"), KeyboardInterrupt()])
def test_the_kernel_reaps_its_children_however_the_observer_stop_ends(failure) -> None:
    def stop(said):
        said.append("stop")
        raise failure
    with pytest.MonkeyPatch.context() as mp:
        said, end = _exit_with(mp, stop)
        with pytest.raises(type(failure)):
            end()
    assert said == ["stop", "reap"]


def _pgid(pid: int) -> int:
    try:
        return os.getpgid(pid)
    except OSError:
        return -1


# ------------------------------------------------- each part, at its boundary
def test_the_ledger_lives_in_the_runtime_folder(tmp_path, monkeypatch) -> None:
    from backend.core import state_dirs
    monkeypatch.setenv(state_dirs.HOME_ENV, str(tmp_path / "home"))
    state_dirs.reset_for_tests()
    try:
        expected = state_dirs.get().runtime_dir / "children" / "ledger.json"
        led = op.ChildLedger()
        assert led.path() == expected and led.path() is led.path() and expected.parent.is_dir()
    finally:
        state_dirs.reset_for_tests()


def test_a_record_cannot_be_changed_once_made() -> None:
    import dataclasses
    rec = op.ChildRecord(pid=2, pgid=2, started=1.0, exe="", boot=1.0, supervisor_pid=3,
                         supervisor_started=1.0, owned=True)
    with pytest.raises(dataclasses.FrozenInstanceError):
        rec.pid = 4  # type: ignore[misc]


@pytest.mark.parametrize("ticks, expected", [(250, 0.004), (100, 0.01)])
def test_linux_start_times_are_as_fine_as_its_clock_ticks(monkeypatch, ticks, expected) -> None:
    monkeypatch.setattr(op.sys, "platform", "linux")
    monkeypatch.setattr(op.os, "sysconf", lambda name: ticks if name == "SC_CLK_TCK" else 0)
    assert op.start_resolution_s() == pytest.approx(expected)


def test_linux_without_a_tick_rate_assumes_the_common_one(monkeypatch) -> None:
    def no_rate(name):
        raise ValueError(name)
    monkeypatch.setattr(op.sys, "platform", "linux")
    monkeypatch.setattr(op.os, "sysconf", no_rate)
    assert op.start_resolution_s() == pytest.approx(0.01)


def test_macos_start_times_are_microseconds(monkeypatch) -> None:
    monkeypatch.setattr(op.sys, "platform", "darwin")
    assert op.start_resolution_s() == pytest.approx(1e-6)


def test_start_times_exactly_one_resolution_apart_are_the_same_process(monkeypatch) -> None:
    monkeypatch.setattr(op, "start_resolution_s", lambda: 0.5)
    assert op._same(1000.0, 1000.5) and op._same(1000.5, 1000.0)
    assert not op._same(1000.0, 1000.75)


def test_a_child_whose_executable_cannot_be_read_is_still_identified(children, monkeypatch) -> None:
    import psutil
    p = children()

    def denied(self):
        raise psutil.AccessDenied(self.pid)
    monkeypatch.setattr(psutil.Process, "exe", denied)
    ident = op._identity(p.pid)
    assert ident is not None and ident[1] == "" and ident[0] == pytest.approx(psutil.Process(p.pid).create_time())


def test_what_a_sweep_did_is_said_in_full() -> None:
    report = op.SweepReport(reaped=["sleep[5] (say)"], reported=["sleep[6]"], skipped=["sleep[7]"], dropped=2)
    assert report.said() == ("ended 1: sleep[5] (say); left running (not owned, so not signalled) 1: sleep[6]; "
                             "skipped 1: sleep[7]; forgot 2 gone or from before this boot")
    assert op.SweepReport().said() == "nothing to do"


def test_the_ledger_is_held_against_other_writers_too(ledger) -> None:
    # The lock is an flock, so a writer in another process waits as well
    # (a second open of the lock file conflicts just as another process would).
    import fcntl
    with ledger._held():
        fd = os.open(str(ledger.path().with_name(ledger.path().name + ".lock")), os.O_RDWR)
        try:
            with pytest.raises(BlockingIOError):
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(fd)


def test_writing_leaves_no_descriptor_open(ledger, children) -> None:
    p = children()
    ledger.record(p.pid, owned=True)
    before = len(os.listdir("/dev/fd"))
    for _ in range(20):
        ledger.record(p.pid, owned=True)
    assert len(os.listdir("/dev/fd")) == before


def test_after_a_fork_the_supervisor_is_this_process(ledger) -> None:
    ledger._me = (os.getpid() + 100000, 5.0)                       # what the parent had cached
    me_pid, me_started = ledger._myself()
    assert me_pid == os.getpid() and me_started != 5.0


def test_an_unreadable_ledger_is_said(ledger, children, caplog) -> None:
    import logging
    ledger.path().write_text("{not json")
    with caplog.at_level(logging.WARNING, logger="JARVIS.OwnedProcess"):
        ledger.record(children().pid, owned=True)
    assert any("unreadable" in r.getMessage() for r in caplog.records)


def test_every_write_is_on_disk_before_it_replaces_the_ledger(ledger, children, monkeypatch) -> None:
    synced: List[int] = []
    real = os.fsync

    def fsync(fd: int) -> None:
        synced.append(os.fstat(fd).st_size)                         # what is on disk when it is synced
        real(fd)
    monkeypatch.setattr(op.os, "fsync", fsync)
    ledger.record(children().pid, owned=True)
    assert synced == [ledger.path().stat().st_size] and synced[0] > 0


def test_a_write_that_cannot_land_leaves_the_ledger_and_no_scraps(ledger, children, monkeypatch, caplog) -> None:
    import logging
    first = children()
    ledger.record(first.pid, owned=True)
    before = ledger.path().read_text()

    def refused(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(op.os, "replace", refused)
    with caplog.at_level(logging.WARNING, logger="JARVIS.OwnedProcess"):
        assert ledger.record(children().pid, owned=True) is None
    assert ledger.path().read_text() == before
    assert [f.name for f in ledger.path().parent.iterdir() if f.name.endswith(".tmp")] == []
    assert any("not recorded" in r.getMessage() and "disk full" in r.getMessage() for r in caplog.records)


def test_a_child_whose_group_cannot_be_read_is_not_written_and_not_warned(ledger, children, monkeypatch,
                                                                         caplog) -> None:
    import logging
    p = children()

    def gone(pid):
        raise ProcessLookupError(pid)
    monkeypatch.setattr(op.os, "getpgid", gone)
    with caplog.at_level(logging.WARNING, logger="JARVIS.OwnedProcess"):
        assert ledger.record(p.pid, owned=True) is None
    assert caplog.records == []


def test_at_exit_mine_are_forgotten_and_others_kept(ledger, children) -> None:
    mine, theirs, theirs_gone = children(), children(), children()
    ledger.record(mine.pid, owned=True)
    ledger.record(theirs.pid, owned=True)
    ledger.record(theirs_gone.pid, owned=True)
    raw = json.loads(ledger.path().read_text())
    for c in raw["children"]:
        if c["pid"] != mine.pid:
            c["supervisor_pid"] = 1                                  # some other supervisor's
    ledger.path().write_text(json.dumps(raw))
    theirs_gone.kill()
    theirs_gone.wait()
    ledger.reap_mine()
    assert wait_gone(mine.pid) and alive(theirs.pid)
    assert [r.pid for r in ledger._load()] == [theirs.pid]           # mine forgotten; theirs that is gone too


def test_at_exit_another_supervisors_group_is_kept_while_a_member_lives(ledger, children) -> None:
    leader, member = group_with_member(children)
    ledger.record(leader.pid, owned=True)
    edit(ledger, supervisor_pid=1)
    let_go(leader)
    try:
        ledger.reap_mine()
        assert [r.pid for r in ledger._load()] == [leader.pid] and alive(member)
    finally:
        os.kill(member, 9)


def test_at_exit_what_was_done_is_said(ledger, children, caplog) -> None:
    import logging
    p = children()
    ledger.record(p.pid, owned=True, purpose="say")
    with caplog.at_level(logging.INFO, logger="JARVIS.OwnedProcess"):
        ledger.reap_mine()
    assert any(r.getMessage() == f"[ChildLedger] at exit: ended 1: sleep[{p.pid}] (say)" for r in caplog.records)


def test_an_exit_reap_that_fails_says_so_and_never_raises(ledger, monkeypatch, caplog) -> None:
    import logging

    def broken():
        raise OSError("lock refused")
    monkeypatch.setattr(ledger, "_held", broken)
    with caplog.at_level(logging.WARNING, logger="JARVIS.OwnedProcess"):
        report = ledger.reap_mine()
    assert report.reaped == [] and any("not reaped at exit" in r.getMessage() for r in caplog.records)


def test_at_boot_a_gone_child_that_was_not_owned_is_forgotten(ledger, children) -> None:
    p = children()
    ledger.record(p.pid, owned=False)
    p.kill()
    p.wait()
    dead_owner(ledger)
    report = ledger.sweep()
    assert report.reported == [] and report.dropped == 1 and ledger._load() == []


def test_a_group_is_never_signalled_when_this_process_group_is_unknown(monkeypatch) -> None:
    def unknown():
        raise OSError("no group")
    with monkeypatch.context() as m:                               # os.getpgrp is process-wide
        m.setattr(op.os, "getpgrp", unknown)
        answer = op.ChildLedger._signallable_group(424242)
    assert answer is False


def _fake_group(monkeypatch, members, *, pgid=424242):
    """A group of fake processes (nothing here can be signalled): *members*
    is ``[(pid, create_time)]``, all in *pgid*."""
    class Proc:
        def __init__(self, pid, created):
            self.info = {"pid": pid, "create_time": created}

    class FakePsutil:
        @staticmethod
        def process_iter(attrs):
            return [Proc(pid, created) for pid, created in members]
    monkeypatch.setattr(op, "_psutil", FakePsutil)
    monkeypatch.setattr(op.os, "getpgid", lambda pid: pgid)
    monkeypatch.setattr(op, "start_resolution_s", lambda: 0.5)
    return op.ChildRecord(pid=pgid, pgid=pgid, started=1000.0, exe="", boot=1.0, supervisor_pid=3,
                          supervisor_started=1.0, owned=True)


def test_a_member_started_one_resolution_before_the_record_is_its(monkeypatch) -> None:
    rec = _fake_group(monkeypatch, [(5001, 999.5), (5002, 999.25), (5003, 1000.0), (5004, None)])
    assert op.ChildLedger(Path("/nonexistent"))._members(rec) == [5001, 5003]


def test_a_group_that_cannot_be_listed_is_said_and_empty(monkeypatch, caplog) -> None:
    import logging
    rec = _fake_group(monkeypatch, [])

    class Broken:
        @staticmethod
        def process_iter(attrs):
            raise RuntimeError("listing refused")
    monkeypatch.setattr(op, "_psutil", Broken)
    with caplog.at_level(logging.DEBUG, logger="JARVIS.OwnedProcess"):
        assert op.ChildLedger(Path("/nonexistent"))._members(rec) == []
    [said] = [r for r in caplog.records if "group members not listed" in r.getMessage()]
    assert said.exc_info and said.exc_info[0] is RuntimeError


def test_a_child_that_ends_on_term_is_never_sent_kill(children, monkeypatch) -> None:
    # Once it is gone its pid may be someone else's: no second signal.
    p = children()
    sent: List[int] = []
    real = os.kill

    def kill(pid, sig):
        sent.append(sig)
        real(pid, sig)
    with monkeypatch.context() as m:
        m.setattr(op.os, "kill", kill)
        ended = op._terminate([p.pid], group=None)                  # a zombie is gone: it is no one
    assert ended is True
    import signal
    assert sent == [signal.SIGTERM]


def test_a_child_that_will_not_end_is_said_as_such(children, monkeypatch) -> None:
    p = children()
    monkeypatch.setenv("JARVIS_SUBPROC_REAP_GRACE_S", "0.05")
    monkeypatch.setenv("JARVIS_SUBPROC_REAP_BUDGET_S", "0.1")
    with monkeypatch.context() as m:                               # os.kill is process-wide
        m.setattr(op.os, "kill", lambda pid, sig: None)              # signals that never land
        ended = op._terminate([p.pid], group=None)
    assert ended is False and alive(p.pid)


def test_the_process_has_one_ledger_from_its_first_use() -> None:
    root = Path(__file__).resolve().parents[2]
    code = "from backend.core import owned_process as o; assert o.child_ledger() is o.child_ledger()"
    done = subprocess.run([sys.executable, "-c", code], cwd=str(root), capture_output=True, text=True,
                          timeout=120)
    assert done.returncode == 0, done.stderr


def test_the_testing_seam_sets_the_ledger(ledger) -> None:
    assert op.child_ledger() is ledger
    other = op.ChildLedger(ledger.path())
    op.reset_child_ledger(other)
    assert op.child_ledger() is other


def test_a_boot_sweep_that_did_something_says_so(ledger, children, caplog) -> None:
    import logging
    p = children()
    ledger.record(p.pid, owned=True, purpose="say")
    dead_owner(ledger)
    with caplog.at_level(logging.WARNING, logger="JARVIS.OwnedProcess"):
        ledger.sweep()
    assert any(r.getMessage() == f"[ChildLedger] boot sweep: ended 1: sleep[{p.pid}] (say)" for r in caplog.records)
