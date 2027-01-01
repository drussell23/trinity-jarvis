"""An O+V that ends is noticed, and JARVIS's O+V is restarted by JARVIS (Item 3, audit 2026-12-01).

* The O+V the kernel started could die and stay "starting", its memory grant
  held, until a pressure report happened to look -- and nothing restarted it.
* An O+V the kernel adopted (the operator's own ``ov``) could go away, and
  JARVIS then had no O+V until the kernel restarted.
* ``ov restart`` SIGTERMed JARVIS's own O+V and started a standalone one, in
  the cockpit's posture, that outlived JARVIS.

The system says when a process ends (``core.process_exit``: kqueue); the
kernel's O+V is restarted by the kernel (``ov_sibling.request_restart``).
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import memory_budget_broker as mbb
from backend.core import ov_sibling as ovs
from backend.core import policy_file, process_exit
from backend.core.ouroboros.cli import ov, thin_client
from tests.core.test_ov_sibling import POLICY, Broker, sleeper


# ------------------------------------------------------------------ the system says when a process ends
def sleeping(seconds: float) -> subprocess.Popen:
    return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"])


def test_an_ending_is_told_when_it_happens():
    async def go():
        child = sleeping(0.3)
        started = time.monotonic()
        ended = await process_exit.exited(child.pid, timeout_s=5)
        child.wait()
        return ended, time.monotonic() - started
    ended, took = asyncio.run(go())
    assert ended is True and 0.2 < took < 3


def test_a_process_still_running_is_waited_for_no_longer_than_asked():
    child = sleeping(30)
    try:
        assert asyncio.run(process_exit.exited(child.pid, timeout_s=0.2)) is False
    finally:
        child.kill()
        child.wait()


@pytest.mark.parametrize("pid", [None, True, "1", 0, -5, 999_999])
def test_no_process_or_one_that_is_gone_has_ended(pid):
    assert asyncio.run(process_exit.exited(pid, timeout_s=1)) is True


def test_a_dead_child_not_yet_reaped_has_ended():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        for _ in range(200):                                               # a zombie: ended, its parent not told
            import psutil
            if psutil.Process(child.pid).status() == psutil.STATUS_ZOMBIE:
                break
            time.sleep(0.01)
        assert asyncio.run(process_exit.exited(child.pid, timeout_s=1)) is True
    finally:
        child.wait()


def test_no_reader_is_left_on_a_closed_queue():
    child = sleeping(0.1)

    async def go():
        loop = asyncio.get_running_loop()
        added, removed = [], []
        real_add, real_remove = loop.add_reader, loop.remove_reader
        loop.add_reader = lambda fd, cb, *a: added.append(fd) or real_add(fd, cb, *a)        # type: ignore[assignment]
        loop.remove_reader = lambda fd: removed.append(fd) or real_remove(fd)                # type: ignore[assignment]
        await process_exit.exited(child.pid, timeout_s=5)
        sleeper2 = sleeping(30)
        try:
            await process_exit.exited(sleeper2.pid, timeout_s=0.1)
        finally:
            sleeper2.kill()
            sleeper2.wait()
        return added, removed
    try:
        added, removed = asyncio.run(go())
    finally:
        child.wait()
    assert len(added) == 2 and removed == added


def test_one_that_ended_before_it_was_watched_has_ended():
    child = sleeping(0)
    child.wait()                                                           # reaped: the system knows it no more
    assert asyncio.run(process_exit.exited(child.pid, timeout_s=1)) is True


def test_without_a_kqueue_a_worker_waits_instead(monkeypatch):
    import types
    monkeypatch.setattr(process_exit, "select", types.SimpleNamespace())  # this module's view only: the loop keeps its own
    child = sleeping(0.2)
    try:
        assert asyncio.run(process_exit.exited(child.pid, timeout_s=5)) is True
        child2 = sleeping(30)
        import threading
        threading.Timer(3, child2.kill).start()                            # a wait that ignores its bound ends anyway
        started = time.monotonic()
        assert asyncio.run(process_exit.exited(child2.pid, timeout_s=0.2)) is False
        assert time.monotonic() - started < 2
        child2.kill()
        child2.wait()
    finally:
        child.wait()


def test_a_wait_is_cancellable():
    child = sleeping(30)

    async def go():
        waiting = asyncio.ensure_future(process_exit.exited(child.pid))
        await asyncio.sleep(0.05)
        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
    try:
        asyncio.run(go())
    finally:
        child.kill()
        child.wait()


# ------------------------------------------------------------------ the kernel's side
@pytest.fixture
def world(monkeypatch, tmp_path):
    held: Dict[str, Any] = {"policy": json.loads(json.dumps(POLICY)), "broker": Broker(), "socket": "absent",
                            "incumbent": None}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: json.loads(json.dumps(held["policy"]))
                        if n == "ov_sibling" else real(n, *a, **k))

    async def probe(path, **kw):
        return held["socket"]
    monkeypatch.setattr(thin_client, "probe_socket", probe)
    monkeypatch.setattr(thin_client, "_live_incumbent", lambda: held["incumbent"])

    async def never_serves(path, **kw):
        return False
    monkeypatch.setattr(thin_client, "await_socket", never_serves)
    monkeypatch.setattr(thin_client, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(mbb, "get_memory_budget_broker", lambda: held["broker"])
    monkeypatch.setattr(ovs, "footprint_path", lambda: tmp_path / "state" / "footprint.json")
    monkeypatch.setattr(ovs, "restart_request_path", lambda: tmp_path / "state" / "restart.json")
    ovs.reset_for_tests()
    yield held
    ovs.reset_for_tests()


@pytest.fixture
def started():
    spawn = sleeper()
    yield spawn
    for proc in spawn.procs:                                               # type: ignore[attr-defined]
        if proc.poll() is None:
            proc.kill()
        proc.wait()


async def until(check, tries: int = 150) -> bool:
    for _ in range(tries):
        if check():
            return True
        await asyncio.sleep(0.02)
    return False


def test_an_o_v_that_dies_returns_its_grant_and_is_brought_back(world, started):
    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        first_grant = world["broker"].given[0]
        started.procs[0].kill()                                            # type: ignore[attr-defined]
        back = await until(lambda: len(started.procs) == 2 and sibling.status.state == ovs.STARTING)
        await sibling.stop()
        return first_grant.events, back
    events, back = asyncio.run(go())
    assert events[-1] == "release" and back
    assert len(world["broker"].asked) == 2


def test_one_that_keeps_dying_waits_out_a_growing_cooldown(world, started):
    world["policy"]["resume"] = {"cooldown_s": 30, "backoff": 2.0, "max_cooldown_s": 600, "calm_after_s": 3600}

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        started.procs[0].kill()                                            # type: ignore[attr-defined]
        down = await until(lambda: sibling.status.state == ovs.NOT_STARTED and sibling._resume is not None)
        state, waiting = sibling.status.state, sibling._resume
        await sibling.stop()
        return down, state, waiting
    down, state, waiting = asyncio.run(go())
    assert down and state == ovs.NOT_STARTED and len(started.procs) == 1      # type: ignore[attr-defined]


def test_one_this_kernel_stopped_is_no_news(world, started):
    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        watch = sibling._exit_watch
        await sibling.stop()
        await asyncio.sleep(0.2)
        return watch, sibling.status.state
    watch, state = asyncio.run(go())
    assert watch.cancelled() and state == ovs.NOT_STARTED and len(started.procs) == 1   # type: ignore[attr-defined]


def test_when_the_o_v_it_adopted_ends_it_starts_its_own(world, started):
    other = sleeping(30)
    world["socket"], world["incumbent"] = "live", other.pid

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        adopted = await sibling.bring_up()
        await asyncio.sleep(0.1)                                           # the watch has read who it adopted
        world["socket"], world["incumbent"] = "absent", None
        other.kill()
        own = await until(lambda: sibling.status.state == ovs.STARTING)
        await sibling.stop()
        return adopted.state, own
    try:
        adopted, own = asyncio.run(go())
    finally:
        other.kill()
        other.wait()
    assert adopted == ovs.ADOPTED and own and len(started.procs) == 1   # type: ignore[attr-defined]


def test_an_ending_another_path_noticed_first_is_handled_once(world, started):
    """Memory pressure saw it dead before the system's word arrived: the
    pressure path owns that ending, and the word is no second ending."""
    from tests.core.test_ov_sibling import PressureTier

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        proc = started.procs[0]                                            # type: ignore[attr-defined]
        proc.kill()
        proc.wait()                                                        # dead before the loop hears of it
        await sibling._act_on_pressure(PressureTier.CRITICAL)              # on_pressure's own task, already running
        await asyncio.sleep(0.3)                                           # the system's word arrives
        yields, state = list(sibling._yields), sibling.status.state
        await sibling.stop()
        return yields, state
    yields, state = asyncio.run(go())
    assert yields == [] and state == ovs.NOT_STARTED


def test_an_adopted_o_v_with_no_pid_to_follow_is_left_to_its_owner(world, started, monkeypatch):
    world["socket"] = "live"
    probes: List[Any] = []

    async def probe(path, **kw):
        probes.append(path)
        return "live"
    monkeypatch.setattr(thin_client, "probe_socket", probe)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await asyncio.sleep(0.2)
        return sibling._exit_watch.done(), sibling.status.state
    done, state = asyncio.run(go())
    assert done and state == ovs.ADOPTED and started.procs == []          # type: ignore[attr-defined]
    assert len(probes) == 1                                                # adopted once, not again and again


# ------------------------------------------------------------------ ov restart asks the owner
def test_a_restart_is_asked_for_privately_and_read_back(tmp_path):
    import os
    import stat
    path = tmp_path / "r" / "restart.json"
    before = time.time()
    assert ovs.request_restart(path=path) is True
    assert ovs.requested_at(path) >= before and stat.S_IMODE(os.stat(path).st_mode) == 0o600
    for body in ("{", "[]", '{"at": "now"}', '{"at": true}'):
        path.write_text(body)
        assert ovs.requested_at(path) == 0.0
    assert ovs.requested_at(tmp_path / "missing.json") == 0.0
    assert ovs.request_restart(path=tmp_path / "\0bad") is False


def test_the_kernel_restarts_its_own_o_v_when_asked(world, started):
    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await asyncio.sleep(0.1)
        ovs.request_restart()
        again = await until(lambda: len(started.procs) == 2 and sibling.status.state == ovs.STARTING)
        first = started.procs[0].poll() is not None                        # type: ignore[attr-defined]
        await sibling.stop()
        return again, first
    again, first = asyncio.run(go())
    assert again and first


def test_a_request_older_than_its_o_v_restarts_nothing(world, started, tmp_path):
    path = tmp_path / "state" / "restart.json"

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await asyncio.sleep(0.1)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"at": time.time() - 3600}))            # a request of an earlier run
        await asyncio.sleep(0.3)
        count = len(started.procs)                                         # type: ignore[attr-defined]
        await sibling.stop()
        return count, sibling._restart_watch
    count, watch = asyncio.run(go())
    assert count == 1 and watch is None


def test_ov_restart_asks_jarvis_and_never_kills_its_o_v(monkeypatch):
    asked: List[bool] = []
    killed: List[Any] = []
    monkeypatch.setattr(ov, "_live_incumbent", lambda: 4242)
    monkeypatch.setattr(ov, "_owned_by_jarvis", lambda pid: True)
    monkeypatch.setattr(ovs, "request_restart", lambda: asked.append(True) or True)
    monkeypatch.setattr(ov.os, "kill", lambda *a: killed.append(a))
    said: List[str] = []
    assert ov._restart_daemon(said.append) == ov.RESTARTED_BY_OWNER
    assert asked == [True] and killed == [] and "asked JARVIS to restart it" in said[-1]
    monkeypatch.setattr(ovs, "request_restart", lambda: False)
    assert ov._restart_daemon(said.append) == 1 and killed == []


def test_a_standalone_organism_is_still_restarted_by_ov(monkeypatch):
    killed: List[Any] = []
    monkeypatch.setattr(ov, "_live_incumbent", lambda: 4242)
    monkeypatch.setattr(ov, "_owned_by_jarvis", lambda pid: False)

    def kill(pid, sig):
        killed.append((pid, sig))
        if sig == 0:
            raise ProcessLookupError()
    monkeypatch.setattr(ov.os, "kill", kill)
    assert ov._restart_daemon(lambda text: None) == 0 and killed[0][0] == 4242


@pytest.mark.parametrize("environ,owned", [
    ("jarvis-live", True), ("standalone", False), ("unreadable", False),
])
def test_who_owns_it_is_read_as_its_truth_header_reads_it(monkeypatch, environ, owned):
    import os
    import psutil
    from backend.core import owned_process

    class Proc:
        def __init__(self, pid):
            pass

        def environ(self):
            if environ == "unreadable":
                raise psutil.AccessDenied(1)
            if environ == "standalone":
                return {}
            return {"JARVIS_OV_OWNER": "jarvis", owned_process.PARENT_ENV: str(os.getpid())}
    monkeypatch.setattr(psutil, "Process", Proc)
    assert ov._owned_by_jarvis(4242) is owned


@pytest.mark.parametrize("ended,serving,rc", [
    (False, True, 1),            # the old one still serves: attaching now would reach the one being restarted
    (True, False, 1), (True, True, 0)])
def test_after_asking_it_attaches_to_the_o_v_jarvis_brought_back(monkeypatch, ended, serving, rc):
    attached: List[bool] = []

    async def exited(pid, *, timeout_s=None):
        return ended

    async def await_socket(path, *, deadline_s=None, **kw):
        return serving
    monkeypatch.setattr(process_exit, "exited", exited)
    monkeypatch.setattr(thin_client, "await_socket", await_socket)
    monkeypatch.setattr(ov, "_reconnect_grace_s", lambda: 10.0)
    monkeypatch.setattr(ov, "run_attach", lambda console, reconnect=False: attached.append(reconnect) or 0)
    console = type("C", (), {"lines": [], "print": lambda self, t="", **k: self.lines.append(t)})()
    assert ov._attach_after_owner_restart(console, 4242) == rc
    assert attached == ([True] if rc == 0 else [])


def test_with_no_grace_it_does_not_wait_and_says_so(monkeypatch):
    monkeypatch.setattr(ov, "_reconnect_grace_s", lambda: None)
    console = type("C", (), {"lines": [], "print": lambda self, t="", **k: self.lines.append(t)})()
    assert ov._attach_after_owner_restart(console, 4242) == 1 and "run ov attach" in console.lines[-1]


def test_ov_restart_attaches_after_the_owner_restarts(monkeypatch):
    seen: List[Any] = []
    monkeypatch.setattr(ov, "apply_arming", lambda inv, environ=None: None)
    monkeypatch.setattr(ov, "_live_incumbent", lambda: 4242)
    monkeypatch.setattr(ov, "_restart_daemon", lambda say: ov.RESTARTED_BY_OWNER)
    monkeypatch.setattr(ov, "_attach_after_owner_restart", lambda console, pid: seen.append(pid) or 0)
    assert ov.main(["restart"]) == 0 and seen == [4242]


def test_one_that_dies_while_memory_is_tight_waits_for_it_to_ease(world, started):
    from tests.core.test_ov_sibling import PressureTier

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.on_pressure(PressureTier.CONSTRAINED)                # tight, below the yield tier: kept
        started.procs[0].kill()                                            # type: ignore[attr-defined]
        down = await until(lambda: sibling.status.state == ovs.NOT_STARTED)
        await asyncio.sleep(0.2)
        count = len(started.procs)                                         # type: ignore[attr-defined]
        await sibling.stop()
        return down, count
    down, count = asyncio.run(go())
    assert down and count == 1


def test_an_adopted_o_v_ending_after_the_kernel_stopped_is_no_news(world, started):
    other = sleeping(30)
    world["socket"], world["incumbent"] = "live", other.pid

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await asyncio.sleep(0.1)
        await sibling.stop()
        world["socket"], world["incumbent"] = "absent", None
        other.kill()
        await asyncio.sleep(0.3)
        return sibling.status.state
    try:
        state = asyncio.run(go())
    finally:
        other.kill()
        other.wait()
    assert started.procs == [] and state != ovs.STARTING                  # type: ignore[attr-defined]
