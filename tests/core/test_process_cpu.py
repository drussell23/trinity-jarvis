"""What a process spent on the CPU between two looks (backend/core/process_cpu.py), and the kernel
health check that reads it.

* nothing sleeps for a figure: the time the health request took IS the window, and only what is
  left of the shortest window is waited out -- on the loop, never in a thread;
* a figure is given only for one process (pid + start time, read anew each look) over a window the
  policy accepts; anything else is UNKNOWN;
* a kernel that does not answer is "unresponsive" only on a measured idle clock. Unknown is
  "degraded".

No test here reads a real process, sleeps, or waits: the process table, the clock and the loop's
sleep are stand-ins.
"""
from __future__ import annotations

import dataclasses
import logging
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional

import psutil
import pytest

from backend.core import policy_file, process_cpu
from backend.core.process_cpu import Look, Rule, Seen

PID = 4242
RULE = Rule(shortest_s=0.5, longest_s=8.0, active_percent=25.0)
START = 100.0


class Table:
    """A process table, a clock and a loop that only says how long it was asked to sleep."""

    def __init__(self) -> None:
        self.now = START
        self.rows: Dict[int, Dict[str, Any]] = {}
        self.slept: List[float] = []
        self.built: List[int] = []
        self.while_asleep: Optional[Callable[[], None]] = None

    def put(self, pid: int = PID, born: float = 7.0, user: float = 1.0, system: float = 1.0, **more: Any) -> None:
        self.rows[pid] = {"born": born, "user": user, "system": system, "status": psutil.STATUS_RUNNING, **more}

    def spend(self, seconds: float, pid: int = PID) -> None:
        self.rows[pid]["user"] += seconds

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds
        if self.while_asleep:
            self.while_asleep()

    def process(self, pid: int) -> "Proc":
        self.built.append(pid)
        if pid not in self.rows:
            raise psutil.NoSuchProcess(pid)
        return Proc(self, pid)


class Proc:
    """As psutil's: it remembers the start time it was built with."""

    def __init__(self, table: Table, pid: int) -> None:
        self.pid, self._table, self._born = pid, table, table.rows[pid]["born"]

    def _row(self, asked: str) -> Dict[str, Any]:
        row = self._table.rows.get(self.pid)
        if row is None:
            raise psutil.NoSuchProcess(self.pid)
        if asked in row.get("refuses", {}):
            raise row["refuses"][asked](self.pid)
        return row

    def status(self) -> str:
        return self._row("status")["status"]

    def cpu_times(self) -> SimpleNamespace:
        row = self._row("cpu_times")
        return SimpleNamespace(user=row["user"], system=row["system"], children_user=99.0)

    def create_time(self) -> float:
        return self._born

    def cmdline(self) -> List[str]:
        return list(self._row("cmdline").get("cmdline", ["python", "unified_supervisor.py"]))

    def memory_info(self) -> SimpleNamespace:
        return SimpleNamespace(rss=self._row("memory_info").get("rss", 3 << 20))


@pytest.fixture
def table(monkeypatch) -> Table:
    held = Table()
    monkeypatch.setattr(process_cpu, "time", SimpleNamespace(monotonic=held.monotonic))
    monkeypatch.setattr(process_cpu, "asyncio", SimpleNamespace(sleep=held.sleep))
    monkeypatch.setattr(psutil, "Process", held.process)
    monkeypatch.setattr(psutil, "pid_exists", lambda pid: pid in held.rows)
    held.put()
    return held


# -- a look ---------------------------------------------------------------------------------------------

def test_a_look_is_which_process_what_it_spent_and_when(table):
    table.put(born=7.5, user=1.25, system=0.5)
    assert process_cpu.look(PID) == Look(pid=PID, born=7.5, spent=1.75, at=START)


@pytest.mark.parametrize("why", [psutil.AccessDenied, psutil.NoSuchProcess, psutil.ZombieProcess])
@pytest.mark.parametrize("asked", ["status", "cpu_times"])
def test_a_first_look_that_cannot_be_had_is_none(table, asked, why):
    table.put(refuses={asked: why})
    assert process_cpu.look(PID) is None


def test_a_first_look_at_a_zombie_or_at_nothing_is_none(table):
    table.put(status=psutil.STATUS_ZOMBIE)
    assert process_cpu.look(PID) is None
    assert process_cpu.look(PID + 1) is None


# -- the figure -----------------------------------------------------------------------------------------

def _looks(window: float, spent: float, born: float = 7.0, pid: int = PID):
    return Look(PID, 7.0, 2.0, START), Look(pid, born, 2.0 + spent, START + window)


@pytest.mark.parametrize("window, spent, percent", [
    (2.0, 0.5, 25.0), (4.0, 0.5, 12.5), (2.0, 3.0, 150.0),          # more than one core's worth is not capped
    (0.5, 0.25, 50.0), (8.0, 2.0, 25.0),                            # the shortest and the longest window count
    (2.0, 0.0, 0.0),                                                # nothing spent is a figure: idle
])
def test_the_figure_is_the_share_of_one_core_between_the_looks(window, spent, percent):
    assert process_cpu.percent(*_looks(window, spent), RULE) == percent


@pytest.mark.parametrize("window, spent, born, pid", [
    (0.4375, 0.25, 7.0, PID),          # closer than the clock's tick can show
    (8.0625, 2.0, 7.0, PID),           # further apart than the request can take
    (2.0, -0.125, 7.0, PID),           # the clock went backwards
    (2.0, 0.5, 7.5, PID),              # the pid went to another process
    (2.0, 0.5, 7.0, PID + 1),          # another pid altogether
    (-2.0, 0.5, 7.0, PID),
])
def test_no_figure_is_given_where_none_can_be_known(window, spent, born, pid):
    assert process_cpu.percent(*_looks(window, spent, born, pid), RULE) is None


def test_no_first_look_no_figure():
    assert process_cpu.percent(None, Look(PID, 7.0, 2.0, START), RULE) is None


# -- since: the request took long enough ------------------------------------------------------------------

async def _after(table: Table, took: float, spent: float = 0.0, held: Optional[Rule] = RULE) -> Seen:
    first = process_cpu.look(PID)
    table.now += took
    table.spend(spent)
    return await process_cpu.since(PID, first, held)


@pytest.mark.parametrize("took, spent, seen", [
    (2.0, 1.0, Seen.ACTIVE), (2.0, 0.5, Seen.ACTIVE),               # at the policy's share is working
    (2.0, 0.4375, Seen.IDLE), (2.0, 0.0, Seen.IDLE),
    (0.5, 0.125, Seen.ACTIVE), (8.0, 0.0, Seen.IDLE),               # the window's two ends are inside it
])
async def test_a_request_that_took_long_enough_is_the_window_and_nothing_waits(table, took, spent, seen):
    assert await _after(table, took, spent) is seen
    assert table.slept == []


async def test_a_window_longer_than_any_request_says_nothing(table):
    assert await _after(table, 8.0625, 0.0) is Seen.UNKNOWN
    assert table.slept == []


# -- since: the request failed at once --------------------------------------------------------------------

@pytest.mark.parametrize("spent_meanwhile, seen", [(0.25, Seen.ACTIVE), (0.0, Seen.IDLE)])
async def test_a_request_refused_at_once_waits_out_the_rest_of_the_window_on_the_loop(table, spent_meanwhile, seen):
    table.while_asleep = lambda: table.spend(spent_meanwhile)
    assert await _after(table, 0.125) is seen
    assert table.slept == [0.375]                                   # 0.5 less the 0.125 already gone


async def test_a_busy_process_is_not_called_idle_for_being_asked_too_soon(table):
    """The trap: two looks a millisecond apart show nothing spent, whatever the process is doing."""
    table.while_asleep = lambda: table.spend(0.5)
    assert await _after(table, 0.001, 0.0) is Seen.ACTIVE


# -- since: what cannot be measured is unknown, what is gone is gone --------------------------------------

async def test_a_pid_that_went_to_another_process_is_unknown(table):
    first = process_cpu.look(PID)
    table.now += 2.0
    table.put(born=9.0, user=50.0)                                  # the same pid, born later, busy
    assert await process_cpu.since(PID, first, RULE) is Seen.UNKNOWN


def test_every_look_builds_the_process_anew(table):
    process_cpu.look(PID)
    process_cpu.look(PID)
    assert table.built == [PID, PID]


async def test_a_clock_that_went_backwards_is_unknown(table):
    assert await _after(table, 2.0, -0.5) is Seen.UNKNOWN


@pytest.mark.parametrize("asked", ["status", "cpu_times"])
async def test_a_second_look_that_is_denied_is_unknown(table, asked):
    first = process_cpu.look(PID)
    table.now += 2.0
    table.put(refuses={asked: psutil.AccessDenied})
    assert await process_cpu.since(PID, first, RULE) is Seen.UNKNOWN


async def test_a_process_that_became_a_zombie_is_one_however_it_is_told(table):
    first = process_cpu.look(PID)
    table.now += 2.0
    table.put(status=psutil.STATUS_ZOMBIE)
    assert await process_cpu.since(PID, first, RULE) is Seen.ZOMBIE
    table.put(refuses={"cpu_times": psutil.ZombieProcess})
    assert await process_cpu.since(PID, first, RULE) is Seen.ZOMBIE


async def test_a_process_that_went_away_is_gone(table):
    first = process_cpu.look(PID)
    table.now += 2.0
    del table.rows[PID]
    assert await process_cpu.since(PID, first, RULE) is Seen.GONE


async def test_without_a_first_look_nothing_waits_and_nothing_is_measured(table):
    table.spend(5.0)
    assert await process_cpu.since(PID, None, RULE) is Seen.UNKNOWN
    table.put(status=psutil.STATUS_ZOMBIE)
    assert await process_cpu.since(PID, None, RULE) is Seen.ZOMBIE
    del table.rows[PID]
    assert await process_cpu.since(PID, None, RULE) is Seen.GONE
    assert table.slept == []


async def test_without_a_rule_nothing_waits_and_nothing_is_measured(table):
    assert await _after(table, 0.125, 5.0, held=None) is Seen.UNKNOWN
    assert await _after(table, 2.0, 5.0, held=None) is Seen.UNKNOWN
    del table.rows[PID]
    assert await process_cpu.since(PID, None, None) is Seen.GONE
    assert table.slept == []


# -- the rule ---------------------------------------------------------------------------------------------

def _policy(monkeypatch, found: Any) -> None:
    def section(name: str) -> Any:
        assert name == "kernel_health"
        if isinstance(found, Exception):
            raise found
        return found
    monkeypatch.setattr(policy_file, "section", section)


def _numbers(shortest: Any = 0.5, longest: Any = 8.0, active: Any = 25.0) -> Dict[str, Any]:
    return {"min_sample_window_s": shortest, "max_sample_window_s": longest, "min_active_cpu_percent": active}


def test_the_shipped_policy_holds_a_rule_whose_window_outlasts_a_request():
    held = process_cpu.rule()
    assert held is not None and 0 < held.shortest_s < held.longest_s and held.active_percent > 0
    import inspect
    import unified_supervisor as us
    patience = inspect.signature(us.IntelligentKernelTakeover.__init__).parameters["ipc_timeout"].default
    assert held.longest_s > 2 * patience                            # connect, then the answer: each may time out


@pytest.mark.parametrize("found, held", [
    (_numbers(), RULE),
    (_numbers("0.5", 8, 25), RULE),
    (_numbers(0.5, 0.5, 0.0625), Rule(0.5, 0.5, 0.0625)),           # one window exactly is a window
])
def test_the_rule_is_read_from_the_policy(monkeypatch, found, held):
    _policy(monkeypatch, found)
    assert process_cpu.rule() == held


@pytest.mark.parametrize("found", [
    {}, None, KeyError("kernel_health"), _numbers(shortest=0), _numbers(shortest=-0.5), _numbers(8.0, 0.5),
    _numbers(active=0), _numbers(active=-1), _numbers(longest="soon"), _numbers(active=None),
    {key: value for key, value in _numbers().items() if key != "max_sample_window_s"},
])
def test_a_rule_that_does_not_hold_is_no_rule_and_says_so(monkeypatch, caplog, found):
    _policy(monkeypatch, found)
    with caplog.at_level(logging.WARNING, logger=process_cpu.__name__):
        assert process_cpu.rule() is None
    assert "kernel_health" in caplog.text and "no process is measured" in caplog.text


# -- the kernel's health check ----------------------------------------------------------------------------

@pytest.fixture(scope="module")
def us():
    import unified_supervisor
    return unified_supervisor


class Lock:
    def get_current_holder(self) -> Dict[str, str]:
        return {"acquired_at": "then", "kernel_version": "9", "hostname": "here"}


def _takeover(us, table: Table, answers: bool, took: float = 0.0, meanwhile: Optional[Callable[[], None]] = None):
    """A takeover whose health request takes *took* seconds, then answers or does not."""
    one = object.__new__(us.IntelligentKernelTakeover)
    one.startup_lock, one.logger, one.asked = Lock(), logging.getLogger("test.takeover"), []

    async def request(pid: int) -> bool:
        one.asked.append((pid, table.now, list(table.built)))
        table.now += took
        if meanwhile:
            meanwhile()
        return answers
    one._check_ipc_health = request
    return one


@pytest.fixture
def ruled(monkeypatch, us, table) -> Table:
    monkeypatch.setattr(us._process_cpu, "rule", lambda: RULE)
    return table


async def _status(us, table: Table, **how: Any) -> str:
    info = await _takeover(us, table, False, **how)._verify_kernel_health(PID)
    return info.status.value


def test_unknown_is_degraded_and_only_a_measured_idle_clock_is_unresponsive(us):
    status = us.KernelHealthStatus
    assert us._WITHOUT_AN_ANSWER == {
        Seen.ACTIVE: status.DEGRADED, Seen.UNKNOWN: status.DEGRADED, Seen.IDLE: status.UNRESPONSIVE,
        Seen.ZOMBIE: status.ZOMBIE, Seen.GONE: status.DEAD,
    }
    assert set(us._WITHOUT_AN_ANSWER) == set(Seen)


async def test_a_kernel_that_answers_is_healthy_and_is_not_looked_at_again(us, ruled):
    one = _takeover(us, ruled, True, took=0.001)
    info = await one._verify_kernel_health(PID)
    assert info.status is us.KernelHealthStatus.HEALTHY
    assert ruled.slept == [] and ruled.built.count(PID) == 2        # the kernel's own, and the first look
    assert (info.lock_acquired_at, info.kernel_version, info.hostname) == ("then", "9", "here")
    assert (info.repo_origin, info.memory_mb, info.cmdline) == ("jarvis", 3.0, "python unified_supervisor.py")


async def test_the_first_look_is_taken_before_the_request_is_sent(us, ruled):
    one = _takeover(us, ruled, False, took=2.0, meanwhile=lambda: ruled.spend(1.0))
    assert (await one._verify_kernel_health(PID)).status is us.KernelHealthStatus.DEGRADED
    assert one.asked == [(PID, START, [PID, PID])]                  # asked once, after two builds


@pytest.mark.parametrize("took, spent, slept, status", [
    (2.0, 1.0, [], "degraded"),                  # slow, and working meanwhile
    (2.0, 0.0, [], "unresponsive"),              # slow, and its clock stood still
    (0.001, 0.0, [0.499], "unresponsive"),       # refused at once: the window is waited out, then it is idle
    (8.0625, 0.0, [], "degraded"),               # too long a window: not measured
])
async def test_a_kernel_that_does_not_answer_is_judged_by_its_clock(us, ruled, took, spent, slept, status):
    assert await _status(us, ruled, took=took, meanwhile=lambda: ruled.spend(spent)) == status
    assert ruled.slept == pytest.approx(slept)


async def test_a_busy_kernel_whose_request_was_refused_at_once_is_degraded(us, ruled):
    ruled.while_asleep = lambda: ruled.spend(0.25)
    assert await _status(us, ruled, took=0.001) == "degraded"
    assert ruled.slept == pytest.approx([0.499])


@pytest.mark.parametrize("meanwhile, status", [
    (lambda table: table.put(born=9.0), "degraded"),                               # the pid was reused
    (lambda table: table.put(refuses={"cpu_times": psutil.AccessDenied}), "degraded"),
    (lambda table: table.put(refuses={"status": psutil.AccessDenied}), "degraded"),
    (lambda table: table.spend(-0.5), "degraded"),                                 # the clock went backwards
    (lambda table: table.put(status=psutil.STATUS_ZOMBIE), "zombie"),
    (lambda table: table.rows.pop(PID), "dead"),
])
async def test_what_cannot_be_measured_is_never_unresponsive(us, ruled, meanwhile, status):
    assert await _status(us, ruled, took=2.0, meanwhile=lambda: meanwhile(ruled)) == status


async def test_a_kernel_whose_clock_may_not_be_read_at_all_is_degraded(us, ruled):
    ruled.put(refuses={"cpu_times": psutil.AccessDenied})
    assert await _status(us, ruled, took=2.0) == "degraded"
    assert ruled.slept == []


async def test_without_a_rule_in_the_policy_a_silent_kernel_is_degraded(monkeypatch, us, table):
    monkeypatch.setattr(us._process_cpu, "rule", lambda: None)
    assert await _status(us, table, took=2.0) == "degraded"


async def test_the_kernel_reads_the_rule_the_policy_holds(monkeypatch, us, table):
    _policy(monkeypatch, _numbers(0.5, 8.0, 25.0))
    assert await _status(us, table, took=2.0, meanwhile=lambda: table.spend(0.4375)) == "unresponsive"
    _policy(monkeypatch, _numbers(0.5, 8.0, 12.5))
    assert await _status(us, table, took=2.0, meanwhile=lambda: table.spend(0.4375)) == "degraded"


async def test_a_pid_that_is_not_there_or_is_a_zombie_is_never_asked(us, ruled):
    one = _takeover(us, ruled, True)
    assert (await one._verify_kernel_health(PID + 1)).status is us.KernelHealthStatus.DEAD
    ruled.put(status=psutil.STATUS_ZOMBIE)
    assert (await one._verify_kernel_health(PID)).status is us.KernelHealthStatus.ZOMBIE
    assert one.asked == []


@pytest.mark.parametrize("cmdline, origin", [
    (["python", "-m", "jarvis_prime.server"], "prime"), (["python", "Reactor/run.py"], "reactor"),
    (["python", "unified_supervisor.py"], "jarvis"), ([], "unknown"),
])
async def test_the_repo_a_kernel_runs_is_read_from_its_command_line(us, ruled, cmdline, origin):
    ruled.put(cmdline=cmdline, rss=5 << 20)
    info = await _takeover(us, ruled, True)._verify_kernel_health(PID)
    assert (info.repo_origin, info.memory_mb) == (origin, 5.0)


async def test_a_kernel_that_will_not_describe_itself_is_still_asked(us, ruled):
    ruled.put(refuses={"cmdline": psutil.AccessDenied})
    info = await _takeover(us, ruled, True)._verify_kernel_health(PID)
    assert (info.status, info.cmdline, info.memory_mb) == (us.KernelHealthStatus.HEALTHY, None, None)


async def test_a_lock_file_without_a_holder_leaves_the_record_as_it_was(us, ruled):
    one = _takeover(us, ruled, True)
    one.startup_lock = SimpleNamespace(get_current_holder=lambda: None)
    assert (await one._verify_kernel_health(PID)).kernel_version is None


async def test_a_check_that_fails_is_unknown(us, ruled):
    one = _takeover(us, ruled, True)
    one.startup_lock = SimpleNamespace(get_current_holder=lambda: 1 / 0)
    assert (await one._verify_kernel_health(PID)).status is us.KernelHealthStatus.UNKNOWN


@pytest.mark.parametrize("alive, status", [(True, "unknown"), (False, "dead")])
async def test_without_psutil_a_pid_is_only_alive_or_not(monkeypatch, us, ruled, alive, status):
    def missing(pid: int) -> bool:
        raise ImportError("psutil")
    monkeypatch.setattr(psutil, "pid_exists", missing)
    one = _takeover(us, ruled, True)
    one._is_process_alive_basic = lambda pid: alive and pid == PID
    assert (await one._verify_kernel_health(PID)).status.value == status
    assert one.asked == []


# -- the figures nothing read are gone ----------------------------------------------------------------------

@pytest.mark.parametrize("record", ["KernelProcessInfo", "ZombieProcessInfo"])
def test_no_record_carries_a_cpu_figure_nothing_reads(us, record):
    assert "cpu_percent" not in {field.name for field in dataclasses.fields(getattr(us, record))}
