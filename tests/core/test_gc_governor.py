"""When Python's collector may stop a process: one governor for the kernel and O+V.

Capture 3 (2026-12-06): with only the kernel's boot heap frozen, the kernel
still took 16 full collections (19.6 s, worst 3.38 s) and O+V's engine, never
frozen, 103 (122.8 s, worst 6.29 s). ``gc_governor.settle`` (called at each
process's handoff) collects and freezes the boot heap, sets the thresholds, and
leaves full collections to quiet windows and seams, with the interpreter's own
kept as an emergency ceiling.
"""
from __future__ import annotations

import gc
import logging
import threading
import time
import weakref
from pathlib import Path

import pytest

from backend.core import gc_governor, power_leases

REPO = Path(__file__).resolve().parents[2]
SECTION = {"freeze_after_boot": True, "collect_before_freeze": 2, "young": [5000, 10],
           "quiet_full_after": 10, "emergency_full_after": 100, "quiet_for_s": 15,
           "seam_holders": ["ov_worktree_op"]}
S = gc_governor.parse(SECTION)
assert S is not None


def _with(**changes):
    return {**SECTION, **changes}


class _Leases:
    def __init__(self):
        self.busy, self.listeners = False, []

    def task_held(self):
        return self.busy

    def on_release(self, callback):
        self.listeners.append(callback)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    gc_governor.reset_for_tests()
    leases = _Leases()
    monkeypatch.setattr(gc_governor, "_lease_registry", lambda: leases)
    yield leases
    gc_governor.reset_for_tests()                         # thresholds back, nothing stays frozen, no thread


class _Node:
    pass


def _cycle():
    a, b = _Node(), _Node()
    a.other, b.other = b, a
    return weakref.ref(a)


class _Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def _governor(count, busy=lambda: False, s=S):
    clock, taken = _Clock(), []
    g = gc_governor.Governor(s, busy, clock=clock, collect=lambda gen: taken.append(gen) or 7,
                             count=lambda: (0, 0, count[0]))
    return g, clock, taken


# -- the policy ---------------------------------------------------------------------------------------

def test_the_section_is_read_as_written():
    assert S == gc_governor.Settings(True, 2, (5000, 10), 100, 10, 15.0, ("ov_worktree_op",))
    assert gc_governor.parse(_with(collect_before_freeze=-1, quiet_for_s=0, seam_holders=[])) == \
        gc_governor.Settings(True, -1, (5000, 10), 100, 10, 0.0, ())
    assert gc_governor.parse(_with(emergency_full_after=10)) is not None      # equal to quiet_full_after is allowed


@pytest.mark.parametrize("bad", [
    None, [], {}, {k: v for k, v in SECTION.items() if k != "young"},
    _with(freeze_after_boot="yes"), _with(freeze_after_boot=1),
    _with(collect_before_freeze=3), _with(collect_before_freeze=-2), _with(collect_before_freeze=True),
    _with(collect_before_freeze=1.0),
    _with(young=[5000]), _with(young=[5000, 10, 10]), _with(young=[0, 10]), _with(young=[5000, 0]),
    _with(young=[True, 10]), _with(young="5000,10"), _with(young=5000),
    _with(quiet_full_after=0), _with(quiet_full_after=True), _with(quiet_full_after=2.5),
    _with(emergency_full_after=9), _with(emergency_full_after="100"),
    _with(quiet_for_s=-1), _with(quiet_for_s=True), _with(quiet_for_s="15"), _with(quiet_for_s=None),
    _with(quiet_for_s=[15]), _with(quiet_for_s=float("nan")),
    _with(seam_holders="ov_worktree_op"), _with(seam_holders=[""]), _with(seam_holders=[3]),
    _with(seam_holders=None),
])
def test_a_malformed_section_is_refused(bad):
    assert gc_governor.parse(bad) is None


def test_the_shipped_policy_is_usable_and_takes_the_full_collection_at_the_handoff():
    s = gc_governor.settings()
    assert s is not None and s.freeze_after_boot and s.collect_before_freeze == 2
    assert s.emergency_full_after > s.quiet_full_after >= 1 and s.quiet_for_s > 0
    holders = power_leases.policy()["leases"]["holders"]
    assert s.seam_holders and all(holders[h]["kind"] == power_leases.TASK for h in s.seam_holders)


def test_an_unreadable_policy_is_no_settings(monkeypatch):
    from backend.core import policy_file

    def broken(name):
        raise OSError("no file")
    monkeypatch.setattr(policy_file, "section", broken)
    assert gc_governor.settings() is None


# -- when a full collection is asked for --------------------------------------------------------------------

def test_a_due_collection_is_asked_for_when_quiet_at_a_generation_one_collection():
    count = [10]
    g, _, taken = _governor(count)
    g("start", {"generation": 1})
    assert g._asks.empty()                                # the start of a collection asks for nothing
    g("stop", {"generation": 0})
    assert g._asks.empty()                                # a generation-0 collection does not ask
    g("stop", {"generation": 1})
    assert g._asks.get_nowait() == gc_governor.QUIET and taken == []     # asked for, not taken on the collector's side


@pytest.mark.parametrize("generation", [1, 2])
def test_nothing_is_asked_before_it_is_due(generation):
    g, _, _ = _governor([9])
    g("stop", {"generation": generation})
    assert g._asks.empty()


def test_one_ask_stands_until_it_is_served():
    count = [10]
    g, _, taken = _governor(count)
    for _ in range(5):
        g("stop", {"generation": 1})
    assert g._asks.qsize() == 1
    assert g.run_once(g._asks.get_nowait()) is True and taken == [2] and g.ran == {"quiet": 1, "seam": 0}
    g("stop", {"generation": 1})
    assert g._asks.qsize() == 1                           # served: the next one may be asked


def test_a_held_task_lease_shields_and_so_does_the_time_after_it():
    busy, count = [True], [50]
    g, clock, _ = _governor(count, lambda: busy[0])
    g("stop", {"generation": 1})
    assert g._asks.empty() and not g.quiet()
    busy[0] = False
    clock.now += 14.9
    g("stop", {"generation": 1})
    assert g._asks.empty()                                # 14.9 s after the lease was last seen: not yet
    clock.now += 0.1
    g("stop", {"generation": 1})
    assert g._asks.get_nowait() == gc_governor.QUIET      # 15.0 s: quiet


def test_busy_is_read_at_every_collection_not_only_when_one_is_due():
    busy, count = [True], [0]
    g, clock, _ = _governor(count, lambda: busy[0])
    g("stop", {"generation": 0})                          # seen busy at a generation-0 collection, nothing due
    busy[0], count[0] = False, 10
    clock.now += 5
    g("stop", {"generation": 1})
    assert g._asks.empty()                                # five seconds after it was seen: still shielded


def test_an_unreadable_lease_answer_is_busy():
    def broken():
        raise RuntimeError("registry gone")
    g, _, _ = _governor([10], broken)
    g("stop", {"generation": 1})
    assert g._asks.empty() and g.quiet() is False


@pytest.mark.parametrize("info", [{}, {"generation": None}, {"generation": "x"}, None])
def test_the_callback_raises_nothing_into_the_collector(info):
    g, _, _ = _governor([10])
    g("stop", info)
    g(None, info)


def test_a_quiet_ask_is_dropped_if_work_began_before_it_was_served():
    busy, count = [False], [10]
    g, _, taken = _governor(count, lambda: busy[0])
    g("stop", {"generation": 1})
    busy[0] = True
    assert g.run_once(g._asks.get_nowait()) is False and taken == [] and g.ran == {"quiet": 0, "seam": 0}


def test_an_ask_is_dropped_if_a_collection_already_happened():
    count = [10]
    g, _, taken = _governor(count)
    g("stop", {"generation": 1})
    count[0] = 0                                          # the interpreter, or another ask, got there first
    assert g.run_once(g._asks.get_nowait()) is False and taken == []
    assert g.seam("x") is False


# -- seams ----------------------------------------------------------------------------------------------

def test_a_seam_takes_a_due_collection_even_with_work_under_way():
    g, _, taken = _governor([10], lambda: True)
    assert g.seam("op_end") is True
    why = g._asks.get_nowait()
    assert why == "seam op_end" and g.run_once(why) is True
    assert taken == [2] and g.ran == {"quiet": 0, "seam": 1}


def test_a_seam_with_nothing_due_asks_for_nothing():
    g, _, _ = _governor([9])
    assert g.seam("op_end") is False and g._asks.empty()


def test_only_the_release_of_a_named_lease_is_a_seam():
    g, _, _ = _governor([10])
    g.lease_released(power_leases.Lease("active_turn", "", power_leases.TASK, "", False, 1.0, 0.0, 1.0))
    g.lease_released(object())
    assert g._asks.empty()
    g.lease_released(power_leases.Lease("ov_worktree_op", "op-1", power_leases.TASK, "", False, 1.0, 0.0, 1.0))
    assert g._asks.get_nowait() == "seam ov_worktree_op"


def test_the_module_seam_is_false_before_settle_and_asks_after(_fresh):
    assert gc_governor.seam("x") is False
    g = gc_governor.settle("test", gc_governor.parse(_with(quiet_full_after=1, emergency_full_after=1000)))
    assert g is gc_governor.governor() and _fresh.listeners == [g.lease_released]
    g._count = lambda: (0, 0, 5)
    assert gc_governor.seam("x") is True


# -- the thread -----------------------------------------------------------------------------------------

def test_the_thread_takes_what_is_asked_and_survives_a_failing_collection():
    count, taken, done = [10], [], threading.Event()

    def collect(gen):
        taken.append(gen)
        if len(taken) == 1:
            raise RuntimeError("first one fails")
        done.set()
        return 0
    g = gc_governor.Governor(S, lambda: False, collect=collect, count=lambda: (0, 0, count[0]))
    g.start()
    g.start()                                             # one thread
    try:
        assert g.seam("a") is True
        deadline = time.monotonic() + 10
        while len(taken) < 1 and time.monotonic() < deadline:
            time.sleep(0.01)
        while g._asked and time.monotonic() < deadline:
            time.sleep(0.01)
        assert g.seam("b") is True
        assert done.wait(10) and taken == [2, 2]
        assert sum(t.name == "gc-governor" for t in threading.enumerate()) == 1
    finally:
        g.close()
    assert not any(t.name == "gc-governor" for t in threading.enumerate())


# -- settle: the handoff --------------------------------------------------------------------------------

def test_settle_frees_the_boots_cycles_then_freezes_and_sets_the_thresholds(caplog):
    caplog.set_level(logging.INFO, logger=gc_governor.logger.name)
    ref = _cycle()
    gc.collect(0), gc.collect(1)                          # the cycle is now in the oldest generation
    old = _cycle()
    held = [old()]
    gc.collect(0), gc.collect(1)
    del held
    before = gc.get_threshold()
    g = gc_governor.settle("test", S)
    assert g is not None and old() is None                # an old-generation cycle is freed, not frozen
    assert gc.get_freeze_count() > 0 and gc.get_threshold() == (5000, 10, 100)
    assert g in gc.callbacks and "boot heap frozen" in caplog.text and "test: thresholds" in caplog.text
    gc_governor.reset_for_tests()
    assert gc.get_threshold() == before and gc.get_freeze_count() == 0 and g not in gc.callbacks


def test_a_young_collection_before_freezing_keeps_the_old_cycle():
    old = _cycle()
    held = [old()]
    gc.collect(0), gc.collect(1)
    del held
    gc_governor.settle("test", gc_governor.parse(_with(collect_before_freeze=1)))
    assert old() is not None                              # 1 does not reach it: it is frozen with the boot


def test_settle_happens_once(_fresh):
    first = gc_governor.settle("test", S)
    frozen = gc.get_freeze_count()
    assert gc_governor.settle("test", gc_governor.parse(_with(young=[9, 9]))) is first
    assert gc.get_threshold() == (5000, 10, 100) and gc.get_freeze_count() == frozen
    assert gc.callbacks.count(first) == 1 and len(_fresh.listeners) == 1


def test_no_policy_changes_nothing_and_says_so_once(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger=gc_governor.logger.name)
    monkeypatch.setattr(gc_governor, "settings", lambda: None)
    before, callbacks = gc.get_threshold(), list(gc.callbacks)
    assert gc_governor.settle("kernel") is None and gc_governor.settle("kernel") is None
    assert gc.get_threshold() == before and gc.get_freeze_count() == 0 and gc.callbacks == callbacks
    assert caplog.text.count("left as it is") == 1


def test_freezing_switched_off_still_governs(caplog):
    caplog.set_level(logging.INFO, logger=gc_governor.logger.name)
    g = gc_governor.settle("test", gc_governor.parse(_with(freeze_after_boot=False)))
    assert g is not None and gc.get_freeze_count() == 0 and gc.get_threshold() == (5000, 10, 100)
    assert "not frozen" in caplog.text


def test_a_failure_while_arming_is_said_and_raises_nothing(monkeypatch, caplog):
    def broken():
        raise RuntimeError("no registry")
    monkeypatch.setattr(gc_governor, "_lease_registry", broken)
    before = gc.get_threshold()
    assert gc_governor.settle("ov", S) is None
    assert "ov: not armed: RuntimeError" in caplog.text and gc.get_threshold() == before


# -- the real collector -----------------------------------------------------------------------------------

def _full_collections():
    return gc.get_stats()[2]["collections"]


def _churn(rounds):
    for _ in range(rounds):
        junk = [_Node() for _ in range(40)]
        for node in junk:
            node.other = junk
        del junk


def test_the_interpreter_takes_no_full_collection_while_work_is_under_way(_fresh):
    _fresh.busy = True
    g = gc_governor.settle("test", gc_governor.parse(_with(young=[50, 2], quiet_full_after=2,
                                                           emergency_full_after=100000, quiet_for_s=0)))
    before = _full_collections()
    _churn(400)
    assert gc.get_count()[2] >= 2                         # due many times over
    assert _full_collections() == before and g.ran == {"quiet": 0, "seam": 0}


def test_a_due_collection_is_taken_once_the_process_is_quiet(_fresh):
    g = gc_governor.settle("test", gc_governor.parse(_with(young=[50, 2], quiet_full_after=2,
                                                           emergency_full_after=100000, quiet_for_s=0)))
    before = _full_collections()
    deadline = time.monotonic() + 20
    while g.ran["quiet"] == 0 and time.monotonic() < deadline:
        _churn(20)
        time.sleep(0.005)
    assert g.ran["quiet"] >= 1 and _full_collections() > before


def test_past_the_ceiling_the_interpreter_collects_whatever_is_going_on(_fresh):
    _fresh.busy = True
    g = gc_governor.settle("test", gc_governor.parse(_with(young=[50, 2], quiet_full_after=2,
                                                           emergency_full_after=4, quiet_for_s=0)))
    before = _full_collections()
    held = []
    deadline = time.monotonic() + 20
    while _full_collections() == before and time.monotonic() < deadline:
        held.extend(_Node() for _ in range(2000))         # survivors: the interpreter's own rule needs growth
    assert _full_collections() > before and g.ran == {"quiet": 0, "seam": 0}


# -- the lease registry's side ----------------------------------------------------------------------------

def _registry():
    found = power_leases.policy()
    return power_leases.Registry(policy_reader=lambda: found, assertions=power_leases.Assertions(real=False))


def test_a_task_lease_is_held_and_an_idle_one_is_not():
    registry = _registry()
    registry._policy = registry._policy_reader()
    assert registry.task_held() is False
    idle = registry.acquire("ov_resident")
    assert idle.kind == power_leases.IDLE and registry.task_held() is False
    task = registry.acquire("active_turn")
    assert registry.task_held() is True
    registry.release(task)
    assert registry.task_held() is False


def test_release_tells_each_listener_once_and_a_failing_one_breaks_nothing():
    registry = _registry()
    registry._policy = registry._policy_reader()
    told = []

    def broken(lease):
        raise RuntimeError("listener")
    registry.on_release(broken)
    registry.on_release(told.append)
    task = registry.acquire("ov_worktree_op", "op-1")
    registry.release(task)
    registry.release(task)                                # a second release is nothing
    assert told == [task] and task.ended == "released"


def test_an_expired_lease_is_not_a_release():
    registry = _registry()
    registry._policy = registry._policy_reader()
    told = []
    registry.on_release(told.append)
    task = registry.acquire("ov_worktree_op", "op-1", ttl_s=0.01)
    registry._expire(task.expires + 1)
    assert task.ended == "expired" and told == [] and registry.task_held() is False


# -- the two handoffs -------------------------------------------------------------------------------------

def test_the_kernels_handoff_settles_the_kernel(monkeypatch):
    from backend.core import memory_budget_broker
    asked = []
    monkeypatch.setattr(gc_governor, "settle", lambda role: asked.append(role))
    memory_budget_broker.memory_authority_at_runtime()
    assert asked == ["kernel"]


def test_the_engines_handoff_settles_the_engine_and_a_failure_is_said(monkeypatch, caplog):
    from backend.core.ouroboros.battle_test import harness
    asked = []
    monkeypatch.setattr(gc_governor, "settle", lambda role: asked.append(role))
    harness._settle_collector()
    assert asked == ["ov"]

    def broken(role):
        raise RuntimeError("no collector")
    monkeypatch.setattr(gc_governor, "settle", broken)
    harness._settle_collector()
    assert "ov: not settled" in caplog.text


def test_the_engine_settles_right_after_its_boot_and_nowhere_else():
    text = (REPO / "backend/core/ouroboros/battle_test/harness.py").read_text()
    assert text.count("_settle_collector()") == 2         # its definition and one call
    assert text.count("await self._boot_then_settle()") == 1 and text.count("self._run_boot_phase_region()") == 1
    assert not (REPO / "backend/core/gc_settle.py").exists()


class _Harness:
    def __init__(self, outcome):
        self.outcome, self.aborted = outcome, 0

    async def _run_boot_phase_region(self):
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome

    async def _abort_awakening_on_fatal_boot_error(self):
        self.aborted += 1


@pytest.mark.parametrize("outcome, settled, refused", [(False, ["ov"], False), (None, ["ov"], False),
                                                        (True, [], True)])
def test_the_engine_settles_only_when_its_boot_went_on(monkeypatch, outcome, settled, refused):
    import asyncio
    from backend.core.ouroboros.battle_test import harness
    asked = []
    monkeypatch.setattr(gc_governor, "settle", lambda role: asked.append(role))
    fake = _Harness(outcome)
    assert asyncio.run(harness.BattleTestHarness._boot_then_settle(fake)) is refused
    assert asked == settled and fake.aborted == 0


def test_a_boot_that_fails_aborts_the_ceremony_settles_nothing_and_raises(monkeypatch):
    import asyncio
    from backend.core.ouroboros.battle_test import harness
    asked = []
    monkeypatch.setattr(gc_governor, "settle", lambda role: asked.append(role))
    fake = _Harness(ValueError("boot"))
    with pytest.raises(ValueError, match="boot"):
        asyncio.run(harness.BattleTestHarness._boot_then_settle(fake))
    assert asked == [] and fake.aborted == 1
