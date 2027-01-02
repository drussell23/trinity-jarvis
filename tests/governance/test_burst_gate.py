"""An operation waits for its memory before its heavy work (audit 2026-12-02).

O+V asked the kernel for a work burst when an operation started working, and
nothing waited for the answer: the operation went straight into context
expansion, generation and the test run on whatever memory there was. The
kernel now answers every request, and the operation waits for that answer --
woken by events, paused while the user is served, bounded, and ended only
before anything is applied.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest

from backend.core import ov_work_state as ows
from backend.core import spend_pools
from backend.core.ouroboros.governance import burst_gate as bg

GATE = {"max_concurrent_heavy_ops": 2, "per_op_burst_mb": 400.0, "wait_timeout_s": 30.0,
        "user_goal_wait_timeout_s": 60.0, "max_wall_wait_s": 120.0, "aging_s": 600.0,
        "high_urgencies": frozenset({"critical", "high"})}


@pytest.fixture
def world(monkeypatch, tmp_path):
    """One O+V owned by THIS process as its kernel, its work state saying
    request 5, the grant file in a private folder, nobody being served."""
    found = dict(GATE)
    monkeypatch.setattr(bg, "policy", lambda: dict(found))
    monkeypatch.setattr(ows, "state_path", lambda: tmp_path / "ov" / "work.json")
    monkeypatch.setattr(ows, "working_phases", lambda: frozenset({"CONTEXT_EXPANSION", "GENERATE", "VERIFY"}))
    state = SimpleNamespace(request_epoch=5)
    monkeypatch.setattr(ows, "_INSTALLED", state)
    live = {"why": ""}
    monkeypatch.setattr(spend_pools, "live_now", lambda: live["why"])
    monkeypatch.setattr(spend_pools, "asked_by_a_person", lambda source: source == "operator")
    bg.reset_for_tests()
    yield SimpleNamespace(policy=found, state=state, live=live, tmp=tmp_path)
    bg.reset_for_tests()


def op(op_id: str, source: str = "test_failure", urgency: str = "normal") -> Any:
    return SimpleNamespace(op_id=op_id, signal_source=source, signal_urgency=urgency)


def grant(state: str = "granted", *, epoch: int = 5, mb: float = 800.0, reason: str = "",
          pid: Any = None) -> None:
    ows.write_grant(state, epoch=epoch, granted_mb=mb, reason=reason)
    if pid is not None:                                                    # another kernel's answer
        path = ows.grant_path()
        record = json.loads(path.read_text())
        record["kernel_pid"] = pid
        path.write_text(json.dumps(record))


async def until(check, tries: int = 300) -> bool:
    for _ in range(tries):
        if check():
            return True
        await asyncio.sleep(0.01)
    return False


def run(coro):
    return asyncio.run(coro)


# ------------------------------------------------------------------ the request and the answer
def test_a_request_is_new_only_when_work_goes_from_none_to_some(tmp_path):
    state = ows.WorkState(frozenset({"GENERATE"}), path=tmp_path / "w.json")
    first = state.request_epoch
    state.observe("a", "GENERATE")
    second = state.request_epoch
    state.observe("b", "GENERATE")                                         # some to more: the same request
    state.observe("a", "COMPLETE")
    third = state.request_epoch
    state.observe("b", "COMPLETE")
    state.observe("c", "GENERATE")                                         # none to some again: a new one
    assert second == first + 1 and third == second and state.request_epoch == second + 1
    assert ows.read(tmp_path / "w.json")["request_epoch"] == state.request_epoch


def test_a_later_o_v_never_asks_with_an_older_request():
    earlier = ows.WorkState(frozenset({"GENERATE"})).request_epoch
    time.sleep(0.001)
    assert ows.WorkState(frozenset({"GENERATE"})).request_epoch > earlier


def test_the_answer_is_private_whole_and_read_back(tmp_path):
    path = tmp_path / "g" / "burst_grant.json"
    assert ows.write_grant("granted", epoch=9, granted_mb=812.34, path=path)
    found = ows.read_grant(path)
    assert found["state"] == "granted" and found["for_request_epoch"] == 9 and found["granted_mb"] == 812.3
    assert found["kernel_pid"] == os.getpid() and stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert ows.write_grant("refused", epoch=9, granted_mb=500, reason="low headroom", path=path)
    assert ows.read_grant(path)["granted_mb"] == 0.0 and ows.read_grant(path)["reason"] == "low headroom"
    assert ows.write_grant("maybe", epoch=9, path=path) is False


@pytest.mark.parametrize("change", [
    {"for_request_epoch": "9"}, {"for_request_epoch": True}, {"state": "maybe"}, {"granted_mb": -1},
    {"granted_mb": True}, {"reason": None}, {"kernel_pid": 0}, {"kernel_pid": "1"}, {"emitted_at": "now"},
])
def test_an_answer_not_of_its_shape_is_not_half_read(tmp_path, change):
    path = tmp_path / "g.json"
    ows.write_grant("granted", epoch=9, granted_mb=800, path=path)
    record = json.loads(path.read_text())
    record.update(change)
    path.write_text(json.dumps(record))
    assert ows.read_grant(path) is None
    assert ows.read_grant(tmp_path / "missing.json") is None


def test_a_record_is_on_disk_before_it_is_named(tmp_path, monkeypatch):
    from backend.core import kernel_runtime_identity as kri
    synced: List[int] = []
    real = os.fsync
    monkeypatch.setattr(kri.os, "fsync", lambda fd: synced.append(fd) or real(fd))
    kri.write_private_json(tmp_path / "x.json", {"a": 1})
    assert len(synced) == 1 and stat.S_IMODE(os.stat(tmp_path / "x.json").st_mode) == 0o600


def test_a_work_record_without_its_request_is_not_believed(tmp_path):
    path = tmp_path / "w.json"
    path.write_text(json.dumps({"working": True, "ops": 1, "at": 1.0}))
    assert ows.read(path) is None


# ------------------------------------------------------------------ the gate's policy and ranks
@pytest.fixture
def held_policy(monkeypatch):
    from backend.core import policy_file
    gate = {"max_concurrent_heavy_ops": 2, "per_op_burst_mb": 400, "wait_timeout_s": 300,
            "user_goal_wait_timeout_s": 900, "max_wall_wait_s": 1800, "aging_s": 120,
            "high_urgencies": ["Critical", "high"]}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: {"burst": {"gate": json.loads(json.dumps(gate))}}
                        if n == "ov_sibling" else real(n, *a, **k))
    bg.reset_for_tests()
    yield gate
    bg.reset_for_tests()


def test_the_shipped_policy_holds():
    bg.reset_for_tests()
    found = bg.policy()
    assert found is not None and found["max_concurrent_heavy_ops"] >= 1
    assert found["max_wall_wait_s"] >= max(found["wait_timeout_s"], found["user_goal_wait_timeout_s"])


@pytest.mark.parametrize("change", [
    {"max_concurrent_heavy_ops": 0}, {"max_concurrent_heavy_ops": 1.5}, {"per_op_burst_mb": 0},
    {"wait_timeout_s": True}, {"aging_s": -1}, {"max_wall_wait_s": 100}, {"high_urgencies": "high"},
    {"high_urgencies": [""]},
])
def test_a_gate_policy_that_does_not_hold_lets_nothing_wait_and_says_so_once(held_policy, caplog, change):
    held_policy.update(change)
    with caplog.at_level("WARNING"):
        assert bg.policy() is None and bg.policy() is None
    assert len([r for r in caplog.records if "does not hold" in r.getMessage()]) == 1


def test_the_held_policy_is_read_with_its_urgencies_in_lower_case(held_policy):
    assert bg.policy()["high_urgencies"] == frozenset({"critical", "high"})


@pytest.mark.parametrize("ctx,rank", [
    (op("x", "operator"), bg.USER_GOAL), (op("x", "operator", "low"), bg.USER_GOAL),
    (op("x", "runtime_health", "critical"), bg.HIGH_URGENCY), (op("x", "test_failure", " High "), bg.HIGH_URGENCY),
    (op("x", "goal_discovery", "normal"), bg.OTHER), (SimpleNamespace(op_id="x"), bg.OTHER),
])
def test_each_operation_is_ranked_by_who_it_is_for(world, ctx, rank):
    assert bg.rank_of(ctx, bg.policy()) == rank


# ------------------------------------------------------------------ who waits at all
def test_an_o_v_no_kernel_owns_never_waits(monkeypatch):
    bg.reset_for_tests()
    monkeypatch.setattr(bg, "owner_pid", lambda env=None: None)
    assert bg.get() is None
    run(bg.checkpoint(op("a")))                                            # returns at once


def test_the_owner_is_read_as_the_truth_header_reads_it(monkeypatch):
    from backend.core import owned_process
    env = {"JARVIS_OV_OWNER": "jarvis", owned_process.PARENT_ENV: str(os.getpid())}
    assert bg.owner_pid(env) == os.getpid()
    assert bg.owner_pid({}) is None


def test_with_no_work_state_said_here_nothing_waits(world, monkeypatch, caplog):
    monkeypatch.setattr(ows, "_INSTALLED", None)
    gate = bg.BurstGate(owner_pid=os.getpid())
    with caplog.at_level("WARNING"):
        run(asyncio.wait_for(gate.checkpoint(op("a")), 2))
    assert any("cannot ask for" in r.getMessage() for r in caplog.records)


def test_without_a_gate_policy_nothing_waits(world, monkeypatch):
    monkeypatch.setattr(bg, "policy", lambda: None)
    run(asyncio.wait_for(bg.BurstGate(owner_pid=os.getpid()).checkpoint(op("a")), 2))


# ------------------------------------------------------------------ waiting for THIS request's answer
def test_an_operation_waits_until_its_own_kernel_grants_its_own_request(world):
    async def go():
        gate = bg.BurstGate(owner_pid=os.getpid())
        task = asyncio.ensure_future(gate.checkpoint(op("a")))
        await asyncio.sleep(0.1)
        seen = [gate.snapshot()["waiting"][0]["why"]]
        grant(epoch=4)                                                     # an earlier request's answer
        await asyncio.sleep(0.2)
        seen.append(gate.snapshot()["waiting"][0]["why"])
        grant(pid=os.getpid() + 1)                                         # another kernel's answer
        await asyncio.sleep(0.2)
        seen.append(gate.snapshot()["waiting"][0]["why"])
        grant()                                                            # this one's
        await asyncio.wait_for(task, 3)
        gate.close()
        return seen, gate.snapshot()
    seen, after = run(go())
    assert seen == ["waiting for the kernel's answer", "waiting for the kernel's answer to this request",
                    "the answer is not from this O+V's kernel"]
    assert after == {"working": 1, "waiting": []}


def test_a_refusal_is_said_with_the_authoritys_reason_and_a_later_grant_lets_it_go(world):
    async def go():
        gate = bg.BurstGate(owner_pid=os.getpid())
        grant("refused", reason="BOOT_OPTIONAL admits no background work")
        task = asyncio.ensure_future(gate.checkpoint(op("a")))
        await asyncio.sleep(0.15)
        why = gate.snapshot()["waiting"][0]["why"]
        grant()
        await asyncio.wait_for(task, 3)
        gate.close()
        return why
    assert run(go()) == "burst refused: BOOT_OPTIONAL admits no background work"


def test_no_more_operations_work_at_once_than_the_grant_has_room_for(world):
    world.policy["max_concurrent_heavy_ops"] = 5

    async def go():
        grant(mb=800)                                                      # 800 // 400: room for two
        gate = bg.BurstGate(owner_pid=os.getpid())
        tasks = [asyncio.ensure_future(gate.checkpoint(op(n))) for n in ("a", "b", "c")]
        await asyncio.sleep(0.2)
        done = [t.done() for t in tasks]
        why = gate.snapshot()["waiting"][0]["why"]
        gate._phase_changed("a", "COMPLETE")                               # one finishes: room for the third
        await asyncio.wait_for(tasks[2], 3)
        gate.close()
        return done, why
    done, why = run(go())
    assert done == [True, True, False] and why == "granted, and 2 operation(s) already work (room for 2)"


def test_a_small_grant_still_lets_one_work_and_the_policy_caps_a_large_one(world):
    async def go(mb, cap):
        world.policy["max_concurrent_heavy_ops"] = cap
        grant(mb=mb)
        gate = bg.BurstGate(owner_pid=os.getpid())
        tasks = [asyncio.ensure_future(gate.checkpoint(op(n))) for n in ("a", "b", "c")]
        await asyncio.sleep(0.2)
        count = sum(t.done() for t in tasks)
        for t in tasks:
            t.cancel()
        gate.close()
        return count
    assert run(go(100, 5)) == 1 and run(go(4000, 2)) == 2


def test_when_one_goes_a_waiter_that_looked_first_is_woken_to_take_the_room_left(world):
    """Both wake on the grant; the background op decides first, is not first in
    line and sleeps; the person's goal is admitted -- and room for a second is
    left, which the background op must be woken to take (not its deadline)."""
    async def go():
        grant("refused", reason="low headroom")
        gate = bg.BurstGate(owner_pid=os.getpid())
        background = asyncio.ensure_future(gate.checkpoint(op("background", "goal_discovery")))
        await asyncio.sleep(0.05)
        person = asyncio.ensure_future(gate.checkpoint(op("person", "operator")))
        await asyncio.sleep(0.1)
        grant(mb=800)                                                      # room for two
        await asyncio.wait_for(asyncio.gather(person, background), 2)
        gate.close()
    run(go())


def test_a_persons_goal_goes_before_background_work_that_waited_longer(world):
    world.policy["max_concurrent_heavy_ops"] = 1

    async def go():
        grant(mb=400)
        gate = bg.BurstGate(owner_pid=os.getpid())
        first = asyncio.ensure_future(gate.checkpoint(op("running")))
        await asyncio.wait_for(first, 2)
        background = asyncio.ensure_future(gate.checkpoint(op("background", "goal_discovery")))
        await asyncio.sleep(0.05)
        urgent = asyncio.ensure_future(gate.checkpoint(op("urgent", "runtime_health", "critical")))
        await asyncio.sleep(0.05)
        person = asyncio.ensure_future(gate.checkpoint(op("person", "operator")))
        await asyncio.sleep(0.1)
        order: List[str] = []
        for done_op in ("running", "next", "next"):
            gate._phase_changed(order[-1] if order else "running", "COMPLETE")
            winner = await _first_done({"background": background, "urgent": urgent, "person": person}, order)
            order.append(winner)
        gate.close()
        return order
    assert run(go()) == ["person", "urgent", "background"]


async def _first_done(tasks, already) -> str:
    for _ in range(300):
        for name, task in tasks.items():
            if name not in already and task.done():
                return name
        await asyncio.sleep(0.01)
    raise AssertionError("no waiter went")


def test_waiting_long_enough_raises_background_work_above_newer_urgent_work(world):
    world.policy.update(max_concurrent_heavy_ops=1, aging_s=0.3)

    async def go():
        grant(mb=400)
        gate = bg.BurstGate(owner_pid=os.getpid())
        await asyncio.wait_for(gate.checkpoint(op("running")), 2)
        old = asyncio.ensure_future(gate.checkpoint(op("old", "goal_discovery")))
        await asyncio.sleep(0.7)                                           # two rank-steps of age
        new = asyncio.ensure_future(gate.checkpoint(op("new", "runtime_health", "critical")))
        await asyncio.sleep(0.05)
        gate._phase_changed("running", "COMPLETE")
        winner = await _first_done({"old": old, "new": new}, [])
        new.cancel()
        gate.close()
        return winner
    assert run(go()) == "old"


# ------------------------------------------------------------------ what ends a wait, and what does not
def test_cancel_ends_a_wait_before_anything_is_applied_at_once(world):
    async def go():
        gate = bg.BurstGate(owner_pid=os.getpid())
        task = asyncio.ensure_future(gate.checkpoint(op("a")))
        await asyncio.sleep(0.1)
        began = time.monotonic()
        gate.note_cancel_requested("a")
        with pytest.raises(bg.BurstWaitEnded) as ended:
            await asyncio.wait_for(task, 2)
        took = time.monotonic() - began
        gate.close()
        return ended.value.reason, took
    reason, took = run(go())
    assert reason == bg.CANCELLED_REASON and took < 0.1


def test_after_apply_cancel_returns_to_the_pipelines_own_handling(world):
    async def go():
        gate = bg.BurstGate(owner_pid=os.getpid())
        task = asyncio.ensure_future(gate.checkpoint(op("a"), bg.CONTINUE))
        await asyncio.sleep(0.1)
        gate.note_cancel_requested("a")
        await asyncio.wait_for(task, 2)
        gate.close()
    run(go())


def test_an_immediate_cancel_token_ends_the_wait_too(world, monkeypatch):
    from backend.core.ouroboros.governance import cancel_token
    monkeypatch.setattr(cancel_token, "current_cancel_token", lambda: SimpleNamespace(is_cancelled=True))

    async def go():
        gate = bg.BurstGate(owner_pid=os.getpid())
        with pytest.raises(bg.BurstWaitEnded):
            await asyncio.wait_for(gate.checkpoint(op("a")), 2)
        gate.close()
    run(go())


def test_the_loops_cancel_request_reaches_a_waiting_operation(world, monkeypatch):
    from backend.core.ouroboros.governance.governed_loop_service import GovernedLoopService
    told: List[str] = []
    monkeypatch.setattr(bg, "note_cancel_requested", told.append)
    gls = GovernedLoopService.__new__(GovernedLoopService)
    gls._active_ops = {"op-123456", "op-999"}
    gls._cancel_requested = set()
    assert gls.request_cancel("op-123") is True and told == ["op-123456"]
    told.clear()
    assert sorted(gls.request_cancel_all()) == ["op-999"] and told == ["op-999"]


def test_while_the_user_is_served_the_wait_pauses_and_its_clock_stops(world):
    world.policy.update(wait_timeout_s=0.3)

    async def go():
        gate = bg.BurstGate(owner_pid=os.getpid())
        world.live["why"] = "the user is speaking"
        task = asyncio.ensure_future(gate.checkpoint(op("a")))
        await asyncio.sleep(0.8)                                           # longer than the timeout, all paused
        paused = gate.snapshot()["waiting"][0]
        still = not task.done()
        world.live["why"] = ""
        freed = time.monotonic()
        gate.wake()                                                        # the voice went idle
        with pytest.raises(bg.BurstWaitEnded) as ended:
            await asyncio.wait_for(task, 3)
        gate.close()
        return paused, still, ended.value, time.monotonic() - freed
    paused, still, ended, after_freed = run(go())
    assert still and paused["paused"] is True and paused["why"].startswith("paused: the user is being served")
    # The 0.8 s paused were not counted: the whole 0.3 s of headroom-waiting came after.
    assert ended.reason == bg.DEFERRED_REASON and after_freed >= 0.25


def test_the_voice_wakes_a_waiter(world):
    from backend.core import voice_activity

    async def go():
        gate = bg.BurstGate(owner_pid=os.getpid())
        voice_activity.reset()
        world.live["why"] = "speaking"
        task = asyncio.ensure_future(gate.checkpoint(op("a")))
        await asyncio.sleep(0.1)
        voice_activity.note("speaking")                                    # the voice was busy
        grant()
        await asyncio.sleep(0.1)
        waiting = not task.done()
        world.live["why"] = ""
        voice_activity.note("idle")                                        # the voice's own change event
        await asyncio.wait_for(task, 2)
        gate.close()
        return waiting
    try:
        assert run(go()) is True
    finally:
        voice_activity.reset()


def test_the_whole_wait_is_bounded_even_while_paused(world):
    world.policy.update(wait_timeout_s=50, user_goal_wait_timeout_s=50, max_wall_wait_s=0.3)

    async def go():
        gate = bg.BurstGate(owner_pid=os.getpid())
        world.live["why"] = "a long conversation"
        with pytest.raises(bg.BurstWaitEnded) as ended:
            await asyncio.wait_for(gate.checkpoint(op("a")), 3)
        gate.close()
        return ended.value.reason
    assert run(go()) == bg.DEFERRED_REASON


def test_background_work_past_its_timeout_is_deferred_and_a_persons_goal_waits_longer_and_is_said(world, monkeypatch):
    world.policy.update(wait_timeout_s=0.2, user_goal_wait_timeout_s=0.6, max_wall_wait_s=5)
    from backend.core.ouroboros.battle_test import cockpit_attach
    said: List[str] = []
    monkeypatch.setattr(cockpit_attach, "publish_markup_global", lambda text, **kw: said.append(text) or True)

    async def go():
        gate = bg.BurstGate(owner_pid=os.getpid())
        grant("refused", reason="low headroom")
        began = time.monotonic()
        background = asyncio.ensure_future(gate.checkpoint(op("bg", "goal_discovery")))
        person = asyncio.ensure_future(gate.checkpoint(op("goal-of-a-person", "operator")))
        with pytest.raises(bg.BurstWaitEnded):
            await asyncio.wait_for(background, 3)
        background_took = time.monotonic() - began
        with pytest.raises(bg.BurstWaitEnded) as ended:
            await asyncio.wait_for(person, 3)
        person_took = time.monotonic() - began
        gate.close()
        return background_took, person_took, ended.value
    background_took, person_took, ended = run(go())
    assert background_took < 0.5 <= person_took and ended.reason == bg.DEFERRED_REASON
    assert len(said) == 1 and "your goal" in said[0] and "goal-of-a-person" in said[0] and "low headroom" in said[0]


def test_after_apply_a_timeout_goes_on_without_the_burst(world, caplog):
    world.policy.update(wait_timeout_s=0.2)

    async def go():
        gate = bg.BurstGate(owner_pid=os.getpid())
        grant("refused", reason="low headroom")
        with caplog.at_level("WARNING"):
            await asyncio.wait_for(gate.checkpoint(op("a"), bg.CONTINUE), 3)
        gate.close()
    run(go())
    assert any("verifying without the burst" in r.getMessage() for r in caplog.records)


def test_when_the_owning_kernel_ends_nothing_waits_any_more(world):
    kernel = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])

    async def go():
        gate = bg.BurstGate(owner_pid=kernel.pid)
        task = asyncio.ensure_future(gate.checkpoint(op("a")))
        await asyncio.sleep(0.2)
        waiting = not task.done()
        kernel.kill()
        await asyncio.wait_for(task, 3)
        later = await asyncio.wait_for(gate.checkpoint(op("b")), 1)
        gate.close()
        return waiting, gate.kernel_gone, later
    try:
        assert run(go()) == (True, True, None)
    finally:
        kernel.kill()
        kernel.wait()


def test_a_granted_operation_goes_on_but_waits_again_if_the_grant_lapses(world):
    async def go():
        gate = bg.BurstGate(owner_pid=os.getpid())
        grant()
        await asyncio.wait_for(gate.checkpoint(op("a")), 2)
        await asyncio.wait_for(gate.checkpoint(op("a")), 1)                # still granted: at once
        grant("none", reason="the grant's lease ran out")
        later = asyncio.ensure_future(gate.checkpoint(op("a"), bg.CONTINUE))
        await asyncio.sleep(0.15)
        waiting = not later.done()
        grant()
        await asyncio.wait_for(later, 2)
        gate.close()
        return waiting
    assert run(go()) is True


# ------------------------------------------------------------------ what the cockpit is told
def test_the_cockpit_is_told_who_waits_and_why_as_it_changes(world, monkeypatch):
    heard: List[int] = []
    stop = bg.on_change(lambda: heard.append(1))
    from backend.core.ouroboros.battle_test import cockpit_truth
    from backend.core.ouroboros.ui import truth_header

    async def go():
        monkeypatch.setattr(bg, "owner_pid", lambda env=None: os.getpid())
        gate = bg.get()
        grant("refused", reason="low headroom")
        task = asyncio.ensure_future(gate.checkpoint(op("a")))
        await asyncio.sleep(0.1)
        said = cockpit_truth.snapshot(environ={}, root=world.tmp)["memory"]
        line = truth_header.line({"memory": said})
        grant()
        await asyncio.wait_for(task, 2)
        return said, line, cockpit_truth.snapshot(environ={}, root=world.tmp)
    try:
        said, line, after = run(go())
    finally:
        stop()
    assert said["waiting"][0]["op_id"] == "a" and said["waiting"][0]["rank"] == "background work"
    assert line == "memory 1 waiting for memory (burst refused: low headroom)"
    assert after["memory"] == {"working": 1, "waiting": []}
    # Nobody waits: the memory field is left out, and the rest of the header still said.
    assert truth_header.line({"memory": after["memory"], "mode": "observe"}) == "mode OBSERVE"
    assert len(heard) >= 2


def test_without_a_gate_the_cockpit_is_told_nothing(world):
    from backend.core.ouroboros.battle_test import cockpit_truth
    assert "memory" not in cockpit_truth.snapshot(environ={}, root=world.tmp)


# ------------------------------------------------------------------ how the orchestrator ends an operation
class _Orch:
    def __init__(self) -> None:
        self.ledger: List[Any] = []

    async def _record_ledger(self, ctx, state, extra):
        self.ledger.append((state, extra))


def _ctx():
    from backend.core.ouroboros.governance.op_context import OperationContext, OperationPhase
    ctx = OperationContext.create(target_files=("a.py",), description="x")
    return ctx.advance(OperationPhase.ROUTE)


@pytest.mark.parametrize("ending,code,ledger", [
    (bg.BurstWaitEnded(bg.CANCELLED_REASON, "cancelled"), "user_cancelled", "FAILED"),
    (bg.BurstWaitEnded(bg.DEFERRED_REASON, "waited 300 s"), "deferred_headroom", "FAILED"),
])
def test_an_ended_wait_ends_the_operation_the_way_the_orchestrator_ends_one(monkeypatch, ending, code, ledger):
    from backend.core.ouroboros.governance.orchestrator import Orchestrator

    async def ends(ctx, mode="admit"):
        raise ending
    monkeypatch.setattr(bg, "checkpoint", ends)
    orch = _Orch()
    ended = run(Orchestrator._burst_checkpoint(orch, _ctx()))
    assert ended.phase.name == "CANCELLED" and ended.terminal_reason_code == code
    assert orch.ledger[0][0].name == ledger and orch.ledger[0][1]["reason"] == code


def test_a_wait_that_lets_it_go_and_a_gate_that_fails_both_go_on(monkeypatch):
    from backend.core.ouroboros.governance.orchestrator import Orchestrator

    async def goes(ctx, mode="admit"):
        return None

    async def broken(ctx, mode="admit"):
        raise RuntimeError("gate fault")
    monkeypatch.setattr(bg, "checkpoint", goes)
    assert run(Orchestrator._burst_checkpoint(_Orch(), _ctx())) is None
    monkeypatch.setattr(bg, "checkpoint", broken)
    assert run(Orchestrator._burst_checkpoint(_Orch(), _ctx())) is None


def test_every_entry_into_heavy_work_waits_and_after_apply_it_never_ends_the_operation():
    """Before generation and planning the wait may end the operation; before
    VERIFY (the change applied) it only waits. A heavy phase entered without
    the checkpoint, or VERIFY entered with an ending one, fails here."""
    from backend.core.ouroboros.governance import orchestrator
    from backend.core.ouroboros.governance.phase_runners import slice4b_runner
    source = inspect.getsource(orchestrator)
    for runner in ("ContextExpansionRunner(self, _serpent)", "PLANRunner(self, _serpent, advisory=_advisory)"):
        at = source.index(runner)
        assert "_burst_ended = await self._burst_checkpoint(ctx)" in source[at - 600:at], runner
    generate = source.index("# Wave 2 (5) Slice 5a/5b - GENERATERunner delegation gate.")
    assert "_burst_ended = await self._burst_checkpoint(ctx)" in source[generate - 300:generate]
    for module in (source, inspect.getsource(slice4b_runner)):
        verify = [m.start() for m in re.finditer(r"ctx = ctx\.advance\(OperationPhase\.VERIFY\)", module)]
        assert verify
        for at in verify:
            assert '_burst_checkpoint(ctx, "continue")' in module[at - 200:at]


# ------------------------------------------------------------------ while the machine swaps heavily
WHY = "this machine is swapping heavily"


@pytest.fixture
def machine(monkeypatch, tmp_path):
    """The memory verdict this O+V reads, published for real; ``say(why)`` holds new work, ``say("")`` does not."""
    from backend.core import sovereign_state as ss
    from backend.core.sovereign_observer import verdict
    s, where, seq = ss.settings(), tmp_path / "verdict" / "sovereign_state.json", [0]
    monkeypatch.setattr(ss, "path", lambda _s: where)
    monkeypatch.setattr(ss, "boot_session", lambda: "boot-x")
    monkeypatch.setattr(ss, "_here", {})

    def say(why: str, ttl_s: float = 60.0) -> None:
        seq[0] += 1
        held = [{"action": verdict.HOLD_NEW_WORK, "tier": 2, "why": why}] if why else []
        ss.publish(ss.SovereignState(1, ss.clock(), seq[0], os.getpid(), "boot-x", ss.now_ns(), int(ttl_s * 1e9),
                                     s.calm_tier, 0.0, None, 0.0, 9000.0, held), str(where))
    return say


def own() -> bg.BurstGate:
    """This test's gate; ``reset_for_tests`` closes it."""
    bg._GATE = bg.BurstGate(owner_pid=os.getpid())
    return bg._GATE


async def _ends(task: Any) -> bool:
    return await until(task.done)


def test_no_new_work_starts_while_the_machine_swaps_and_it_starts_when_that_ends(world, machine):
    async def main():
        machine(WHY)
        grant()
        task = asyncio.ensure_future(own().checkpoint(op("new")))
        assert await until(lambda: [w["why"] for w in bg._GATE.snapshot()["waiting"]] == [f"no new work starts: {WHY}"])
        await asyncio.sleep(0.05)
        assert not task.done()
        machine("")                                                        # only the verdict changed
        assert await _ends(task)
        task.result()
    run(main())


def test_a_hold_whose_writer_died_ends_with_its_lease(world, machine):
    async def main():
        machine(WHY, ttl_s=0.4)
        grant()
        task = asyncio.ensure_future(own().checkpoint(op("new")))
        await asyncio.sleep(0.1)
        assert not task.done() and await _ends(task)
    run(main())


def test_work_already_begun_goes_on_even_after_it_waited_for_a_person(world, machine):
    async def main():
        gate = own()
        machine("")
        grant()
        await gate.checkpoint(op("begun"))
        gate._held("begun", True)                                          # it made room while a person decided
        machine(WHY)
        await asyncio.wait_for(gate.checkpoint(op("begun")), 3)
        gate._phase_changed("begun", "COMPLETE")                           # over: the same name would be new work
        assert not gate._begun
    run(main())


def test_work_that_left_a_heavy_phase_but_has_not_ended_is_still_begun(world, machine):
    async def main():
        gate = own()
        machine("")
        grant()
        await gate.checkpoint(op("begun"))
        gate._phase_changed("begun", "GATE")
        assert gate._begun == {"begun"}
    run(main())


def test_an_applied_change_is_verified_while_the_machine_swaps(world, machine):
    async def main():
        machine(WHY)
        grant()
        await asyncio.wait_for(own().checkpoint(op("applied"), bg.CONTINUE), 3)
    run(main())


def test_a_hold_longer_than_the_wait_defers_the_work_and_says_why(world, machine):
    async def main():
        machine(WHY)
        grant()
        world.policy["wait_timeout_s"] = 0.2
        with pytest.raises(bg.BurstWaitEnded, match=WHY) as ended:
            await asyncio.wait_for(own().checkpoint(op("new")), 3)
        assert ended.value.reason == bg.DEFERRED_REASON
    run(main())


def test_a_verdict_that_cannot_be_read_holds_nothing(world, machine, monkeypatch):
    from backend.core import sovereign_state as ss

    def broken():
        raise RuntimeError("no")
    monkeypatch.setattr(ss, "held_work", broken)

    async def main():
        machine(WHY)
        grant()
        await asyncio.wait_for(own().checkpoint(op("new")), 3)
    run(main())


def test_the_hold_is_said_once_when_it_begins_and_once_when_it_ends(world, machine, caplog):
    def said() -> List[str]:
        return [r.getMessage() for r in caplog.records if "new work" in r.getMessage()]

    async def main():
        with caplog.at_level("INFO", logger=bg.logger.name):
            machine("")
            grant()
            await own().checkpoint(op("first"))
            for why, wanted in ((""  , 0), (WHY, 1), (WHY, 1), ("", 2), ("", 2)):
                await asyncio.sleep(0.15)
                machine(why)
                await asyncio.sleep(0.15)
                assert await until(lambda: len(said()) >= wanted) and len(said()) == wanted
        assert said() == [f"[BurstGate] no new work starts: {WHY}", "[BurstGate] new work may start again"]
    run(main())


def test_an_operation_keeps_its_place_through_its_heavy_phases_only(world, monkeypatch):
    gate = own()
    gate._admitted["a"] = bg.OTHER
    gate._phase_changed("a", "GENERATE")
    assert "a" in gate._admitted
    monkeypatch.setattr(ows, "working_phases", lambda: None)               # the policy does not hold
    gate._phase_changed("a", "GENERATE")
    assert "a" not in gate._admitted


@pytest.mark.parametrize("turns", range(5))
def test_work_cancelled_as_it_is_woken_does_not_go_on_waiting(world, machine, turns):
    async def main():
        gate = own()
        machine(WHY)
        grant()
        task = asyncio.ensure_future(gate.checkpoint(op("new")))
        assert await until(lambda: gate.snapshot()["waiting"] and WHY in gate.snapshot()["waiting"][0]["why"])
        await asyncio.sleep(0.1)
        gate._changed.set()
        for _ in range(turns):
            await asyncio.sleep(0)
        task.cancel()
        done, _ = await asyncio.wait([task], timeout=3)
        assert done and task.cancelled() and gate.snapshot()["waiting"] == []
    run(main())
