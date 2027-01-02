"""The work burst: O+V says when it works, the kernel holds a second grant exactly that long.

An idle O+V watching its senses' ledgers needs little; an operation in
planning, generation or verification needs much more, and only while it
runs. O+V and the kernel are different processes with no channel, so O+V
says which it is in one small file (``core.ov_work_state``), and the kernel
(``core.ov_sibling``) -- woken by the file changing, never on a timer --
holds the burst grant while O+V works and returns it when the work ends.
"""
from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import file_watch
from backend.core import memory_budget_broker as mbb
from backend.core import ov_sibling as ovs
from backend.core import ov_work_state as ows
from backend.core import policy_file
from backend.core.ouroboros.cli import thin_client
from tests.core.test_ov_sibling import POLICY, Broker, Grant, sleeper

MB = 1024 * 1024


@pytest.fixture
def world(monkeypatch, tmp_path):
    held: Dict[str, Any] = {"policy": json.loads(json.dumps(POLICY)), "broker": Broker()}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: json.loads(json.dumps(held["policy"]))
                        if n == "ov_sibling" else real(n, *a, **k))

    async def absent(path, **kw):
        return "absent"
    monkeypatch.setattr(thin_client, "probe_socket", absent)
    monkeypatch.setattr(thin_client, "_live_incumbent", lambda: None)

    async def never_serves(path, **kw):
        return False
    monkeypatch.setattr(thin_client, "await_socket", never_serves)
    monkeypatch.setattr(thin_client, "repo_root", lambda: tmp_path)
    monkeypatch.setattr(mbb, "get_memory_budget_broker", lambda: held["broker"])
    monkeypatch.setattr(ovs, "footprint_path", lambda: tmp_path / "state" / "footprint.json")
    monkeypatch.setattr(ows, "state_path", lambda: tmp_path / "state" / "work.json")
    ovs.reset_for_tests()
    ows.reset_for_tests()
    yield held
    ovs.reset_for_tests()
    ows.reset_for_tests()


@pytest.fixture
def started():
    spawn = sleeper()
    yield spawn
    for proc in spawn.procs:                                               # type: ignore[attr-defined]
        if proc.poll() is None:
            proc.kill()
        proc.wait()


def say(path: Path, working: bool, ops: int, at: float, epoch: int = 1) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"working": working, "ops": ops, "at": at, "request_epoch": epoch}))


async def until(check, tries: int = 100) -> bool:
    for _ in range(tries):
        if check():
            return True
        await asyncio.sleep(0.02)
    return False


# ------------------------------------------------------------------ O+V says when it works
def test_the_work_state_is_said_only_when_it_goes_between_none_and_some(tmp_path):
    path = tmp_path / "work.json"
    state = ows.WorkState(frozenset({"GENERATE", "VERIFY"}), path=path)
    writes: List[int] = []
    real = state._write
    state._write = lambda count, epoch: writes.append(count) or real(count, epoch)   # type: ignore[assignment]
    state.start()
    state.observe("op-1", "CLASSIFY")                                       # not a working phase
    state.observe("op-1", "generate")                                       # none -> some: said (any case)
    state.observe("op-2", "verify")                                         # some -> more: not said
    state.observe("op-1", "APPROVE")                                        # waiting for a person: not working
    state.observe("op-2", "COMPLETE")                                       # some -> none: said
    assert writes == [0, 1, 0]
    assert ows.read(path)["working"] is False and ows.read(path)["ops"] == 0


def test_the_state_is_written_off_the_loop_when_one_runs(tmp_path):
    state = ows.WorkState(frozenset({"GENERATE"}), path=tmp_path / "work.json")
    threads: List[str] = []
    state._write = lambda count, epoch: threads.append(threading.current_thread().name)   # type: ignore[assignment]

    async def go():
        state.observe("op-1", "GENERATE")
        await asyncio.sleep(0.1)
    asyncio.run(go())
    assert threads and threads[0] != "MainThread"


def test_an_observer_that_breaks_never_breaks_a_transition(tmp_path):
    state = ows.WorkState(frozenset({"GENERATE"}), path=tmp_path / "no" / "\0bad")
    state.observe("op-1", "GENERATE")                                       # the write fails: not raised
    state.observe(None, object())                                           # type: ignore[arg-type]


def test_a_written_state_is_private_and_holds_only_its_four_fields(tmp_path):
    import os
    import stat
    path = tmp_path / "work.json"
    ows.WorkState(frozenset({"GENERATE"}), path=path)._write(2, 7)
    found = json.loads(path.read_text())
    assert set(found) == {"working", "ops", "at", "request_epoch"} and found["working"] is True and found["ops"] == 2
    assert found["request_epoch"] == 7
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600


@pytest.mark.parametrize("body", [
    "{", "[]", json.dumps({"working": "yes", "ops": 1, "at": 1.0}), json.dumps({"working": True, "ops": -1, "at": 1.0}),
    json.dumps({"working": True, "ops": True, "at": 1.0}), json.dumps({"working": True, "ops": 1, "at": "now"}),
    json.dumps({"working": True, "ops": 1, "at": True}), json.dumps({"working": True, "ops": 1}),
])
def test_a_state_not_of_the_shape_is_nothing_said(tmp_path, body):
    path = tmp_path / "work.json"
    path.write_text(body)
    assert ows.read(path) is None
    assert ows.read(tmp_path / "missing.json") is None


def test_phase_names_are_read_in_any_case_and_spacing(world):
    world["policy"]["burst"] = {"phases": [" generate ", "Verify"], "seed_mb": 1, "release_after_s": 0}
    assert ows.working_phases() == frozenset({"GENERATE", "VERIFY"})


@pytest.mark.parametrize("burst", [{"phases": []}, {"phases": "GENERATE"}, {"phases": ["GENERATE", ""]}, {},
                                   {"phases": [1]}])
def test_a_phase_list_that_does_not_hold_says_nothing(world, burst, caplog):
    world["policy"]["burst"] = burst
    assert ows.working_phases() is None and ows.install() is None
    assert "burst.phases does not hold" in " ".join(r.getMessage() for r in caplog.records)


def test_installed_once_it_observes_every_operation_and_says_none_first(world, tmp_path):
    from backend.core.ouroboros.governance import op_context
    state = ows.install()
    assert ows.install() is state
    assert state.observe in op_context._PHASE_TRANSITION_OBSERVERS
    assert ows.read(tmp_path / "state" / "work.json")["working"] is False
    op_context._notify_phase_transition("op-9", "GENERATE")
    assert ows.read(tmp_path / "state" / "work.json")["working"] is True
    ows.reset_for_tests()
    assert state.observe not in op_context._PHASE_TRANSITION_OBSERVERS


def test_an_install_that_fails_is_not_raised(world, monkeypatch):
    from backend.core.ouroboros.governance import op_context
    monkeypatch.setattr(op_context, "register_phase_transition_observer",
                        lambda cb: (_ for _ in ()).throw(RuntimeError("no")))
    assert ows.install() is None


def test_the_organism_says_its_work_once_its_loop_service_runs():
    from backend.core.ouroboros.battle_test import harness
    source = inspect.getsource(harness)
    booted = source.index("await self._governed_loop_service.start()")
    assert source.index("ov_work_state.install(teardown_s=") > booted


# ------------------------------------------------------------------ one way to wait for a file
def test_waiting_for_a_file_is_woken_by_its_change(tmp_path):
    path = tmp_path / "f.json"

    async def go():
        waiting = asyncio.ensure_future(file_watch.changed([path]))
        await asyncio.sleep(0.1)
        path.write_text("x")
        return await asyncio.wait_for(waiting, 3)
    assert asyncio.run(go()) is True


def test_with_no_kqueue_it_says_so_at_once(monkeypatch, tmp_path):
    monkeypatch.setattr(file_watch, "available", lambda: False)
    assert asyncio.run(file_watch.changed([tmp_path / "f"])) is False


def test_the_held_landings_notice_waits_the_same_way():
    from backend.core import held_landings_notice
    assert "file_watch.changed([path])" in inspect.getsource(held_landings_notice._ledger_changed)


# ------------------------------------------------------------------ how much a burst is
def test_the_burst_is_what_work_was_measured_to_take_beyond_the_start_grant():
    found = {"quantile": 0.95, "headroom": 1.25, "burst_seed_mb": 300}
    working = [800 * MB] * 19 + [5000 * MB]
    assert ovs.burst_bytes(found, working, 400 * MB) == (
        int(800 * MB * 1.25) - 400 * MB, "the 95% of 20 working measurement(s) beyond the start grant")
    assert ovs.burst_bytes(found, [100 * MB], 400 * MB)[0] == 0               # the start grant already covers it
    assert ovs.burst_bytes(found, [], 400 * MB) == (300 * MB, "the policy's first-run estimate of a burst")


def test_measurements_are_kept_apart_by_what_o_v_was_doing(tmp_path):
    path = tmp_path / "f.json"
    for value, working in ((5, False), (50, True), (7, False), (60, True), (70, True)):
        ovs.keep_peak(70, path, sample=value, keep=2, working=working)
    assert ovs.samples(path) == [5, 7] and ovs.samples(path, working=True) == [60, 70]
    path.write_text(json.dumps({"peak_bytes": 4, "samples": [3], "working_samples": "x"}))
    assert ovs.samples(path) == [3] and ovs.samples(path, working=True) == []   # an old file: idle only


def test_the_start_grant_is_sized_from_idle_measurements_only(world, started, tmp_path):
    for value in (200, 220):
        ovs.keep_peak(9000 * MB, sample=value * MB, keep=8)
    ovs.keep_peak(9000 * MB, sample=4000 * MB, keep=8, working=True)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.stop()
    asyncio.run(go())
    assert world["broker"].asked[0][1] == int(220 * MB * 1.25)


@pytest.mark.parametrize("burst", [{"phases": ["GENERATE"], "seed_mb": -1}, {"phases": [], "seed_mb": 1},
                                   {"phases": ["GENERATE"]}])
def test_a_burst_policy_that_does_not_hold_is_no_policy(world, burst):
    world["policy"]["burst"] = burst
    assert ovs.policy() is None


def test_the_shipped_policy_names_the_working_phases(world):
    import yaml
    path = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
    world["policy"] = yaml.safe_load(path.read_text())["ov_sibling"]
    assert ovs.policy()["burst_seed_mb"] > 0
    phases = ows.working_phases()
    assert {"GENERATE", "VERIFY", "CONTEXT_EXPANSION"} <= phases and "APPROVE" not in phases


# ------------------------------------------------------------------ the kernel holds it while O+V works
class BurstBroker(Broker):
    def __init__(self) -> None:
        super().__init__()
        self.refuse_burst = False

    async def request(self, component, wanted, priority, phase, *, ttl_seconds):
        if component == "ov_sibling:burst" and self.refuse_burst:
            self.asked.append((component, wanted, priority.name, phase.name, ttl_seconds))
            raise mbb.BudgetDeniedError("Swap hysteresis active")
        return await super().request(component, wanted, priority, phase, ttl_seconds=ttl_seconds)


@pytest.fixture
def by_hand(monkeypatch):
    """The work state is set by the test itself: the file follower (the one
    thing that sets it in a running kernel) is not started."""
    async def no_follower(self, proc):
        return None
    monkeypatch.setattr(ovs.OvSibling, "_follow_work", no_follower)


def bursts(broker: Broker) -> List[Any]:
    return [a for a in broker.asked if a[0] == "ov_sibling:burst"]


def test_a_burst_is_held_while_o_v_works_and_returned_when_it_stops(world, started, by_hand):
    world["broker"] = BurstBroker()

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.burst_to(True)
        held = sibling._burst
        await sibling.burst_to(True)                                       # already held: not asked again
        await sibling.burst_to(False)
        after = sibling._burst
        await sibling.stop()
        return held, after
    held, after = asyncio.run(go())
    assert [a[1] for a in bursts(world["broker"])] == [300 * MB]           # the seed: nothing measured working
    assert held.events == [("commit", 300 * MB), "release"] and after is None


def test_a_refused_burst_is_said_and_asked_again_on_the_authoritys_word(world, started, caplog, by_hand):
    world["broker"] = BurstBroker()
    world["broker"].refuse_burst = True

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.burst_to(True)
        refused = sibling._burst
        world["broker"].refuse_burst = False
        await sibling.on_admission("a grant was returned")
        granted = sibling._burst
        await sibling.stop()
        return refused, granted
    refused, granted = asyncio.run(go())
    assert refused is None and granted is not None and len(bursts(world["broker"])) == 2
    assert "work burst of 300 MB was refused" in caplog.text and "Swap hysteresis active" in caplog.text


@pytest.mark.parametrize("case", ["not running", "no broker", "no policy", "nothing beyond the grant"])
def test_no_burst_is_asked_for_when_there_is_nothing_to_hold_it_for(world, started, case, by_hand):
    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        if case == "not running":
            started.procs[0].kill()                                        # type: ignore[attr-defined]
            started.procs[0].wait()                                        # type: ignore[attr-defined]
        elif case == "no broker":
            world["broker"] = None
        elif case == "no policy":
            world["policy"] = None
        else:
            world["policy"]["burst"]["seed_mb"] = 0
        await sibling.burst_to(True)
        burst = sibling._burst
        await sibling.stop()
        return burst
    assert asyncio.run(go()) is None


def test_measuring_while_it_works_keeps_a_working_measurement(world, started, monkeypatch, by_hand):
    monkeypatch.setattr(ovs, "tree_rss", lambda pid: 777 * MB)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.measure()
        await sibling.burst_to(True)
        await sibling.measure()
        await sibling.stop()
    asyncio.run(go())
    # Measured working, and once more by the stop (still working then); idle before the burst.
    assert ovs.samples(working=True) == [777 * MB, 777 * MB] and ovs.samples() == [777 * MB]


class LeasingBroker(BurstBroker):
    """Counts like the authority: what each lease holds, and every amendment."""

    def __init__(self) -> None:
        super().__init__()
        self.amended: List[Any] = []

    async def request(self, component, wanted, priority, phase, *, ttl_seconds):
        grant = await super().request(component, wanted, priority, phase, ttl_seconds=ttl_seconds)
        grant.granted_bytes, grant.lease_id = wanted, component
        return grant

    async def amend_lease_bytes(self, lease_id: str, new_bytes: int) -> None:
        self.amended.append((lease_id, new_bytes // MB))
        next(g for g in self.given if g.lease_id == lease_id).granted_bytes = new_bytes


def test_what_the_burst_holds_is_not_counted_in_the_start_grant_too(world, started, monkeypatch, by_hand):
    """2026-12-31: 4,315 MB held was 5,105 MB on the authority's books."""
    world["broker"] = broker = LeasingBroker()
    holds = [0]
    monkeypatch.setattr(ovs, "tree_rss", lambda pid: holds[0] * MB)
    counted = []

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        start = sibling._grant.granted_bytes // MB
        await sibling.burst_to(True)                                       # 300 MB: the seed

        async def held(mb):
            holds[0] = mb
            await sibling.measure()
            counted.append(round(sibling._held_mb()) - mb)
        await held(start + 300)                                            # exactly what is granted: nothing to tell
        told = list(broker.amended)
        await held(start + 301)
        await sibling.burst_to(False)                                      # the burst goes back, the memory did not
        after = sibling._grant.granted_bytes // MB
        await sibling.stop()
        return start, told, after
    start, told, after = asyncio.run(go())
    assert told == [] and counted == [0, 0]
    assert broker.amended == [("ov_sibling", start + 1), ("ov_sibling", start + 301)] and after == start + 301


def test_a_release_that_comes_due_after_the_work_began_again_returns_nothing(world, started, by_hand):
    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.burst_to(True)
        burst = sibling._burst
        await sibling._release_now()
        kept = sibling._burst is burst and burst is not None
        await sibling.stop()
        return kept
    assert asyncio.run(go())


@pytest.mark.parametrize("held", [None, 0])
def test_a_burst_returned_with_nothing_measured_or_nothing_more_held_changes_no_grant(world, started, monkeypatch, by_hand,
                                                                                      held):
    world["broker"] = broker = LeasingBroker()
    monkeypatch.setattr(ovs, "tree_rss", lambda pid: held)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.burst_to(True)
        await sibling.burst_to(False)
        gone = sibling._burst
        await sibling.stop()
        return gone
    assert asyncio.run(go()) is None and broker.amended == []


def test_the_kernel_follows_what_o_v_says_through_the_file_itself(world, started, tmp_path):
    """End to end on the real file watch: no timer."""
    world["broker"] = BurstBroker()
    path = tmp_path / "state" / "work.json"
    say(path, True, 3, time.time() - 3600)                                 # a record of an earlier run

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await asyncio.sleep(0.2)
        stale = sibling._burst                                             # not believed
        say(path, True, 1, time.time() + 1)
        working = await until(lambda: sibling._burst is not None)
        say(path, False, 0, time.time() + 2)
        returned = await until(lambda: sibling._burst is None)
        follower = sibling._follower
        await sibling.stop()
        await asyncio.sleep(0)
        return stale, working, returned, sibling._follower, follower.cancelled()
    stale, working, returned, follower, cancelled = asyncio.run(go())
    assert stale is None and working and returned and follower is None
    assert cancelled                                                       # never left waiting on the file


def test_a_stop_or_an_end_returns_the_burst_and_stops_following(world, started, monkeypatch, by_hand):
    world["broker"] = BurstBroker()
    # The second start grant is the policy's 1 MB (no peak is read back), so the
    # second burst is what the first stop measured working, beyond that grant.
    world["policy"]["memory_mb"] = 1
    monkeypatch.setattr(ovs, "last_peak", lambda *a, **k: None)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        follower = sibling._follower
        await sibling.burst_to(True)
        burst = sibling._burst
        await sibling.stop()
        await asyncio.sleep(0)
        first = (follower.cancelled() or follower.done(), burst.events, sibling._burst, sibling._working)
        # A stop is for good (2026-12-27: nothing starts a stopped sibling again), so the
        # second O+V is the next kernel's: its own sibling, the same measurement on disk.
        assert (await sibling.bring_up()).state == ovs.NOT_STARTED
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.burst_to(True)
        second = sibling._burst
        started.procs[-1].kill()                                           # type: ignore[attr-defined]
        started.procs[-1].wait()                                           # type: ignore[attr-defined]
        await sibling._ended_on_its_own()
        return first, second.events, sibling._burst, sibling._working
    first, ended_events, after, working = asyncio.run(go())
    assert first[0] and first[1] == [("commit", 300 * MB), "release"] and first[2] is None and first[3] is False
    # The second burst is sized from the working measurement the first stop took, not the seed.
    assert ended_events[0][0] == "commit" and ended_events[0][1] != 300 * MB and ended_events[1] == "release"
    assert after is None and working is False


def test_a_file_that_cannot_be_watched_holds_no_burst_and_says_so(world, started, monkeypatch, caplog):
    monkeypatch.setattr(file_watch, "available", lambda: False)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await until(lambda: sibling._follower.done())
        done = sibling._follower.done()
        await sibling.stop()
        return done
    assert asyncio.run(go()) is True
    assert "its work state cannot be watched here" in caplog.text


def test_a_burst_that_cannot_be_returned_is_not_raised(world, started, by_hand):
    class Stuck(Grant):
        async def release(self) -> None:
            raise RuntimeError("stuck")

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        stuck = Stuck()
        stuck._committed = True
        sibling._burst = stuck
        await sibling._drop_burst("test")
        after = sibling._burst
        await sibling.stop()
        return after
    assert asyncio.run(go()) is None


# ------------------------------------------------------------------ following a file, never missing a change
def test_following_yields_at_once_then_at_each_change(tmp_path):
    path = tmp_path / "f.json"

    async def go():
        seen = []
        follower = file_watch.follow([path])
        await follower.__anext__()                                         # at once: look now
        seen.append("first")
        waiting = asyncio.ensure_future(follower.__anext__())
        await asyncio.sleep(0.1)
        assert not waiting.done()                                          # nothing changed: no yield
        path.write_text("x")
        await asyncio.wait_for(waiting, 3)
        seen.append("changed")
        again = asyncio.ensure_future(follower.__anext__())
        await asyncio.sleep(0.15)
        assert not again.done()                                            # that change is spent: no busy loop
        again.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await again
        await follower.aclose()
        return seen
    assert asyncio.run(go()) == ["first", "changed"]


def test_a_change_made_while_the_caller_looks_is_never_missed(tmp_path):
    """The gap a fresh watch per wait leaves: the change lands after the look
    and before the next wait is armed. Armed once, it wakes that wait."""
    path = tmp_path / "f.json"

    async def go():
        follower = file_watch.follow([path])
        await follower.__anext__()
        path.write_text("written while looking")                           # before the caller waits again
        await asyncio.sleep(0.2)
        await asyncio.wait_for(follower.__anext__(), 1)
        await follower.aclose()
        return True
    assert asyncio.run(go())


def test_where_nothing_can_be_watched_following_yields_once_and_ends(monkeypatch, tmp_path):
    monkeypatch.setattr(file_watch, "available", lambda: False)

    async def go():
        return [_ async for _ in file_watch.follow([tmp_path / "f"])]
    assert asyncio.run(go()) == [True]


def test_a_stopped_follower_closes_its_watch(monkeypatch, tmp_path):
    closed, made = [], []
    real = file_watch.FileWatch

    class Watch(real):                                                     # type: ignore[misc,valid-type]
        def __init__(self, paths):
            super().__init__(paths)
            made.append(self.fileno())

        def close(self):
            closed.append(True)
            super().close()
    monkeypatch.setattr(file_watch, "FileWatch", Watch)

    async def go():
        loop = asyncio.get_running_loop()
        follower = file_watch.follow([tmp_path / "f"])
        await follower.__anext__()
        await follower.aclose()
        return loop.remove_reader(made[0])                                  # True only if one was left behind
    left = asyncio.run(go())
    assert closed == [True] and left is False                              # no reader left on a closed watch


def test_a_follower_of_an_o_v_that_ended_on_its_own_stops_at_the_next_change(world, started, tmp_path):
    path = tmp_path / "state" / "work.json"

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        follower = sibling._follower
        await asyncio.sleep(0.1)
        started.procs[0].kill()                                            # type: ignore[attr-defined]
        started.procs[0].wait()                                            # type: ignore[attr-defined]
        say(path, True, 1, time.time() + 1)
        ended = await until(lambda: follower.done())
        await sibling.stop()
        return ended, sibling._burst
    ended, burst = asyncio.run(go())
    assert ended and burst is None


def answers(monkeypatch) -> List[Any]:
    """Every answer the kernel writes from here on: (state, the request it is for)."""
    written: List[Any] = []
    real = ows.write_grant

    def write_grant(state, *, epoch, **kw):
        written.append((state, epoch))
        return real(state, epoch=epoch, **kw)
    monkeypatch.setattr(ows, "write_grant", write_grant)
    return written


def followers() -> List[Any]:
    """The work followers that have not ended, in this loop."""
    return [task for task in asyncio.all_tasks()
            if not task.done() and getattr(task.get_coro(), "__qualname__", "") == "OvSibling._follow_work"]


def test_the_kernels_own_answer_is_not_answered_again(world, started, tmp_path, monkeypatch):
    """The answer is written beside the work state, in the folder the follower
    watches: it wakes the follower, which must find nothing new said."""
    world["broker"] = BurstBroker()
    path, written = tmp_path / "state" / "work.json", answers(monkeypatch)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        say(path, True, 1, time.time() + 1, epoch=1)
        held = await until(lambda: ("granted", 1) in written)
        await asyncio.sleep(0.3)                                           # its own answer has woken it by now
        once = list(written)
        say(path, True, 2, time.time() + 2, epoch=2)                       # O+V says something new
        again = await until(lambda: ("granted", 2) in written)
        await asyncio.sleep(0.3)
        await sibling.stop()
        return held, once, again, list(written)
    held, once, again, every = asyncio.run(go())
    assert held and once.count(("granted", 1)) == 1, f"one word of O+V's, one answer: {once}"
    assert again and every.count(("granted", 2)) == 1 and every.count(("granted", 1)) == 1, every


def test_an_o_v_that_comes_back_is_followed_by_one_follower_and_the_first_has_ended(world, started, tmp_path):
    """The cooldown here is 0: the kernel starts the next O+V as soon as the
    system says the first ended. Whichever happens first -- that, or the
    first follower's next look -- the first follower ends and one follows."""
    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        first = sibling._follower
        await asyncio.sleep(0.1)
        started.procs[0].kill()                                            # type: ignore[attr-defined]
        started.procs[0].wait()                                            # type: ignore[attr-defined]
        back = await until(lambda: len(started.procs) == 2 and sibling._follower not in (None, first))
        ended = await until(lambda: first.done())
        left = followers()
        second = sibling._follower
        await sibling.stop()
        return back, ended, left == [second], followers()
    back, ended, one, after = asyncio.run(go())
    assert back and ended, "the first O+V's follower outlived it"
    assert one and after == [], "each O+V has its own follower, and a stop leaves none"


def test_a_follower_of_an_o_v_that_is_no_longer_the_kernels_ends_at_its_first_look(world, started):
    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()                                           # the kernel's O+V runs
        earlier = asyncio.ensure_future(sibling._follow_work(object()))    # a follower of one before it
        ended = await until(lambda: earlier.done())
        mine = sibling._follower
        still = not mine.done()
        await sibling.stop()
        earlier.cancel()
        return ended, still
    ended, still = asyncio.run(go())
    assert ended, "it went on following an O+V that is not its own"
    assert still, "the O+V's own follower is not ended by it"


@pytest.fixture
def slow_to_end(monkeypatch):
    """The follower and the window task each take their time over ending:
    asked once (recorded here), each is still ending until it is ended again."""
    asked: List[str] = []

    def slow(name: str):
        async def task(self, proc):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                asked.append(name)
                await asyncio.Event().wait()
        return task
    monkeypatch.setattr(ovs.OvSibling, "_follow_work", slow("follower"))
    monkeypatch.setattr(ovs.OvSibling, "_show_cockpit", slow("window"))
    return asked


async def an_o_v_holding_a_burst(started) -> Any:
    sibling = ovs.OvSibling(spawner=started)
    await sibling.bring_up()
    await asyncio.sleep(0)                                                 # its tasks have begun
    await sibling.burst_to(True, epoch=1)
    assert sibling._burst is not None
    return sibling


def end_it(sibling: Any, started: Any, ending: str) -> "asyncio.Future[Any]":
    if ending == "stop":
        return asyncio.ensure_future(sibling.stop())
    started.procs[0].kill()
    started.procs[0].wait()
    return asyncio.ensure_future(sibling._ended_on_its_own())


@pytest.mark.parametrize("last", ["follower", "window"])
@pytest.mark.parametrize("ending", ["stop", "ended on its own"])
def test_what_followed_an_o_v_has_ended_before_the_kernel_goes_on(world, started, slow_to_end, ending, last):
    """Asked to end and WAITED for, each of them, before the burst is returned or anything is said."""
    world["broker"] = BurstBroker()

    async def go():
        sibling = await an_o_v_holding_a_burst(started)
        tasks = {"follower": sibling._follower, "window": sibling._cockpit}
        first = tasks.pop("window" if last == "follower" else "follower")
        going = end_it(sibling, started, ending)
        were_asked = await until(lambda: len(slow_to_end) == 2)
        early = await until(going.done, tries=25)
        meanwhile = (sibling._follower, sibling._cockpit, sibling._burst is not None, sibling.status.state)
        first.cancel()                                                     # one finishes ending; the other has not
        one_left = await until(first.done) and await until(going.done, tries=25)
        tasks[last].cancel()
        gone = await until(going.done)
        going.cancel()
        await sibling.stop()
        return were_asked, early, meanwhile, one_left, gone, [first.done(), tasks[last].done()], sibling.status.state
    were_asked, early, meanwhile, one_left, gone, done, state = asyncio.run(go())
    assert were_asked and sorted(slow_to_end) == ["follower", "window"], f"asked to end: {slow_to_end}"
    assert not early, "the kernel went on while they were still ending"
    assert meanwhile == (None, None, True, ovs.STARTING), "not the kernel's to hand on; the burst still held; nothing said yet"
    assert not one_left, f"the kernel went on while the {last} was still ending"
    assert gone and done == [True, True] and state == ovs.NOT_STARTED


def test_where_the_system_does_not_say_an_o_v_ended_its_follower_still_ends_at_the_next_change(world, started, tmp_path,
                                                                                              monkeypatch):
    """Nothing tells the kernel the O+V ended (no exit watch here): the follower finds it out at its next look."""
    from backend.core import process_exit

    async def never_said(pid):
        await asyncio.Event().wait()
    monkeypatch.setattr(process_exit, "exited", never_said)
    path = tmp_path / "state" / "work.json"

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        follower = sibling._follower
        await asyncio.sleep(0.1)
        started.procs[0].kill()                                            # type: ignore[attr-defined]
        started.procs[0].wait()                                            # type: ignore[attr-defined]
        say(path, True, 1, time.time() + 1)
        ended = await until(lambda: follower.done())
        outcome = (follower.cancelled(), len(started.procs), sibling._burst)
        await sibling.stop()
        return ended, outcome
    ended, outcome = asyncio.run(go())
    assert ended and outcome == (False, 1, None), "it ended by itself: not cancelled, nothing started, no burst asked for"


def test_tasks_that_ended_in_an_earlier_loop_are_not_waited_for(world, started):
    """A bring-up in one loop and a stop in the next: the tasks ended with
    the first loop, and there is nothing of them to wait for in the second."""
    sibling = ovs.OvSibling(spawner=started)
    asyncio.run(sibling.bring_up())
    follower, cockpit = sibling._follower, sibling._cockpit
    assert follower.done() and cockpit.done()
    asyncio.run(sibling.stop())
    assert sibling.status.state == ovs.NOT_STARTED and sibling._follower is None and sibling._cockpit is None


# ------------------------------------------------------------------ every request is answered, for the request it names
def answer() -> Dict[str, Any]:
    found = ows.read_grant()
    assert found is not None, "the kernel said nothing"
    return found


def test_a_grant_is_answered_for_the_request_that_asked_with_what_o_v_holds(world, started, by_hand):
    world["broker"] = BurstBroker()

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.burst_to(True, epoch=41)
        first = answer()
        await sibling.burst_to(True, epoch=42)                             # still held: this request granted too
        second = answer()
        await sibling.stop()
        return first, second, sibling
    first, second, sibling = asyncio.run(go())
    assert first["state"] == "granted" and first["for_request_epoch"] == 41
    assert first["granted_mb"] == 300.0 + world["policy"]["memory_mb"]     # the start grant and the burst
    assert second["state"] == "granted" and second["for_request_epoch"] == 42
    assert second["granted_mb"] == first["granted_mb"] and len(bursts(world["broker"])) == 1


def test_a_refusal_is_answered_with_the_authoritys_reason(world, started, by_hand):
    world["broker"] = BurstBroker()
    world["broker"].refuse_burst = True

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.burst_to(True, epoch=7)
        refused = answer()
        world["broker"].refuse_burst = False
        await sibling.on_admission("a grant was returned")
        granted = answer()
        await sibling.stop()
        return refused, granted
    refused, granted = asyncio.run(go())
    assert refused == {**refused, "state": "refused", "for_request_epoch": 7, "granted_mb": 0.0,
                       "reason": "Swap hysteresis active"}
    assert granted["state"] == "granted" and granted["for_request_epoch"] == 7


@pytest.mark.parametrize("case,state,reason", [
    ("not running", "none", "the kernel is not running this O+V"),
    ("no broker", "none", "no memory authority runs here"),
    ("no policy", "none", "ov_sibling is not in the policy"),
    ("nothing beyond the grant", "granted", ""),
    ("the kernel faults", "none", "the kernel could not handle the burst (measuring broke)"),
])
def test_no_request_is_left_unanswered(world, started, monkeypatch, by_hand, case, state, reason):
    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        if case == "not running":
            started.procs[0].kill()                                        # type: ignore[attr-defined]
            started.procs[0].wait()                                        # type: ignore[attr-defined]
        elif case == "no broker":
            world["broker"] = None
        elif case == "no policy":
            world["policy"] = None
        elif case == "nothing beyond the grant":
            world["policy"]["burst"]["seed_mb"] = 0
        else:
            def broke(**kw):
                raise RuntimeError("measuring broke")
            monkeypatch.setattr(ovs, "samples", broke)
        await sibling.burst_to(True, epoch=3)
        said = answer()
        await sibling.stop()
        return said, sibling
    said, sibling = asyncio.run(go())
    assert (said["state"], said["reason"], said["for_request_epoch"]) == (state, reason, 3)
    if case == "nothing beyond the grant":
        assert said["granted_mb"] == float(world["policy"]["memory_mb"])  # the start grant alone


def test_the_burst_is_returned_only_after_the_work_has_been_quiet_and_new_work_keeps_it(world, started, by_hand):
    world["broker"] = BurstBroker()
    world["policy"]["burst"]["release_after_s"] = 0.3

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.burst_to(True, epoch=1)
        held = sibling._burst
        await sibling.burst_to(False)
        await asyncio.sleep(0.15)
        kept_while_quiet = sibling._burst is held and answer()["state"] == "granted"
        await sibling.burst_to(True, epoch=2)                              # work again before the release
        await asyncio.sleep(0.4)
        kept_through = sibling._burst is held and answer()["for_request_epoch"] == 2
        await sibling.burst_to(False)
        # Returned AND said: the kernel lets go of the burst first, then writes its answer off the loop.
        released = await until(lambda: sibling._burst is None and answer()["state"] == "none", tries=60)
        said = answer()
        await sibling.stop()
        return kept_while_quiet, kept_through, released, said, held
    kept_while_quiet, kept_through, released, said, held = asyncio.run(go())
    assert kept_while_quiet and kept_through and released
    assert said["state"] == "none" and said["reason"] == "the work ended" and held.events[-1] == "release"
    assert len(bursts(world["broker"])) == 1                               # held throughout: asked once


def test_with_no_quiet_time_the_burst_is_returned_at_once(world, started, by_hand):
    world["broker"] = BurstBroker()

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.burst_to(True, epoch=1)
        await sibling.burst_to(False)
        gone = sibling._burst is None
        said = answer()
        await sibling.stop()
        return gone, said
    gone, said = asyncio.run(go())
    assert gone and said["state"] == "none"


def test_a_stop_while_the_release_waits_returns_the_burst_and_cancels_the_wait(world, started, by_hand):
    world["broker"] = BurstBroker()
    world["policy"]["burst"]["release_after_s"] = 30

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.burst_to(True, epoch=1)
        held = sibling._burst
        await sibling.burst_to(False)
        waiting = sibling._release is not None
        await sibling.stop()
        return waiting, sibling._release, sibling._burst, held
    waiting, release, burst, held = asyncio.run(go())
    assert waiting and release is None and burst is None and held.events[-1] == "release"


@pytest.mark.parametrize("value", [-1, "30", True])
def test_a_negative_or_unnumbered_quiet_time_is_no_policy(world, value):
    world["policy"]["burst"]["release_after_s"] = value
    assert ovs.policy() is None


def test_the_follower_passes_the_request_it_read_and_none_for_a_stale_record(world, started, tmp_path):
    asked: List[Any] = []

    async def go():
        sibling = ovs.OvSibling(spawner=started)

        async def note(working, *, epoch=None):
            asked.append((working, epoch))
        sibling.burst_to = note                                            # type: ignore[assignment]
        say(tmp_path / "state" / "work.json", True, 1, time.time() + 5, epoch=77)
        await sibling.bring_up()
        await until(lambda: (True, 77) in asked)
        say(tmp_path / "state" / "work.json", True, 1, 1.0, epoch=78)      # written before this kernel began
        await until(lambda: (False, None) in asked)
        await sibling.stop()
    asyncio.run(go())
    assert (True, 77) in asked and (False, None) in asked
