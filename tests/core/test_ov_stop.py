"""backend.core.ov_stop -- O+V is asked alone, waited for as long as it needs, and proven gone (F1, F3).

Every process here is a harmless stand-in started by the test itself.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from backend.core import memory_budget_broker as mbb
from backend.core import ov_sibling as ovs
from backend.core import ov_stop, ov_work_state, tethered_run
from backend.core import process_identity as pi
from backend.core.memory_types import PressureTier
from tests.core.test_ov_sibling import Broker, started, world  # noqa: F401 -- fixtures

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX signals and groups")
FOUND = {"teardown_fallback_s": 20.0, "ipc_slack_s": 3.0}

#: A stand-in O+V: starts one helper, says both pids, and on SIGTERM takes SAVE_S to save its place,
#: then records whether its helper was still alive when it had.
ORGANISM = """
import json, os, signal, subprocess, sys, time
out, save_s, own_session, deaf = sys.argv[1], float(sys.argv[2]), sys.argv[3] == "1", sys.argv[4] == "1"
helper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"], start_new_session=own_session)
def stop(*_):
    if deaf:
        return
    time.sleep(save_s)
    with open(out + ".saved", "w") as f:
        json.dump({"helper_alive": helper.poll() is None}, f)
    os._exit(0)
signal.signal(signal.SIGTERM, stop)
with open(out + ".tmp", "w") as f:
    json.dump({"pid": os.getpid(), "helper": helper.pid}, f)
os.replace(out + ".tmp", out)
while True:
    time.sleep(60)
"""


@pytest.fixture
def organism(tmp_path, monkeypatch):
    monkeypatch.setattr(ov_work_state, "state_path", lambda: tmp_path / "work.json")
    made = []

    def start(*, save_s=0.0, own_session=False, deaf=False, tether=False):
        out = tmp_path / f"o{len(made)}.json"
        argv = [sys.executable, "-c", ORGANISM, str(out), str(save_s), str(int(own_session)), str(int(deaf))]
        env = {k: v for k, v in os.environ.items() if k not in ("JARVIS_PARENT_PID", tethered_run.GRACE_ENV)}
        proc = subprocess.Popen(tethered_run.command(argv) if tether else argv, start_new_session=True, env=env)
        until = time.monotonic() + 30
        while not out.exists():
            assert proc.poll() is None and time.monotonic() < until, "the stand-in did not start"
            time.sleep(0.01)
        said = json.loads(out.read_text())
        made.append((proc, said))
        return proc, said, Path(str(out) + ".saved")
    yield start
    for proc, said in made:
        for pid in (said["helper"], said["pid"], proc.pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        proc.wait()


def stop(proc, *, tethered=False, found=FOUND):
    return asyncio.run(ov_stop.stop(proc, found, started_wall=0.0, tethered=tethered))


def gone(pid):
    return not pi.still_running({pid: pi.process_started_at(pid)}) if pi.pid_alive(pid) else True


# -- the parts, one at a time -------------------------------------------------------------------------------

@pytest.fixture
def sleeper():
    """Starts harmless sleeping children of this test, and ends them."""
    made = []

    def start(code="import time; time.sleep(120)", **kw):
        made.append(subprocess.Popen([sys.executable, "-c", code], **kw))
        return made[-1]
    yield start
    for proc in made:
        proc.kill()
        proc.wait()


def test_nobody_to_ask_is_not_asked():
    assert ov_stop.ask(None) is False


@pytest.mark.parametrize("count", [0, 1, 2])
def test_the_tethers_program_is_known_only_when_it_has_exactly_one(sleeper, count):
    code = ("import subprocess, sys, time\n"
            f"kids = [subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(5)']) for _ in range({count})]\n"
            "print(*[k.pid for k in kids], flush=True)\n"
            "time.sleep(120)")
    parent = sleeper(code, stdout=subprocess.PIPE, text=True)
    kids = [int(pid) for pid in parent.stdout.readline().split()]
    assert len(kids) == count
    assert pi.only_child(parent.pid) == (kids[0] if count == 1 else None)


def test_one_that_has_ended_and_is_not_yet_reaped_is_not_running(sleeper):
    import psutil
    proc = sleeper("input()", stdin=subprocess.PIPE)
    recorded = {proc.pid: pi.process_started_at(proc.pid)}
    assert pi.still_running(recorded) == recorded
    proc.stdin.close()
    until = time.monotonic() + 30
    while psutil.Process(proc.pid).status() != psutil.STATUS_ZOMBIE:
        assert time.monotonic() < until, "it did not end"
        time.sleep(0.01)
    assert pi.still_running(recorded) == {}


def test_one_that_cannot_be_identified_is_not_called_gone_and_not_signalled(sleeper, monkeypatch):
    proc = sleeper()
    recorded = {proc.pid: pi.process_started_at(proc.pid)}
    monkeypatch.setattr(pi, "process_started_at", lambda pid: None)
    assert pi.still_running(recorded) == recorded
    assert pi.end_recorded(recorded, 0.05) == recorded
    assert proc.poll() is None
    proc.kill()
    proc.wait()
    monkeypatch.setattr(pi, "is_same_process", lambda pid, started: None)      # it ended during the look
    assert pi.still_running(recorded) == {}


def test_one_that_would_not_end_is_returned(sleeper, monkeypatch):
    import psutil
    proc = sleeper()
    recorded = {proc.pid: pi.process_started_at(proc.pid)}
    for method in ("terminate", "kill"):
        monkeypatch.setattr(psutil.Process, method, lambda self: None)
    assert pi.end_recorded(recorded, 0.05) == recorded


@pytest.mark.parametrize("change", [{"pid": None}, {"pid": 0}, {"pid": -1}, {"pid": "7"}, {"pid": True}])
def test_a_budget_without_a_real_pid_is_not_read(tmp_path, change):
    path = tmp_path / "teardown.json"
    good = {"budget_s": 5.0, "pid": 7, "at": 1.0}
    path.write_text(json.dumps(good))
    assert ov_work_state.read_teardown(path) == good
    path.write_text(json.dumps({**good, **change}))
    assert ov_work_state.read_teardown(path) is None


# -- F1: the deadline ---------------------------------------------------------------------------------------

def test_the_deadline_is_what_o_v_published_plus_the_slack_else_the_fallback():
    assert ov_stop.deadline_s(FOUND, {"budget_s": 75.0})[0] == 78.0
    limit, basis = ov_stop.deadline_s(FOUND, None)
    assert limit == 23.0 and "fallback" in basis
    assert ov_stop.deadline_s(None, {"budget_s": 75.0})[0] == 75.0 and ov_stop.deadline_s(None, None)[0] == 0.0


def test_a_teardown_longer_than_the_tethers_own_grace_is_not_cut_off(organism, monkeypatch):
    proc, said, saved = organism(save_s=tethered_run._DEFAULT_GRACE_S + 1.5, tether=True)
    assert stop(proc, tethered=True) == {}
    assert json.loads(saved.read_text()) == {"helper_alive": True}
    assert proc.returncode == 0 and gone(said["helper"])


def test_one_that_does_not_end_in_its_deadline_is_ended(organism, caplog):
    proc, said, saved = organism(deaf=True)
    with caplog.at_level(logging.WARNING, logger="JARVIS.OvSibling"):
        assert stop(proc, found={"teardown_fallback_s": 0.2, "ipc_slack_s": 0.3}) == {}
    assert "did not end" in caplog.text and gone(said["pid"]) and gone(said["helper"]) and not saved.exists()


def test_o_v_publishes_its_budget_and_only_this_o_vs_word_is_believed(organism, tmp_path):
    proc, said, _ = organism(tether=True)
    path = ov_work_state.teardown_path()

    def write(**change):
        path.write_text(json.dumps({"budget_s": 61.0, "pid": said["pid"], "at": 100.0, **change}))
        return ov_stop.published_by(proc, 100.0)
    assert write()["budget_s"] == 61.0
    assert write(at=99.9) is None                                          # an earlier run's
    assert write(pid=os.getpid()) is None                                  # another process's
    for bad in ({"budget_s": 0}, {"budget_s": True}, {"budget_s": float("inf")}, {"pid": 0}, {"at": "now"}):
        assert write(**bad) is None
    path.unlink()
    assert ov_stop.published_by(proc, 0.0) is None
    assert ov_work_state.publish_teardown(42.5) and ov_work_state.read_teardown()["budget_s"] == 42.5
    assert ov_work_state.read_teardown()["pid"] == os.getpid() and (path.stat().st_mode & 0o777) == 0o600
    for bad in (0, -1, float("nan"), float("inf"), "30", True):
        assert not ov_work_state.publish_teardown(bad)
    assert ov_work_state.read_teardown()["budget_s"] == 42.5


def test_the_harness_publishes_the_budget_its_own_watchdog_is_armed_with():
    src = (Path(__file__).resolve().parents[2] / "backend/core/ouroboros/battle_test/harness.py").read_text()
    assert "ov_work_state.install(teardown_s=self._teardown_budget_s())" in src


def test_installing_publishes_the_budget_off_the_loop_whatever_the_phases_say(tmp_path, monkeypatch):
    monkeypatch.setattr(ov_work_state, "state_path", lambda: tmp_path / "work.json")
    monkeypatch.setattr(ov_work_state, "working_phases", lambda: None)
    monkeypatch.setattr(ov_work_state, "_INSTALLED", None)
    threads, real = [], ov_work_state.publish_teardown
    monkeypatch.setattr(ov_work_state, "publish_teardown",
                        lambda s: threads.append(threading.current_thread()) or real(s))

    async def go():
        assert ov_work_state.install(teardown_s=33.0) is None
        await asyncio.get_running_loop().shutdown_default_executor()
    asyncio.run(go())
    assert ov_work_state.read_teardown()["budget_s"] == 33.0 and threads[0] is not threading.main_thread()
    ov_work_state.teardown_path().unlink()
    assert ov_work_state.install() is None and ov_work_state.read_teardown() is None


# -- F3: O+V first, then proof ------------------------------------------------------------------------------

@pytest.mark.parametrize("tether", [False, True])
@pytest.mark.parametrize("own_session", [False, True])
def test_o_v_saves_its_place_before_its_helper_is_told_and_nothing_is_left(organism, tether, own_session):
    proc, said, saved = organism(save_s=0.3, own_session=own_session, tether=tether)
    assert stop(proc, tethered=tether) == {}
    assert json.loads(saved.read_text()) == {"helper_alive": True}
    assert gone(said["pid"]) and gone(said["helper"]) and proc.poll() is not None


def test_the_tether_is_never_the_one_asked(organism):
    proc, said, _ = organism(tether=True)
    assert ov_stop.look(proc, None, tethered=True).pid == said["pid"] != proc.pid
    assert ov_stop.look(proc, {"pid": said["pid"]}, tethered=False).pid == said["pid"]
    assert ov_stop.look(proc, None, tethered=False).pid == proc.pid


def test_a_helper_started_after_the_ask_is_found_through_the_group(organism):
    proc, said, _ = organism()
    asked = ov_stop.look(proc, None, tethered=False)
    late = ov_stop.Asked(asked.pid, asked.group, asked.since, {})          # nothing recorded beforehand
    os.kill(proc.pid, signal.SIGKILL)
    proc.wait()
    assert not gone(said["helper"])
    assert ov_stop.end_what_is_left(proc, late, 3.0) == {} and gone(said["helper"])


def test_a_pid_handed_out_again_is_not_signalled(organism):
    proc, _, _ = organism()
    started_at = pi.process_started_at(proc.pid)
    assert pi.end_recorded({proc.pid: started_at - 50.0}, 0.1) == {}
    assert proc.poll() is None
    assert pi.still_running({proc.pid: started_at}) == {proc.pid: started_at}


def test_a_group_is_only_looked_through_when_its_own_leader_led_it():
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])      # in the test's own group
    try:
        assert pi.group_led_by(child.pid) is None and pi.group_led_by(os.getpgrp()) is None
        assert pi.group_members(None, 0.0) == {}
        assert pi.group_members(os.getpgrp(), time.time() + 3600) == {}                  # older than the leader
        assert child.pid in pi.group_members(os.getpgrp(), 0.0)
    finally:
        child.kill()
        child.wait()


def test_one_that_cannot_be_asked_is_ended_without_waiting(organism, monkeypatch):
    proc, said, _ = organism()
    monkeypatch.setattr(ov_stop, "ask", lambda pid: False)
    before = time.monotonic()
    assert stop(proc) == {} and time.monotonic() - before < FOUND["teardown_fallback_s"]
    assert gone(said["helper"]) and not ov_stop.ask(None)


# -- the sibling: a stop is finished, whoever stops waiting ----------------------------------------------------

def slow_stop(monkeypatch, left=None):
    held = {"entered": asyncio.Event(), "go": asyncio.Event()}

    async def stopping(proc, found, **kw):
        held["entered"].set()
        await held["go"].wait()
        proc.kill()
        proc.wait()
        return dict(left or {})
    monkeypatch.setattr(ov_stop, "stop", stopping)
    return held


async def cut_off(sibling, held):
    """The authority's own notification, which gives up on an observer."""
    waiting = asyncio.ensure_future(sibling.on_pressure(PressureTier.CRITICAL))
    await asyncio.wait_for(held["entered"].wait(), 10)
    waiting.cancel()
    await asyncio.gather(waiting, return_exceptions=True)


def test_a_stop_outlives_the_authoritys_patience_and_returns_the_grant(world, started, monkeypatch):  # noqa: F811
    async def go():
        held, sibling = slow_stop(monkeypatch), ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await cut_off(sibling, held)
        before = sibling.status.state
        held["go"].set()
        await asyncio.wait_for(asyncio.gather(*sibling._acting), 10)
        return before, sibling.status, len(sibling._acting)
    before, after, acting = asyncio.run(go())
    assert before == ovs.STARTING and after.state == ovs.YIELDED and acting == 0
    assert world["broker"].given[0].events[-1] == "release"


def test_memory_that_eases_while_it_is_ending_brings_it_back(world, started, monkeypatch):  # noqa: F811
    async def go():
        held, sibling = slow_stop(monkeypatch), ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await cut_off(sibling, held)
        await sibling.on_pressure(PressureTier.OPTIMAL)                    # said once, while it still ends
        held["go"].set()
        await asyncio.wait_for(asyncio.gather(*sibling._acting), 10)
        state = sibling.status.state
        await sibling.stop()
        return state
    assert asyncio.run(go()) == ovs.STARTING and len(started.procs) == 2


def test_what_would_not_end_is_named_and_stays_counted_until_it_has(world, started, monkeypatch):  # noqa: F811
    amended = []

    async def amend(lease, held):
        amended.append((lease, held))

    async def go():
        other = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(60)")
        held, sibling = slow_stop(monkeypatch, left={other.pid: 1.0}), ovs.OvSibling(spawner=started)
        held["go"].set()
        await sibling.bring_up()
        grant = world["broker"].given[0]
        grant.lease_id, world["broker"].amend_lease_bytes = "L1", amend
        await sibling.on_pressure(PressureTier.CRITICAL)
        said, kept = sibling.status, list(grant.events)
        other.kill()
        await other.wait()
        await asyncio.wait_for(sibling._leftover, 10)
        return other.pid, said, kept, grant.events
    monkeypatch.setattr(ovs, "tree_rss", lambda pid: 7 * 1024 * 1024)
    pid, said, kept, events = asyncio.run(go())
    assert said.state == ovs.YIELDED and f"still running: PID {pid}" in said.detail
    assert "release" not in kept and events[-1] == "release" and amended == [("L1", 7 * 1024 * 1024)]


def test_an_ending_being_handled_when_the_exit_is_heard_is_counted_once(world, started, monkeypatch):  # noqa: F811
    from backend.core import process_exit

    async def go():
        heard = asyncio.Event()

        async def exited(pid, **kw):
            await heard.wait()
            return True
        monkeypatch.setattr(process_exit, "exited", exited)
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        watch = sibling._exit_watch
        started.procs[0].kill()
        started.procs[0].wait()
        async with sibling._lock:                                          # another path is handling it
            heard.set()
            await asyncio.sleep(0)
            await asyncio.sleep(0)                                         # the watch now waits for the lock
            await sibling._ended_on_its_own()
        await asyncio.wait_for(watch, 10)
        return list(sibling._yields), sibling.status.state
    yields, state = asyncio.run(go())
    assert yields == [] and state == ovs.NOT_STARTED
