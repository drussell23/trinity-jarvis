"""What holds JARVIS's ports, and what of it may be ended (S2, 2026-11-27).

``process_cleanup_manager._cleanup_orphaned_ports`` returned at once on macOS
("net_connections hangs": a machine-wide connection list needs root there), so
three test servers -- one 31 h old -- held :8000 through a live boot and
nothing said so. Now each of this user's processes is asked for its own
sockets (``owned_process.listeners``); a holder the children's ledger proves a
dead supervisor OWNED is ended, and every other holder is named, never
signalled (``ChildLedger.free_ports``). Every subject here is a Python
listener on a port the OS picked, started by this test (harmless if signalled).
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
from typing import List, Tuple

import pytest

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")

from backend.core import owned_process as op  # noqa: E402

LISTEN = ("import socket, sys\n"
          "s = socket.socket(); s.bind(('127.0.0.1', 0)); s.listen()\n"
          "print(s.getsockname()[1], flush=True)\n"
          "sys.stdin.read()\n")
#: The same, for a background member of a shell's group: sh gives a background
#: job /dev/null for stdin, so it holds by sleeping (it is ended by the test).
LISTEN_HELD = LISTEN.replace("sys.stdin.read()", "__import__('time').sleep(600)")


@pytest.fixture
def ledger(tmp_path):
    (tmp_path / "children").mkdir()
    led = op.ChildLedger(tmp_path / "children" / "ledger.json")
    op.reset_child_ledger(led)
    yield led
    op.reset_child_ledger(None)


@pytest.fixture
def listener():
    made: List[subprocess.Popen] = []

    def make(*, session: bool = True) -> Tuple[subprocess.Popen, int]:
        p = subprocess.Popen([sys.executable, "-c", LISTEN], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             start_new_session=session)
        made.append(p)
        return p, int(p.stdout.readline())
    yield make
    for p in made:
        if p.poll() is None:
            p.kill()
        p.wait()
        p.stdin.close()
        p.stdout.close()


def dead_owner(led: op.ChildLedger) -> None:
    """Every record belongs to a supervisor that died (this pid, another start time)."""
    raw = json.loads(led.path().read_text())
    for child in raw["children"]:
        child["supervisor_started"] -= 1000.0
    led.path().write_text(json.dumps(raw))


def gone(proc: subprocess.Popen) -> bool:
    try:
        proc.wait(timeout=30)
        return True
    except subprocess.TimeoutExpired:
        return False


def test_a_listener_is_found_by_its_port_and_no_other(listener) -> None:
    proc, port = listener()
    (holder,) = op.listeners([port])
    assert (holder.port, holder.pid) == (port, proc.pid)
    assert holder.pgid == proc.pid and "python" in holder.name.lower() and "-c" in holder.cmdline
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        unused = free.getsockname()[1]
    assert op.listeners([unused]) == []
    assert op.listeners([]) == []


def test_a_holder_that_cannot_be_read_is_not_named(monkeypatch) -> None:
    from backend.core import process_identity as pi
    monkeypatch.setattr(pi, "listener_pids", lambda ports: {4242})

    def unreadable(pid):
        raise op._psutil.AccessDenied(pid)
    monkeypatch.setattr(op._psutil, "Process", unreadable)
    assert op.listeners([8000]) == []


def test_listing_that_fails_finds_nothing_and_never_raises(monkeypatch) -> None:
    from backend.core import process_identity as pi

    def broken(attrs=None):
        raise RuntimeError("no process table")
    monkeypatch.setattr(pi, "_SYSTEM_TABLE_REFUSED", True)
    monkeypatch.setattr(op._psutil, "process_iter", broken)
    assert op.listeners([8000]) == []


def test_a_holder_of_two_asked_ports_is_named_once_for_each(listener) -> None:
    import socket as _socket
    proc, port = listener()
    with _socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        other = free.getsockname()[1]
    assert [(h.port, h.pid) for h in op.listeners([other, port])] == [(port, proc.pid)]


def test_a_holder_the_ledger_does_not_know_is_named_never_signalled(ledger, listener) -> None:
    proc, port = listener()
    report = ledger.free_ports([port])
    assert report.reaped == [] and len(report.reported) == 1
    assert f":{port}" in report.reported[0] and str(proc.pid) in report.reported[0]
    assert "not a child JARVIS recorded" in report.reported[0]
    assert proc.poll() is None


def test_a_dead_supervisors_owned_child_holding_a_port_is_ended(ledger, listener) -> None:
    proc, port = listener()
    ledger.record(proc.pid, owned=True, purpose="a server")
    dead_owner(ledger)
    report = ledger.free_ports([port])
    assert len(report.reaped) == 1 and "a server" in report.reaped[0] and report.reported == []
    assert gone(proc) and op.listeners([port]) == []
    assert json.loads(ledger.path().read_text())["children"] == []


def test_a_child_of_a_supervisor_still_running_is_left_to_it(ledger, listener) -> None:
    proc, port = listener()
    ledger.record(proc.pid, owned=True)
    report = ledger.free_ports([port])
    assert report.reaped == [] and "still runs" in report.skipped[0]
    assert proc.poll() is None


def test_a_recorded_child_not_owned_is_named_never_signalled(ledger, listener) -> None:
    proc, port = listener()
    ledger.record(proc.pid, owned=False)
    dead_owner(ledger)
    report = ledger.free_ports([port])
    assert report.reaped == [] and "recorded, not owned" in report.reported[0]
    assert proc.poll() is None


def test_a_listener_left_in_a_dead_owned_leaders_group_is_ended(ledger, listener) -> None:
    leader = subprocess.Popen(["/bin/sh", "-c", f"{sys.executable} -c \"{LISTEN_HELD}\" & read x"],
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
    try:
        port = int(leader.stdout.readline())
        ledger.record(leader.pid, owned=True)
        dead_owner(ledger)
        (member,) = op.listeners([port])
        assert member.pid != leader.pid and member.pgid == leader.pid
        leader.stdin.close()
        leader.wait(timeout=30)                     # the leader is gone; its listener stays in the group
        report = ledger.free_ports([port])
        assert len(report.reaped) == 1 and "its group, after it" in report.reaped[0]
        deadline = time.monotonic() + 30
        while op.listeners([port]) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert op.listeners([port]) == []
    finally:
        if leader.poll() is None:
            leader.kill()
            leader.wait()
        leader.stdout.close()
        for holder in op.listeners([port]) if "port" in locals() else []:
            os.kill(holder.pid, 9)


def test_a_record_from_before_a_reboot_is_never_signalled(ledger, listener, monkeypatch) -> None:
    proc, port = listener()
    ledger.record(proc.pid, owned=True)
    dead_owner(ledger)
    real = op._boot_time()
    monkeypatch.setattr(op, "_boot_time", lambda: real + 60.0)
    report = ledger.free_ports([port])
    assert report.reaped == [] and "not a child JARVIS recorded" in report.reported[0]
    assert proc.poll() is None


def test_a_reused_pid_is_never_signalled(ledger, listener) -> None:
    proc, port = listener()
    ledger.record(proc.pid, owned=True)
    dead_owner(ledger)
    raw = json.loads(ledger.path().read_text())
    raw["children"][0]["started"] -= 10.0           # the recorded process started earlier: this is another one
    ledger.path().write_text(json.dumps(raw))
    report = ledger.free_ports([port])
    assert report.reaped == [] and len(report.reported) == 1
    assert proc.poll() is None


def test_this_processs_own_listener_is_never_signalled(ledger) -> None:
    with socket.socket() as mine:
        mine.bind(("127.0.0.1", 0))
        mine.listen()
        port = mine.getsockname()[1]
        report = ledger.free_ports([port])
    assert report.reaped == report.reported == [] and "this process's own" in report.skipped[0]


def test_a_failure_says_so_and_never_raises(ledger, monkeypatch, caplog) -> None:
    def broken(ports):
        raise RuntimeError("boom")
    monkeypatch.setattr(op, "listeners", broken)
    report = ledger.free_ports([8000])
    assert report.reaped == report.reported == [] and "ports not freed: boom" in caplog.text


@pytest.mark.parametrize("ppid, age, expected", [(1, 31 * 3600.0, "31.0 h old, orphaned (its parent is gone)"),
                                                 (77, 300.0, "5 min old, parent 77"),
                                                 (77, 9.0, "9 s old, parent 77")])
def test_a_holder_is_named_with_its_age_and_parent(ppid, age, expected) -> None:
    holder = op.PortHolder(port=8000, pid=12, pgid=12, name="python3.11", started=time.time() - age,
                           ppid=ppid, cmdline="python -m uvicorn backend.main:app --port 8000")
    said = holder.said()
    assert said.startswith(":8000 python3.11[12], ") and expected in said and "backend.main:app" in said


def test_the_ports_are_the_declared_ones(monkeypatch) -> None:
    from backend.core import trinity_port_manager as tpm
    monkeypatch.setenv("JARVIS_PORT", "9010")
    monkeypatch.setenv("JARVIS_PORT_FALLBACK", "9011,9000")
    monkeypatch.setenv("JARVIS_PRIME_PORT", "9000")
    monkeypatch.setenv("JARVIS_PRIME_PORT_FALLBACK", "9004")
    monkeypatch.setenv("REACTOR_CORE_PORT", "9090")
    monkeypatch.setenv("REACTOR_CORE_PORT_FALLBACK", "9091")
    assert tpm.declared_ports() == [9010, 9011, 9000, 9004, 9090, 9091]


def test_the_boot_cleanup_frees_the_declared_ports_through_the_ledger(monkeypatch) -> None:
    from backend import process_cleanup_manager as pcm
    from backend.core import trinity_port_manager as tpm
    asked = []

    class Ledger:
        def free_ports(self, ports):
            asked.append(list(ports))
            return op.SweepReport(reported=[":9 x[1]"])
    monkeypatch.setattr(tpm, "declared_ports", lambda: [9, 10])
    monkeypatch.setattr(op, "child_ledger", lambda: Ledger())
    manager = pcm.ProcessCleanupManager.__new__(pcm.ProcessCleanupManager)
    report = manager._cleanup_orphaned_ports()
    assert asked == [[9, 10]] and report.reported == [":9 x[1]"]


def test_the_boot_cleanup_never_raises(monkeypatch) -> None:
    from backend import process_cleanup_manager as pcm
    from backend.core import trinity_port_manager as tpm

    def broken():
        raise RuntimeError("no config")
    monkeypatch.setattr(tpm, "declared_ports", broken)
    manager = pcm.ProcessCleanupManager.__new__(pcm.ProcessCleanupManager)
    assert manager._cleanup_orphaned_ports() is None


# ------------------------------------------------------------- the edges
def test_no_holder_leaves_the_ledger_untouched(ledger, listener) -> None:
    _, port = listener()
    report = ledger.free_ports([port + 1 if port < 65535 else port - 1])
    assert report.reaped == report.reported == report.skipped == []
    assert not ledger.path().exists()


def test_a_listener_in_this_process_group_is_this_processs_own(ledger, listener) -> None:
    proc, port = listener(session=False)
    report = ledger.free_ports([port])
    assert report.reaped == report.reported == [] and "this process's own" in report.skipped[0]
    assert proc.poll() is None


def test_without_a_process_group_a_holder_is_still_named(ledger, listener, monkeypatch) -> None:
    proc, port = listener()

    def no_group():
        raise OSError("no group")
    with monkeypatch.context() as m:              # os is shared: patched only while it is asked
        m.setattr(op.os, "getpgrp", no_group)
        report = ledger.free_ports([port])
    assert len(report.reported) == 1 and str(proc.pid) in report.reported[0]


def test_a_recorded_child_outside_any_group_holding_a_port_is_ended(ledger, listener, monkeypatch) -> None:
    proc, port = listener(session=False)          # in this test's group: not a group leader
    ledger.record(proc.pid, owned=True)
    dead_owner(ledger)
    with monkeypatch.context() as m:              # so it is not taken for this process's own
        m.setattr(op.os, "getpgrp", lambda: -2)
        report = ledger.free_ports([port])
    assert len(report.reaped) == 1 and gone(proc)


def test_other_live_children_stay_in_the_ledger(ledger, listener) -> None:
    other, _ = listener(session=False)            # recorded, alive, holding no port asked about
    ledger.record(other.pid, owned=True)
    proc, port = listener()
    ledger.free_ports([port])
    kept = [c["pid"] for c in json.loads(ledger.path().read_text())["children"]]
    assert kept == [other.pid]


def test_what_was_found_is_logged_and_nothing_found_is_quiet(ledger, listener, caplog) -> None:
    import logging
    caplog.set_level(logging.INFO)
    proc, port = listener()
    ledger.free_ports([port])
    assert f"[ChildLedger] ports {port}:" in caplog.text
    caplog.clear()
    proc.kill()
    proc.wait()
    ledger.free_ports([port])
    assert "[ChildLedger] ports" not in caplog.text


def test_a_group_member_started_at_the_leaders_own_time_is_in_its_group(ledger, monkeypatch) -> None:
    monkeypatch.setattr(op, "start_resolution_s", lambda: 0.5)
    monkeypatch.setattr(ledger, "_signallable_group", lambda pgid: True)
    rec = op.ChildRecord(pid=50, pgid=50, started=1000.0, exe="", boot=0.0, supervisor_pid=1,
                         supervisor_started=1.0, owned=True)
    at_edge = op.PortHolder(port=1, pid=51, pgid=50, name="x", started=999.5, ppid=50, cmdline="")
    older = op.PortHolder(port=1, pid=52, pgid=50, name="x", started=999.4, ppid=50, cmdline="")
    assert ledger._record_for(at_edge, [rec]) is rec
    assert ledger._record_for(older, [rec]) is None


def test_a_holder_cannot_be_changed_once_named() -> None:
    import dataclasses
    holder = op.PortHolder(port=1, pid=2, pgid=2, name="x", started=0.0, ppid=1, cmdline="")
    with pytest.raises(dataclasses.FrozenInstanceError):
        holder.port = 3  # type: ignore[misc]


@pytest.mark.parametrize("age, expected", [(3600.0, "1.0 h old"), (60.0, "1 min old"), (59.0, "59 s old")])
def test_ages_turn_over_at_the_hour_and_the_minute(monkeypatch, age, expected) -> None:
    monkeypatch.setattr(op.time, "time", lambda: 100000.0)
    holder = op.PortHolder(port=1, pid=2, pgid=2, name="x", started=100000.0 - age, ppid=7, cmdline="c")
    assert expected in holder.said()


def test_a_process_that_reports_no_start_time_or_parent_is_still_named(monkeypatch) -> None:
    from backend.core import process_identity as pi
    import contextlib as _cl
    monkeypatch.setattr(pi, "listener_pids", lambda ports: {4242})
    monkeypatch.setattr(pi, "listens_on", lambda pid, ports: True)

    class Bare:
        def oneshot(self):
            return _cl.nullcontext()

        def name(self):
            return None

        def create_time(self):
            return None

        def ppid(self):
            return None

        def cmdline(self):
            return []
    monkeypatch.setattr(op._psutil, "Process", lambda pid: Bare())
    with monkeypatch.context() as m:
        m.setattr(op.os, "getpgid", lambda pid: 4242)
        (holder,) = op.listeners([8000])
    assert (holder.name, holder.started, holder.ppid) == ("?", 0.0, 0)


def test_the_boot_cleanup_says_what_it_found_and_what_it_did_not(monkeypatch, caplog) -> None:
    import logging
    from backend import process_cleanup_manager as pcm
    from backend.core import trinity_port_manager as tpm
    caplog.set_level(logging.INFO)
    reports = [op.SweepReport(reported=[":9 x[1]"]), op.SweepReport()]

    class Ledger:
        def free_ports(self, ports):
            return reports.pop(0)
    monkeypatch.setattr(tpm, "declared_ports", lambda: [9])
    monkeypatch.setattr(op, "child_ledger", lambda: Ledger())
    manager = pcm.ProcessCleanupManager.__new__(pcm.ProcessCleanupManager)
    manager._cleanup_orphaned_ports()
    assert "Ports [9]: left running" in caplog.text
    caplog.clear()
    manager._cleanup_orphaned_ports()
    assert "Ports [9]: no orphaned holder" in caplog.text


def test_the_boot_cleanup_that_cannot_run_says_so(monkeypatch, caplog) -> None:
    from backend import process_cleanup_manager as pcm
    from backend.core import trinity_port_manager as tpm

    def broken():
        raise RuntimeError("no config")
    monkeypatch.setattr(tpm, "declared_ports", broken)
    pcm.ProcessCleanupManager.__new__(pcm.ProcessCleanupManager)._cleanup_orphaned_ports()
    assert "Orphaned-port check could not run: no config" in caplog.text


def test_an_unreadable_process_table_is_said(monkeypatch, caplog) -> None:
    import logging
    from backend.core import process_identity as pi
    caplog.set_level(logging.DEBUG, logger=pi.logger.name)

    def broken(attrs=None):
        raise RuntimeError("no process table")
    monkeypatch.setattr(pi, "_SYSTEM_TABLE_REFUSED", True)
    monkeypatch.setattr(op._psutil, "process_iter", broken)
    assert pi.listener_pids([8000]) == set()
    assert "process table unreadable: no process table" in caplog.text
