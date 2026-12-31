"""core.lease_watch: a lease that stopped reading, and the moments no lease may hold (F2).

Adversarial: a long hold that keeps reading (said once, never cut), one that
stopped (said, then revoked; its next use raises), a revoke beside a reader
that is fine, the screens sleeping and waking, memory pressure rising and
falling, Tier 0, a malformed policy (warn only), the watch ending with the
registry, a cancel landing as the watch is woken, and the two readers whose
reads are a lease's use (JARVIS's display, the main display).
"""
from __future__ import annotations

import ast
import asyncio
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import lease_watch as lw
from backend.core import leases as lm
from backend.core import command_cancel
from tests.core.test_leases import World as _World
from tests.core.test_leases import run, stopped_within

FAST = {"long_hold_warn_s": 0.12, "no_progress_warn_s": 0.1, "no_progress_revoke_s": 0.25}


class World(_World):
    """A registry that looks: the only kind that is watched."""

    def __init__(self, linger: Any = 60.0, sight: bool = True) -> None:
        super().__init__(linger=linger)
        self.leases = lm.Leases("Test", start=self.start, stop=self.stop, linger_s=self.linger_s,
                                failed=lambda r: r.failed, sight=sight)


@pytest.fixture
def policy(monkeypatch):
    """The leases section each test declares; memory is fine; every K6 note kept."""
    declared: Dict[str, Any] = {"watch": dict(FAST),
                                "preempt": {"pressure_level": "critical", "pressure_check_s": 0.02},
                                "registries": {"Test": {"display_sleep": True, "tier0": False}}}
    monkeypatch.setattr(lw, "_section", lambda: declared)
    memory = {"rank": 0}
    monkeypatch.setattr(lw, "memory_rank", lambda: memory["rank"])
    notes: List[BaseException] = []
    from backend.core import recurring_failure
    monkeypatch.setattr(recurring_failure, "note", lambda exc, site: notes.append(exc) or 0.0)
    lw.reset_for_tests()
    yield types.SimpleNamespace(declared=declared, memory=memory, notes=notes)
    lw.reset_for_tests()


def kinds(notes: List[BaseException]) -> List[str]:
    return [type(n).__name__ for n in notes]


async def reading(lease: Any, for_s: float, every_s: float = 0.02) -> None:
    end = asyncio.get_running_loop().time() + for_s
    while asyncio.get_running_loop().time() < end:
        lease.touch()
        await asyncio.sleep(every_s)


# ------------------------------------------------------------------ holds that last

def test_a_long_hold_that_keeps_reading_is_said_once_and_never_cut_off(policy):
    async def go():
        w = World(linger=60.0)
        lease = await w.leases.acquire("a")
        await reading(lease, 0.6)
        held = (lease.revoked, dict(w.leases.readers()), list(w.stops))
        await w.leases.stop_all()
        return held
    revoked, readers, stops = run(go())
    assert revoked is None and readers == {"a": 1} and stops == []
    assert kinds(policy.notes) == ["LeaseHeldLong"]                     # once, though it held for 5 bounds
    assert "still reading" in str(policy.notes[0]) and "Task" in str(policy.notes[0])   # names the holder


def test_a_hold_that_stopped_reading_is_said_then_revoked_and_its_next_use_raises(policy):
    policy.declared["watch"]["long_hold_warn_s"] = 30.0               # only the no-progress bounds here

    async def go():
        w = World(linger=60.0)
        lease = await w.leases.acquire("a")
        await asyncio.sleep(0.15)
        warned = kinds(policy.notes)
        await asyncio.sleep(0.25)
        with pytest.raises(lm.LeaseRevokedError):
            lease.touch()
        with pytest.raises(lm.LeaseRevokedError):
            w.leases.touch("a")                                        # the task's own use, by key
        readers = dict(w.leases.readers())                             # let go: lingering, no reader
        await w.leases.stop_all()
        return warned, readers, lease
    warned, readers, lease = run(go())
    assert warned == ["LeaseIdle"]
    assert readers == {"a": 0} and lease.released and "not read" in lease.revoked
    assert kinds(policy.notes) == ["LeaseIdle", "LeaseRevokedError"]


def test_a_revoke_lets_one_reader_go_and_the_reader_still_reading_keeps_the_resource(policy):
    async def go():
        w = World(linger=60.0)

        async def idle():
            lease = await w.leases.acquire("a")
            await asyncio.sleep(0.4)
            return lease

        async def busy():
            lease = await w.leases.acquire("a")
            await reading(lease, 0.5)
            return lease, dict(w.leases.readers())                    # before its task ends (and lets go)
        idle_lease, (busy_lease, readers) = await asyncio.gather(idle(), busy())
        found = (readers, idle_lease.revoked, busy_lease.revoked, len(w.starts), list(w.stops))
        await w.leases.stop_all()
        return found
    readers, idle_why, busy_why, starts, stops = run(go())
    assert readers == {"a": 1} and idle_why and busy_why is None
    assert starts == 1 and stops == []


def test_a_task_whose_lease_was_revoked_gets_a_fresh_one_by_asking_again(policy):
    async def go():
        w = World(linger=60.0)
        first = await w.leases.acquire("a")
        await asyncio.sleep(0.35)
        again = await w.leases.acquire("a")
        again.touch()
        found = (first.revoked is not None, again is not first, again.revoked, dict(w.leases.readers()))
        await w.leases.stop_all()
        return found
    assert run(go()) == (True, True, None, {"a": 1})


@pytest.mark.parametrize("watch", [
    {"long_hold_warn_s": 0.12, "no_progress_warn_s": 0.1},                                  # no revoke bound
    {"long_hold_warn_s": 0.12, "no_progress_warn_s": 0.1, "no_progress_revoke_s": 0.1},     # not past the warn
    {"long_hold_warn_s": 0.12, "no_progress_warn_s": 0.1, "no_progress_revoke_s": True},
    {"long_hold_warn_s": 0.12, "no_progress_warn_s": 0.1, "no_progress_revoke_s": "soon"},
    {"long_hold_warn_s": 0.12, "no_progress_warn_s": 0.1, "no_progress_revoke_s": -1},
])
def test_a_malformed_revoke_bound_is_said_once_and_nothing_is_revoked(policy, caplog, watch):
    policy.declared["watch"] = watch

    async def go():
        w = World(linger=60.0)
        lease = await w.leases.acquire("a")
        await asyncio.sleep(0.4)
        found = (lease.revoked, dict(w.leases.readers()))
        await w.leases.stop_all()
        return found
    assert run(go()) == (None, {"a": 1})
    assert "LeaseRevokedError" not in kinds(policy.notes) and "LeaseIdle" in kinds(policy.notes)
    said = [r for r in caplog.records if "no lease is revoked" in r.getMessage()]
    assert len(said) == 1


def test_no_watch_section_watches_nothing_and_says_so_once(policy, caplog):
    policy.declared.clear()

    async def go():
        w = World(linger=60.0)
        lease = await w.leases.acquire("a")
        await asyncio.sleep(0.1)
        task = w.leases.watch._task
        await asyncio.sleep(0.05)
        found = (lease.revoked, task is None or task.done())
        await w.leases.stop_all()
        return found
    assert run(go()) == (None, True)                               # nothing to watch: the watch ended
    assert policy.notes == []
    assert len([r for r in caplog.records if "watch.no_progress_revoke_s" in r.getMessage()]) == 1


# ------------------------------------------------------------------ preemption

async def _lingering_and_held(w: World) -> Any:
    async with w.leases.hold("lingering"):
        pass
    return await w.leases.acquire("held")


def test_the_screens_sleeping_stop_everything_now_and_refuse_new_leases_until_they_wake(policy):
    async def go():
        w = World(linger=60.0)
        held = await _lingering_and_held(w)
        lw.screens(True)
        await asyncio.sleep(0.05)
        stopped = sorted(r.key for r in w.stops)
        with pytest.raises(lm.LeaseRevokedError):
            held.touch()
        with pytest.raises(lm.LeaseRevokedError, match="display_sleep"):
            await w.leases.acquire("held")
        lw.screens(False)
        fresh = await w.leases.acquire("held")
        found = (stopped, fresh.resource is not held.resource, len(w.starts))
        await w.leases.stop_all()
        return found
    stopped, fresh, starts = run(go())
    assert stopped == ["held", "lingering"] and fresh and starts == 3      # a fresh stream after the wake


def test_a_tier0_registry_is_never_preempted(policy):
    policy.declared["registries"]["Test"] = {"display_sleep": True, "tier0": True}
    policy.memory["rank"] = 3

    async def go():
        w = World(linger=60.0)
        held = await _lingering_and_held(w)
        lw.screens(True)
        await asyncio.sleep(0.1)
        held.touch()
        again = await w.leases.acquire("other")
        found = (list(w.stops), again.revoked)
        await w.leases.stop_all()
        return found
    assert run(go()) == ([], None)


@pytest.mark.parametrize("rule", [{"display_sleep": False, "tier0": False}, None])
def test_a_registry_not_stopped_by_display_sleep_ignores_it(policy, rule):
    if rule is None:
        del policy.declared["registries"]["Test"]                   # not declared: not preempted by sleep
    else:
        policy.declared["registries"]["Test"] = rule

    async def go():
        w = World(linger=60.0)
        held = await _lingering_and_held(w)
        lw.screens(True)
        await asyncio.sleep(0.05)
        held.touch()
        found = list(w.stops)
        await w.leases.stop_all()
        return found
    assert run(go()) == []


def test_memory_pressure_preempts_then_lets_leases_be_taken_again_when_it_falls(policy):
    async def go():
        w = World(linger=60.0)
        held = await _lingering_and_held(w)
        policy.memory["rank"] = 3                                      # critical
        await asyncio.sleep(0.1)
        stopped = sorted(r.key for r in w.stops)
        with pytest.raises(lm.LeaseRevokedError, match="memory_pressure"):
            await w.leases.acquire("held")
        with pytest.raises(lm.LeaseRevokedError):
            held.touch()
        policy.memory["rank"] = 2                                      # high: below the policy's level
        await asyncio.sleep(0.1)                                       # read again though nothing is held
        fresh = await w.leases.acquire("held")
        found = (stopped, fresh.revoked, len(w.starts))
        await w.leases.stop_all()
        return found
    assert run(go()) == (["held", "lingering"], None, 3)


def test_a_look_of_a_running_command_finishes_under_memory_pressure_and_goes_with_it(policy):
    async def go():
        w = World(linger=60.0)
        background = await w.leases.acquire("shared")
        asked, over = asyncio.Event(), asyncio.Event()

        async def turn():
            with command_cancel.cancel_scope("the-question"):
                lease = await w.leases.acquire("shared")
                asked.set()
                await over.wait()
                lease.touch()                                          # its next look: not cut off
                await w.leases.acquire("shared")                       # asked each turn, still its own
            await asyncio.sleep(0.1)                                   # the command ended; its task lives on
            return lease.revoked
        task = asyncio.create_task(turn())
        await asked.wait()
        policy.memory["rank"] = 3
        await asyncio.sleep(0.1)
        during = (background.revoked, list(w.stops))
        over.set()
        after = await task
        stopped = [r.key for r in w.stops]
        await w.leases.stop_all()
        return during, after, stopped
    (background, while_asked), after, stopped = run(go())
    assert "memory_pressure" in background and while_asked == []         # background sight went first
    assert "memory_pressure" in after and stopped == ["shared"]


def test_the_screens_sleeping_spare_no_look_even_one_spared_by_memory_pressure(policy):
    async def go():
        w = World(linger=60.0)
        with command_cancel.cancel_scope("the-question"):
            lease = await w.leases.acquire("a")
            policy.memory["rank"] = 3
            await asyncio.sleep(0.1)
            spared = lease.revoked
            lw.screens(True)
            await asyncio.sleep(0.05)
        found = (spared, lease.revoked)
        await w.leases.stop_all()
        return found
    spared, slept = run(go())
    assert spared is None and "display_sleep" in slept


def test_a_running_commands_stream_that_was_starting_as_memory_ran_short_is_kept(policy):
    async def go():
        w = World(linger=60.0)
        await w.leases.acquire("held")
        gate = w.start_gate["slow"] = asyncio.Event()

        async def turn():
            with command_cancel.cancel_scope("the-question"):
                return (await w.leases.acquire("slow")).revoked
        task = asyncio.create_task(turn())
        await asyncio.sleep(0.02)
        policy.memory["rank"] = 3
        await asyncio.sleep(0.1)
        gate.set()
        found = await task
        await w.leases.stop_all()
        return found
    assert run(go()) is None


def test_stopped_under_pressure_a_registry_is_not_refused_for_ever(policy):
    """"Stop looking" ends the watch that would have seen the pressure fall."""
    async def go():
        w = World(linger=60.0)
        await w.leases.acquire("a")
        policy.memory["rank"] = 3
        await asyncio.sleep(0.1)
        with pytest.raises(lm.LeaseRevokedError):
            await w.leases.acquire("b")
        await w.leases.stop_all()
        await asyncio.sleep(0)
        policy.memory["rank"] = 0
        found = (await w.leases.acquire("a")).revoked
        await w.leases.stop_all()
        return found
    assert run(go()) is None


@pytest.mark.parametrize("take", ["take", "acquire"])
def test_a_registry_that_does_not_look_is_never_watched(policy, take):
    """A worker pool's lease is held for a session and never read."""
    policy.memory["rank"] = 3

    async def go():
        w = World(linger=60.0, sight=False)
        lease = await getattr(w.leases, take)("pool")
        lw.screens(True)
        await asyncio.sleep(0.4)                                       # past every bound
        lease.touch()
        other = await w.leases.take("other")
        found = (lease.revoked, other.revoked, list(w.stops), w.leases.watch._task, w.leases.watch in lw._WATCHES)
        await w.leases.stop_all()
        return found
    assert run(go()) == (None, None, [], None, False)
    assert policy.notes == []


def test_an_owners_lease_on_what_looks_is_watched_too(policy):
    async def go():
        w = World(linger=60.0)
        lease = await w.leases.take("a")
        await asyncio.sleep(0.4)
        found = lease.revoked
        await w.leases.stop_all()
        return found
    assert "not read" in run(go())


def test_a_holder_that_said_it_rests_is_not_one_that_stopped(policy):
    async def go():
        w = World(linger=60.0)
        lease = await w.leases.acquire("a")
        lease.rest()
        await asyncio.sleep(0.4)
        resting = (lease.revoked, kinds(policy.notes))
        lease.touch()                                                  # reading again: watched again
        await asyncio.sleep(0.4)
        found = (resting, lease.revoked)
        await w.leases.stop_all()
        return found
    (revoked, said), after = run(go())
    assert revoked is None and said == ["LeaseHeldLong"] and "not read" in after


def test_a_resting_lease_neither_spins_the_watch_nor_ends_it(policy, monkeypatch):
    del policy.declared["preempt"]                                     # only the lease's own bounds wake it
    turns, check = [], lw.LeaseWatch.check
    monkeypatch.setattr(lw.LeaseWatch, "check", lambda self, now: turns.append(now) or check(self, now))

    async def go():
        w = World(linger=60.0)
        lease = await w.leases.acquire("a")
        lease.rest()
        await asyncio.sleep(0.5)
        seen, resting = len(turns), lease.revoked
        lease.touch()
        await asyncio.sleep(0.5)
        found = (seen, resting, lease.revoked)
        await w.leases.stop_all()
        return found
    seen, resting, after = run(go())
    assert 1 <= seen <= 10 and resting is None and "not read" in after


def test_a_stream_held_before_the_question_is_the_questions_once_it_reads_it(policy):
    async def go():
        w = World(linger=60.0)
        lease = await w.leases.acquire("a")
        with command_cancel.cancel_scope("the-question"):
            lease.touch()
            policy.memory["rank"] = 3
            await asyncio.sleep(0.1)
            during = lease.revoked
        await asyncio.sleep(0.1)
        found = (during, lease.revoked)
        await w.leases.stop_all()
        return found
    during, after = run(go())
    assert during is None and "memory_pressure" in after


def test_pressure_below_the_level_preempts_nothing_and_an_unreadable_probe_neither(policy):
    async def go():
        w = World(linger=60.0)
        held = await _lingering_and_held(w)
        for rank in (2, None):
            policy.memory["rank"] = rank
            await asyncio.sleep(0.06)
        held.touch()
        found = list(w.stops)
        await w.leases.stop_all()
        return found
    assert run(go()) == []


@pytest.mark.parametrize("preempt", [{"pressure_level": "dire", "pressure_check_s": 0.02},
                                     {"pressure_level": "critical", "pressure_check_s": 0},
                                     {}])
def test_a_malformed_pressure_rule_preempts_nothing_and_is_said_once(policy, caplog, preempt):
    policy.declared["preempt"] = preempt
    policy.memory["rank"] = 3

    async def go():
        w = World(linger=60.0)
        held = await _lingering_and_held(w)
        await asyncio.sleep(0.1)
        held.touch()
        found = list(w.stops)
        await w.leases.stop_all()
        return found
    assert run(go()) == []
    said = [r.getMessage() for r in caplog.records if "memory pressure preempts no lease" in r.getMessage()]
    assert said and len(said) == len(set(said))                       # each malformed key once


def test_nothing_reads_memory_while_nothing_is_leased(policy, monkeypatch):
    reads: List[int] = []
    monkeypatch.setattr(lw, "memory_rank", lambda: reads.append(1) or 0)

    async def go():
        w = World(linger=0.0)
        w.stopped = asyncio.Event()
        async with w.leases.hold("a"):
            await asyncio.sleep(0.05)
        await stopped_within(w)
        await asyncio.sleep(0.05)
        before = len(reads)
        await asyncio.sleep(0.1)
        return before, len(reads), w.leases.watch._task.done()
    before, after, done = run(go())
    assert before >= 1 and after == before and done


def test_the_desktops_sleep_and_wake_events_reach_every_registry(policy, monkeypatch):
    from backend.core import desktop_watch as dw
    subscribed: List[Any] = []
    fake = types.SimpleNamespace(live=True, state=types.SimpleNamespace(screens_asleep=True),
                                 subscribe=lambda cb: subscribed.append(cb) or (lambda: subscribed.remove(cb)))
    monkeypatch.setattr(dw, "get_desktop_watch", lambda: fake)

    async def go():
        w = World(linger=60.0)
        with pytest.raises(lm.LeaseRevokedError):                     # asleep already when first watched
            async with w.leases.hold("a"):
                await w.leases.acquire("a")
        subscribed[0](types.SimpleNamespace(kind=dw.SCREENS_WOKE))
        lease = await w.leases.acquire("b")
        subscribed[0](types.SimpleNamespace(kind=dw.APP_ACTIVATED))   # other events: nothing
        lease.touch()
        subscribed[0](types.SimpleNamespace(kind=dw.SCREENS_SLEPT))
        await asyncio.sleep(0.02)
        revoked = lease.revoked
        subscribed[0](types.SimpleNamespace(kind=dw.APP_ACTIVATED))   # no wake while asleep
        with pytest.raises(lm.LeaseRevokedError):
            await w.leases.acquire("c")
        other = World(linger=60.0)
        other.leases.name = "Test"
        subscribed[0](types.SimpleNamespace(kind=dw.SCREENS_WOKE))
        await other.leases.acquire("d")                                # a second registry's watch
        await w.leases.stop_all()
        await other.leases.stop_all()
        return revoked, len(subscribed)
    revoked, subscriptions = run(go())
    assert revoked and "display_sleep" in revoked and subscriptions == 1     # one subscription per process


# ------------------------------------------------------------------ the watch's own life

def test_the_watch_ends_with_stop_all_and_with_reset(policy):
    async def go():
        w = World(linger=60.0)
        await w.leases.acquire("a")
        first = w.leases.watch._task
        await w.leases.stop_all()
        await asyncio.sleep(0)
        await w.leases.acquire("b")
        second = w.leases.watch._task
        w.leases.reset_for_tests()
        await asyncio.sleep(0)
        return first.done(), second.done(), w.leases.watch.live
    assert run(go()) == (True, True, set())


def test_stop_all_ends_the_watch_at_once(policy):
    async def go():
        w = World(linger=60.0)
        await w.leases.acquire("a")
        watching = w.leases.watch._task
        await w.leases.stop_all()
        await asyncio.sleep(0)
        return watching.done(), w.leases.watch.live
    assert run(go()) == (True, set())


def test_reset_forgets_why_a_registry_was_preempted(policy):
    async def go():
        w = World(linger=60.0)
        await w.leases.acquire("a")
        lw.screens(True)
        w.leases.reset_for_tests()
        lease = await w.leases.acquire("a")                            # not refused
        found = lease.revoked
        await w.leases.stop_all()
        return found
    assert run(go()) is None


def test_a_watch_that_ended_starts_again_with_the_next_lease(policy):
    del policy.declared["preempt"]                                    # only lease bounds wake it

    async def go():
        w = World(linger=0.0)
        w.stopped = asyncio.Event()
        async with w.leases.holding("a") as lease:
            lease.touch()
        await stopped_within(w)
        await asyncio.sleep(0.02)
        ended = w.leases.watch._task.done()
        idle = await w.leases.acquire("b")
        await asyncio.sleep(0.35)
        found = (ended, idle.revoked is not None)
        await w.leases.stop_all()
        return found
    assert run(go()) == (True, True)


def test_a_lease_taken_while_the_watch_sleeps_far_off_wakes_it(policy):
    del policy.declared["preempt"]
    policy.declared["watch"] = {"long_hold_warn_s": 30.0, "no_progress_warn_s": 20.0, "no_progress_revoke_s": 30.0}

    async def go():
        w = World(linger=60.0)
        await w.leases.acquire("a")                                    # the watch sleeps ~20 s
        await asyncio.sleep(0.02)
        policy.declared["watch"] = dict(FAST)
        idle = await w.leases.acquire("b")                             # must wake it to see the new bounds
        await asyncio.sleep(0.4)
        found = idle.revoked is not None
        await w.leases.stop_all()
        return found
    assert run(go()) is True


def test_an_idle_lease_is_revoked_with_no_pressure_rule_waking_the_watch(policy):
    del policy.declared["preempt"]
    policy.declared["watch"]["long_hold_warn_s"] = 30.0

    async def go():
        w = World(linger=60.0)
        lease = await w.leases.acquire("a")
        await asyncio.sleep(0.4)
        found = lease.revoked
        await w.leases.stop_all()
        return found
    assert run(go()) is not None


def test_a_lease_read_again_after_its_idle_warning_is_warned_again_when_it_idles_again(policy):
    policy.declared["watch"] = {"long_hold_warn_s": 30.0, "no_progress_warn_s": 0.08, "no_progress_revoke_s": 5.0}

    async def go():
        w = World(linger=60.0)
        lease = await w.leases.acquire("a")
        await asyncio.sleep(0.15)
        lease.touch()
        await asyncio.sleep(0.15)
        await w.leases.stop_all()
    run(go())
    assert kinds(policy.notes) == ["LeaseIdle", "LeaseIdle"]


def test_asking_for_the_lease_again_is_using_it(policy):
    policy.declared["watch"]["long_hold_warn_s"] = 30.0

    async def go():
        w = World(linger=60.0)
        first = await w.leases.acquire("a")
        for _ in range(12):
            await asyncio.sleep(0.04)
            assert await w.leases.acquire("a") is first
        found = (first.revoked, kinds(policy.notes))
        await w.leases.stop_all()
        return found
    assert run(go()) == (None, [])


def test_a_released_lease_is_never_revoked_after_it_let_go(policy):
    async def go():
        w = World(linger=60.0)
        other = await w.leases.acquire("a")

        async def second():
            lease = await w.leases.acquire("a")
            lease.release()
            lease._revoke("late")                                     # e.g. a release from another thread
            return lease
        late = await asyncio.ensure_future(second())
        found = (late.revoked, dict(w.leases.readers()), other.revoked)
        await w.leases.stop_all()
        return found
    assert run(go()) == (None, {"a": 1}, None)


def test_a_lease_whose_start_ran_as_the_preemption_came_is_revoked_and_its_stream_stops(policy):
    async def go():
        w = World(linger=60.0)
        w.stopped = asyncio.Event()
        await w.leases.acquire("warm")                                 # the watch is running
        w.start_gate["slow"] = asyncio.Event()
        taking = asyncio.ensure_future(w.leases.acquire("slow"))
        await asyncio.sleep(0.02)
        lw.screens(True)                                               # preempted while "slow" starts
        w.start_gate["slow"].set()
        lease = await taking
        with pytest.raises(lm.LeaseRevokedError):
            lease.touch()
        async def slow_stopped():
            while not any(r.key == "slow" for r in w.stops):
                await asyncio.sleep(0.01)
        await asyncio.wait_for(slow_stopped(), 2.0)                    # stopped now, not after its 60 s linger
        return lease.revoked
    assert "display_sleep" in run(go())


def test_a_watch_turn_that_fails_is_said_and_the_watch_goes_on(policy, monkeypatch):
    def broken():
        raise OSError("probe failed")
    monkeypatch.setattr(lw, "memory_rank", broken)
    policy.declared["watch"]["long_hold_warn_s"] = 30.0

    async def go():
        w = World(linger=60.0)
        lease = await w.leases.acquire("a")
        await asyncio.sleep(0.4)
        found = lease.revoked
        await w.leases.stop_all()
        return found
    assert run(go()) is not None                                      # the watch outlived its failing turns
    assert "OSError" in kinds(policy.notes)


def test_pressure_is_read_at_its_pace_however_often_the_watch_wakes(policy, monkeypatch):
    policy.declared["preempt"]["pressure_check_s"] = 30.0
    reads: List[int] = []
    monkeypatch.setattr(lw, "memory_rank", lambda: reads.append(1) or 0)

    async def go():
        w = World(linger=60.0)
        await w.leases.acquire("a")
        await asyncio.sleep(0.05)                                      # the first reading
        first = len(reads)
        await w.leases.watch._check_pressure()
        await w.leases.watch._check_pressure()
        found = (first, len(reads))
        await w.leases.stop_all()
        return found
    assert run(go()) == (1, 1)


def test_an_unreadable_memory_probe_is_no_fault_and_keeps_a_preemption(policy):
    async def go():
        w = World(linger=60.0)
        await _lingering_and_held(w)
        policy.memory["rank"] = 3
        await asyncio.sleep(0.08)
        policy.memory["rank"] = None                                    # the probe cannot say
        await asyncio.sleep(0.08)
        with pytest.raises(lm.LeaseRevokedError):
            await w.leases.acquire("held")
        await w.leases.stop_all()
    run(go())
    assert [k for k in kinds(policy.notes) if k not in ("LeaseIdle", "LeaseHeldLong", "LeaseRevokedError")] == []


def test_an_undeclared_registry_is_not_tier0_so_memory_pressure_preempts_it(policy):
    del policy.declared["registries"]["Test"]
    policy.memory["rank"] = 3

    async def go():
        w = World(linger=60.0)
        held = await w.leases.acquire("a")
        await asyncio.sleep(0.1)
        found = held.revoked
        await w.leases.stop_all()
        return found
    assert "memory_pressure" in run(go())


@pytest.mark.parametrize("flag", ["yes", 1])
def test_a_rule_flag_that_is_not_a_boolean_is_false(policy, caplog, flag):
    policy.declared["registries"]["Test"] = {"display_sleep": flag, "tier0": flag}
    policy.memory["rank"] = 3                                          # tier0 taken as false: preempted

    async def go():
        w = World(linger=60.0)
        held = await w.leases.acquire("a")
        await asyncio.sleep(0.1)
        found = held.revoked
        await w.leases.stop_all()
        return found
    assert "memory_pressure" in run(go())
    assert lw.registry_rule("Test") == lw.Rule(False, False)
    assert len([r for r in caplog.records if "registries.Test.tier0" in r.getMessage()]) == 1


def test_a_cancel_landing_as_the_watch_is_woken_ends_it():
    """``wait_for`` could swallow this cancel; the watch then outlived its loop."""
    async def go():
        event = asyncio.Event()
        waiting = asyncio.ensure_future(lw._wait(event, 30.0))
        await asyncio.sleep(0)
        event.set()
        waiting.cancel()
        await asyncio.wait({waiting}, timeout=2.0)
        return waiting.cancelled()
    assert run(go()) is True


def test_a_reading_lease_that_releases_twice_or_after_revoke_is_harmless(policy):
    async def go():
        w = World(linger=60.0)
        lease = await w.leases.acquire("a")
        await asyncio.sleep(0.35)                                     # revoked
        lease.release()
        lease.release()
        found = dict(w.leases.readers())
        await w.leases.stop_all()
        return found
    assert run(go()) == {"a": 0}


def test_no_fixed_sleep_in_the_lease_code():
    """Every wait is a bound the policy gave or a deadline computed from one."""
    for name in ("lease_watch.py", "leases.py"):
        tree = ast.parse((Path(lm.__file__).parent / name).read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and getattr(node.func, "attr", "") in ("sleep", "wait_for", "wait"):
                assert not any(isinstance(a, ast.Constant) and isinstance(a.value, (int, float))
                               for a in list(node.args) + [k.value for k in node.keywords]), (name, node.lineno)


# ------------------------------------------------------------------ the host's pressure never reaches a test

def _host_at_critical(monkeypatch) -> None:
    """The gate's raw probe answering CRITICAL, as a loaded test machine would."""
    from backend.core.ouroboros.governance import memory_pressure_gate as mpg
    gate = mpg.get_default_gate()
    monkeypatch.setattr(gate, "probe", lambda: types.SimpleNamespace(ok=True, free_pct=0.0, source="test"))
    monkeypatch.setattr(gate, "level_for_free_pct", lambda free_pct: mpg.PressureLevel.CRITICAL)


def test_the_real_reader_does_read_the_gate(monkeypatch):
    from backend.core.ouroboros.governance import memory_pressure_gate as mpg
    _host_at_critical(monkeypatch)
    assert lw.memory_rank.real() == mpg._LEVEL_RANK[mpg.PressureLevel.CRITICAL]
    assert lw.memory_rank() == mpg._LEVEL_RANK[mpg.PressureLevel.OK]          # what a test sees


def test_a_host_at_critical_never_preempts_a_test_that_did_not_ask(monkeypatch):
    """The shipped policy (critical, every 5 s) and a plain ghost-display
    read: the host's CRITICAL reading does not reach it."""
    from backend.core import ghost_geometry, ghost_sight
    _host_at_critical(monkeypatch)
    ghost = ghost_geometry.GhostGeometry(display_id=31, name="G", frame=(0, 0, 4, 4), visible=(0, 0, 4, 4),
                                         scale=1.0)

    class Pipe:
        def __init__(self, display_id):
            self.failure, self.failure_terminal = None, False
            self.latest_frame = types.SimpleNamespace(timestamp=1.0, frame_number=1, width=4, height=4)

        async def start(self):
            pass

        async def stop(self):
            pass
    monkeypatch.setattr(ghost_sight, "_pipeline_for", Pipe)
    monkeypatch.setattr(ghost_sight, "_bounds", lambda: ghost_sight._Bounds(first_frame_s=1.0, first_pause_s=0.01,
                                                                         linger_s=60.0))
    ghost_sight.reset_for_tests()

    async def go():
        async with ghost_sight.watching(ghost) as eyes:
            await asyncio.sleep(0.1)                                   # the watch reads pressure first thing
            mark = eyes.mark()
            reasons = set(ghost_sight._LEASES.watch.reasons)
        await ghost_sight.stop_all()
        return mark, reasons
    try:
        mark, reasons = run(go())
        assert mark is not None and mark[1] == 1 and reasons == set()
    finally:
        ghost_sight.reset_for_tests()
