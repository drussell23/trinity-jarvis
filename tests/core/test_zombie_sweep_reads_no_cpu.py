"""The kernel's zombie sweep reads no process's CPU (unified_supervisor.ComprehensiveZombieCleanup).

It slept 50 ms per process for a figure nothing read: what the sweep stops is decided by ownership
(``process_identity.may_signal``), never by how busy a process looks. The figure, its field and the
rule's CPU clause are gone. The stand-in processes here have no CPU reading at all, so a sweep that
asks for one fails.
"""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Dict, List

import psutil
import pytest

from backend.core import process_identity

ME, PARENT = 10, 9
MB = 1 << 20


class Proc:
    """One row of a process table. It has no ``cpu_percent``."""

    def __init__(self, pid: int, ppid: int = 500, status: str = "running", stale: int = 0, ours: bool = True,
                 cmdline: str = "python unified_supervisor.py", rss: int = 4 * MB) -> None:
        self.pid, self.info, self.ours = pid, {"pid": pid, "cmdline": cmdline.split()}, ours
        self._ppid, self._status, self._rss = ppid, status, rss
        self._links = [SimpleNamespace(status="CLOSE_WAIT")] * stale + [SimpleNamespace(status="ESTABLISHED")]

    def ppid(self) -> int:
        return self._ppid

    def status(self) -> str:
        return self._status

    def create_time(self) -> float:
        return 0.0

    def cmdline(self) -> List[str]:
        return self.info["cmdline"]

    def connections(self, kind: str) -> List[Any]:
        assert kind == "inet"
        return self._links

    def memory_info(self) -> SimpleNamespace:
        return SimpleNamespace(rss=self._rss)


@pytest.fixture(scope="module")
def us():
    import unified_supervisor
    return unified_supervisor


@pytest.fixture
def sweep(monkeypatch, us):
    """A sweep over a table the test fills: ``sweep.table[pid] = Proc(...)``."""
    one = object.__new__(us.ComprehensiveZombieCleanup)
    one._my_pid, one._my_parent, one._service_ports, one.table = ME, PARENT, {"jarvis": [8010], "prime": [8000]}, {}
    one.listening: Dict[int, int] = {}
    monkeypatch.setattr(psutil, "process_iter", lambda attrs=None: list(one.table.values()))
    monkeypatch.setattr(psutil, "Process", lambda pid: one.table[pid])
    monkeypatch.setattr(psutil, "net_connections", lambda kind: [
        SimpleNamespace(laddr=SimpleNamespace(port=port), pid=pid) for port, pid in one.listening.items()])
    monkeypatch.setattr(process_identity, "trinity_roots", lambda: [])
    monkeypatch.setattr(process_identity, "is_trinity_process", lambda proc, roots=None: proc.ours)
    return one


def _fill(sweep, *procs: Proc) -> None:
    sweep.table.update({proc.pid: proc for proc in procs})


def test_a_dead_process_or_an_orphan_asleep_on_stale_connections_is_zombie_like(sweep):
    _fill(sweep,
          Proc(1, status="zombie"), Proc(2, status="dead"),
          Proc(3, ppid=1, status="sleeping", stale=1), Proc(4, ppid=1, status="idle", stale=2),
          Proc(5, ppid=1, status="sleeping", stale=0),              # no stale connection
          Proc(6, ppid=1, status="running", stale=3),               # not asleep
          Proc(7, ppid=500, status="sleeping", stale=3),            # not orphaned
          Proc(8, ppid=1, status="sleeping", stale=1, ours=False),  # not Trinity's
          Proc(ME, status="zombie"), Proc(PARENT, status="zombie"))
    assert sorted(sweep._discover_zombies_by_heuristics()) == [1, 2, 3, 4]


def test_many_stale_connections_alone_do_not_make_a_zombie_whatever_the_cpu(sweep):
    """The clause that went: more than five stale connections and under 0.1 % CPU."""
    _fill(sweep, Proc(7, ppid=500, status="sleeping", stale=9), Proc(6, ppid=1, status="running", stale=9))
    assert sweep._discover_zombies_by_heuristics() == {}


def test_the_heuristic_record_says_what_was_seen(sweep, us):
    _fill(sweep, Proc(3, ppid=1, status="sleeping", stale=2, rss=6 * MB, cmdline="python -m jarvis"))
    found = sweep._discover_zombies_by_heuristics()[3]
    assert (found.pid, found.cmdline, found.memory_mb, found.status) == (3, "python -m jarvis", 6.0, "sleeping")
    assert (found.is_orphaned, found.is_zombie_like, found.stale_connection_count) == (True, True, 2)
    assert found.detection_source == "zombie_heuristic"


def test_the_holder_of_a_service_port_is_found_without_a_cpu_reading(sweep):
    _fill(sweep, Proc(21, rss=2 * MB, cmdline="python server.py"), Proc(22), Proc(ME))
    sweep.listening = {8000: 21, 9999: 22, 8010: ME}
    found = sweep._discover_from_ports()
    assert list(found) == [21]
    assert (found[21].repo_origin, found[21].detection_source, found[21].memory_mb) == ("prime", "port_8000", 2.0)
    assert (found[21].cmdline, found[21].status) == ("python server.py", "running")
