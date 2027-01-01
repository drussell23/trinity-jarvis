"""O+V is admitted when it can be: the memory authority says what changed, the sibling waits for it.

Live 2026-11-30: in all three sessions the O+V JARVIS starts never started.
08:28:22 and 14:04:54 -- "the memory authority refused 1500 MB ... asked again
when pressure eases": the authority was still in its boot phase
(BOOT_OPTIONAL admits no BACKGROUND work) and moved to RUNTIME_INTERACTIVE 39
s and 13 s later. The sibling's one ask raced that move, and "asked again"
never happened: it waited on the authority's pressure observers, which
nothing ever called (``notify_pressure_observers`` had no caller), and on
the 08:25 run the tier never changed at all. 18:54:42 -- Low Power Mode, a
flat no.

So: the authority publishes what admission is decided by (a phase move, a
grant returned, the pressure tier, forwarded from its quantizer's own
monitor); a refused sibling is DEFERRED and asks again on that word, after a
policy backoff; what it asks for is measured; and Low Power Mode is a
policy tier (sensing only by default), not a flat no.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
import types
from typing import Any, Dict, List

import pytest

from backend.core import memory_budget_broker as mbb
from backend.core import ov_sibling as ovs
from backend.core import policy_file
from backend.core.memory_types import BudgetPriority, PressureTier, StartupPhase
from backend.core.ouroboros.cli import thin_client
from tests.core.test_memory_authority import quantizer, vm  # noqa: F401 -- the real quantizer, a 16 GB Mac
from tests.core.test_ov_sibling import POLICY, Broker, sleeper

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


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# ------------------------------------------------------------------ the authority says what changed
def test_a_phase_move_is_told_to_every_admission_observer_and_a_non_move_is_not(quantizer, tmp_path):
    told: List[str] = []

    async def go():
        broker = mbb.MemoryBudgetBroker(quantizer, 1, lease_file=tmp_path / "l.json")

        async def heard(why):
            told.append(why)
        broker.register_admission_observer(heard)
        broker.register_admission_observer(heard)                         # once, however often registered
        broker.set_phase(StartupPhase.BOOT_OPTIONAL)
        broker.set_phase(StartupPhase.BOOT_OPTIONAL)                       # no move: nothing told
        await asyncio.sleep(0.05)
        broker.unregister_admission_observer(heard)
        broker.unregister_admission_observer(heard)                        # already gone: no error
        broker.set_phase(StartupPhase.RUNTIME_INTERACTIVE)
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert told == ["the phase moved from BOOT_CRITICAL to BOOT_OPTIONAL"]


def test_a_grant_returned_is_told_and_an_unknown_lease_is_not(quantizer, tmp_path):
    told: List[str] = []

    async def go():
        broker = mbb.MemoryBudgetBroker(quantizer, 1, lease_file=tmp_path / "l.json")
        broker.set_phase(StartupPhase.RUNTIME_INTERACTIVE)

        async def heard(why):
            told.append(why)
        grant = await broker.request("model", 10 * MB, BudgetPriority.BACKGROUND, StartupPhase.BACKGROUND)
        broker.register_admission_observer(heard)
        await grant.rollback("not needed")
        broker._remove_lease("no-such-lease")
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert told == ["a grant was returned"]


def test_with_no_running_loop_nobody_is_told_and_nothing_raises(quantizer, tmp_path):
    broker = mbb.MemoryBudgetBroker(quantizer, 1, lease_file=tmp_path / "l.json")

    async def heard(why):
        raise AssertionError("told without a loop")
    broker.register_admission_observer(heard)
    broker.set_phase(StartupPhase.BOOT_OPTIONAL)                           # outside any loop


def test_a_slow_or_failing_observer_never_keeps_the_others_from_hearing(quantizer, tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("JARVIS_OBSERVER_TIMEOUT_S", "0.05")
    told: List[str] = []

    async def go():
        broker = mbb.MemoryBudgetBroker(quantizer, 1, lease_file=tmp_path / "l.json")

        async def slow(why):
            await asyncio.sleep(5)

        async def broken(why):
            raise RuntimeError("observer bug")

        async def heard(why):
            told.append(why)
        for observer in (slow, broken, heard):
            broker.register_admission_observer(observer)
        broker.set_phase(StartupPhase.BOOT_OPTIONAL)
        assert len(broker._admission_tasks) == 3                            # held while they run (never collected)
        await asyncio.sleep(0.2)
        assert not broker._admission_tasks                                  # every telling ended
    asyncio.run(go())
    assert told == ["the phase moved from BOOT_CRITICAL to BOOT_OPTIONAL"]
    said = " ".join(r.getMessage() for r in caplog.records)
    assert "timed out" in said and "raised exception" in said


@pytest.mark.parametrize("raw,expected", [("0.5", 0.5), ("0", 2.0), ("-1", 2.0), ("soon", 2.0), (None, 2.0)])
def test_how_long_an_observer_may_take(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv("JARVIS_OBSERVER_TIMEOUT_S", raising=False)
    else:
        monkeypatch.setenv("JARVIS_OBSERVER_TIMEOUT_S", raw)
    assert mbb._observer_timeout_s() == expected


def test_the_quantizers_tier_changes_reach_the_pressure_and_admission_observers(quantizer, tmp_path):
    """Every pressure observer registered and none was ever called: the
    quantizer's own monitor saw each change and nobody passed it on."""
    from backend.core.memory_quantizer import MemoryTier
    pressure: List[Any] = []
    admission: List[str] = []

    async def go():
        broker = mbb.MemoryBudgetBroker(quantizer, 1, lease_file=tmp_path / "l.json")

        async def tier(tier, snapshot):
            pressure.append((tier, snapshot is not None))

        async def heard(why):
            admission.append(why)
        broker.register_pressure_observer(tier)
        broker.register_admission_observer(heard)
        assert broker.forward_pressure()
        await quantizer._handle_tier_change(MemoryTier.ELEVATED, MemoryTier.OPTIMAL)
        await quantizer._handle_tier_change(MemoryTier.OPTIMAL, MemoryTier.CRITICAL)
        await asyncio.sleep(0.05)
    asyncio.run(go())
    assert pressure == [(PressureTier.OPTIMAL, True), (PressureTier.CRITICAL, True)]
    assert admission == ["memory pressure moved from elevated to optimal",
                         "memory pressure moved from optimal to critical"]


def test_a_quantizer_that_cannot_report_changes_forwards_nothing(tmp_path):
    silent = types.SimpleNamespace()
    assert mbb.MemoryBudgetBroker(silent, 1, lease_file=tmp_path / "l.json").forward_pressure() is False

    def refuses(callback):
        raise RuntimeError("no")
    broken = types.SimpleNamespace(register_tier_change_callback=refuses)
    assert mbb.MemoryBudgetBroker(broken, 1, lease_file=tmp_path / "m.json").forward_pressure() is False


def test_the_authority_forwards_its_quantizers_changes_from_the_start(quantizer, monkeypatch):
    monkeypatch.setattr(mbb, "_broker_instance", None)
    from backend.core import boot_epoch
    monkeypatch.setattr(boot_epoch, "get_epoch", lambda: 3)
    before = len(quantizer.tier_change_callbacks)
    asyncio.run(mbb.start_memory_authority(quantizer))
    assert len(quantizer.tier_change_callbacks) == before + 1


# ------------------------------------------------------------------ the sibling waits for that word
def test_the_live_case_refused_in_the_boots_phase_started_when_the_phase_moves(quantizer, world, started,
                                                                                monkeypatch, tmp_path):
    """2026-11-30 08:28:22, end to end on the real authority."""
    async def go():
        broker = mbb.MemoryBudgetBroker(quantizer, 1, lease_file=tmp_path / "l.json")
        broker.set_phase(StartupPhase.BOOT_OPTIONAL)
        world["broker"] = broker
        sibling = ovs.OvSibling(spawner=started)
        first = await sibling.bring_up()
        broker.set_phase(StartupPhase.RUNTIME_INTERACTIVE)                # 39 s later, live
        for _ in range(50):
            await asyncio.sleep(0.02)
            if sibling.status.state == ovs.STARTING:
                break
        status = sibling.status
        await sibling.stop()
        return first, status
    first, status = asyncio.run(go())
    assert first.state == ovs.DEFERRED and "not allowed in phase BOOT_OPTIONAL" in first.detail
    assert status.state == ovs.STARTING and len(started.procs) == 1         # type: ignore[attr-defined]


def test_asked_again_only_after_the_backoff_and_once_however_often_it_is_told(world, started, monkeypatch):
    world["policy"]["retry"] = {"first_s": 0.2, "backoff": 2.0, "max_s": 1.0}
    world["broker"] = Broker(grants=False)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        world["broker"].grants = True
        await sibling.on_admission("a grant was returned")
        pending = sibling._retry
        await sibling.on_admission("the phase moved")                     # one ask pending: not two
        assert sibling._retry is pending
        await asyncio.sleep(0.05)
        early = sibling.status.state
        await asyncio.sleep(0.3)
        late = sibling.status.state
        await sibling.stop()
        return early, late
    early, late = asyncio.run(go())
    assert (early, late) == (ovs.DEFERRED, ovs.STARTING)
    assert len(world["broker"].asked) == 2                                 # the first ask, and one more


@pytest.mark.parametrize("refusals,since,expected", [
    (0, 0.0, 0.0),                     # never refused: no wait
    (1, 0.0, 5.0),                     # first_s
    (2, 0.0, 10.0),                    # times backoff
    (3, 0.0, 20.0),
    (9, 0.0, 60.0),                    # capped at max_s
    (2, 4.0, 6.0),                     # time since the refusal is counted
    (1, 9.0, 0.0),                     # already waited out
])
def test_the_backoff_after_refusals_in_a_row(world, refusals, since, expected):
    world["policy"]["retry"] = {"first_s": 5, "backoff": 2.0, "max_s": 60}
    clock = Clock()
    sibling = ovs.OvSibling(clock=clock)
    sibling._refusals, sibling._refused_at = refusals, clock.now
    clock.now += since
    assert sibling.retry_wait(ovs.policy()) == pytest.approx(expected)


def test_an_admission_change_is_ignored_unless_it_is_waiting_for_one(world, started):
    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.on_admission("phase")                                # not refused: nothing to ask
        assert sibling._retry is None
        world["broker"] = Broker(grants=False)
        await sibling.bring_up()
        world["policy"]["start"] = False
        await sibling.on_admission("phase")                                # switched off
        assert sibling._retry is None
        world["policy"]["start"] = True
        sibling._spared, sibling._spared_kind = "the Mac is running hot", "hot"
        await sibling.on_admission("phase")                                # power says stop
        assert sibling._retry is None
        world["policy"] = None
        await sibling.on_admission("phase")                                # no policy: nothing
        assert sibling._retry is None and sibling.status.state == ovs.DEFERRED
    asyncio.run(go())


def test_a_start_after_refusals_forgets_them(world, started):
    async def go():
        world["broker"] = Broker(grants=False)
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.bring_up()
        refused = sibling._refusals
        world["broker"].grants = True
        await sibling.bring_up()
        kept = sibling._refusals
        await sibling.stop()
        return refused, kept
    assert asyncio.run(go()) == (2, 0)


def test_a_refused_ask_that_fails_to_retry_is_not_raised(world, started, monkeypatch, caplog):
    world["broker"] = Broker(grants=False)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()

        async def broken():
            raise RuntimeError("bring-up bug")
        monkeypatch.setattr(sibling, "bring_up", broken)
        await sibling.on_admission("phase")
        await asyncio.sleep(0.05)
        return sibling._retry
    task = asyncio.run(go())
    assert task.done() and task.exception() is None


def test_a_stop_cancels_an_ask_still_waiting(world, started):
    world["policy"]["retry"] = {"first_s": 30, "backoff": 2.0, "max_s": 60}
    world["broker"] = Broker(grants=False)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.on_admission("phase")
        waiting = sibling._retry
        await sibling.stop()
        await asyncio.sleep(0)
        return waiting, sibling._retry
    waiting, after = asyncio.run(go())
    assert waiting.cancelled() and after is None


def test_easing_pressure_brings_a_deferred_one_back_too(world, started):
    world["broker"] = Broker(grants=False)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        world["broker"].grants = True
        await sibling.on_pressure(PressureTier.OPTIMAL)
        state = sibling.status.state
        await sibling.stop()
        return state
    assert asyncio.run(go()) == ovs.STARTING


# ------------------------------------------------------------------ what it asks for is measured
def test_what_it_asks_for_is_the_quantile_of_what_it_was_measured_to_hold():
    found = {"quantile": 0.95, "headroom": 1.25, "memory_mb": 1500}
    measured = [100 * MB] * 19 + [1000 * MB]                               # one burst among idle readings
    assert ovs.wanted_bytes(found, measured, 2000 * MB) == (int(100 * MB * 1.25),
                                                             "the 95% of 20 measurement(s) with headroom")
    assert ovs.wanted_bytes({**found, "quantile": 1.0}, measured, None)[0] == int(1000 * MB * 1.25)
    assert ovs.wanted_bytes(found, [], 800 * MB) == (int(800 * MB * 1.25), "its last run's peak with headroom")
    assert ovs.wanted_bytes(found, [], None) == (1500 * MB, "the policy's first-run estimate")
    assert ovs.wanted_bytes(found, [300 * MB], None)[0] == int(300 * MB * 1.25)


def test_each_measurement_is_kept_bounded_beside_the_runs_peak(tmp_path):
    path = tmp_path / "f.json"
    for value in (5, 7, 9, 3):
        ovs.keep_peak(9, path, sample=value, keep=3)
    assert ovs.samples(path) == [7, 9, 3] and ovs.last_peak(path) == 9
    ovs.keep_peak(9, path, sample=0, keep=3)                               # not a size: not kept
    ovs.keep_peak(9, path, sample=4)                                       # nothing to keep
    assert ovs.samples(path) == [7, 9, 3]
    path.write_text(json.dumps({"peak_bytes": 4, "samples": [1, "x", True, -2, 6]}))
    assert ovs.samples(path) == [1, 6]
    path.write_text("[1, 2]")
    assert ovs.samples(path) == [] and ovs.last_peak(path) is None
    path.write_text(json.dumps({"samples": "many"}))
    assert ovs.samples(path) == []


def test_measuring_keeps_the_runs_peak_and_every_reading(world, started, monkeypatch, tmp_path):
    readings = iter([400 * MB, 900 * MB, 700 * MB])
    monkeypatch.setattr(ovs, "tree_rss", lambda pid: next(readings))

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        for _ in range(3):
            await sibling.measure()
        await sibling._stop(ovs.policy())
    asyncio.run(go())
    assert ovs.samples() == [400 * MB, 900 * MB, 700 * MB] and ovs.last_peak() == 900 * MB


def test_a_start_asks_for_what_was_measured(world, started, tmp_path):
    for value in (200, 220, 260):
        ovs.keep_peak(260 * MB, sample=value * MB, keep=8)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        status = await sibling.bring_up()
        await sibling.stop()
        return status
    status = asyncio.run(go())
    asked = world["broker"].asked[0][1]
    assert asked == int(260 * MB * 1.25) and "measurement(s) with headroom" in status.detail


# ------------------------------------------------------------------ power is a policy tier
@pytest.mark.parametrize("spared,kind,mode", [
    ("", "", ovs.FULL),
    ("Low Power Mode is on", "low_power_mode", ovs.OBSERVE),
    ("the battery is at 5%", "low_battery", ovs.STOP),
    ("the Mac is running hot", "hot", ovs.FULL),
    ("something new", "", ovs.STOP),                                     # a reason of no known kind: spared fully
])
def test_how_it_may_run_is_what_the_policy_says_for_that_kind(world, spared, kind, mode):
    world["policy"]["power"] = {"low_power_mode": "observe", "low_battery": "stop", "hot": "full"}
    sibling = ovs.OvSibling()
    sibling._spared, sibling._spared_kind = spared, kind
    assert sibling.power_mode(ovs.policy()) == mode


@pytest.mark.parametrize("power", [
    {"low_power_mode": "sometimes", "low_battery": "stop", "hot": "stop"},
    {"low_battery": "stop", "hot": "stop"},
])
def test_a_power_policy_that_does_not_hold_is_no_policy(world, power):
    world["policy"]["power"] = power
    assert ovs.policy() is None


@pytest.mark.parametrize("retry", [{"first_s": -1, "backoff": 2, "max_s": 5}, {"first_s": 1, "backoff": 0.5, "max_s": 5},
                                   {"first_s": 6, "backoff": 2, "max_s": 5}, {"first_s": 1, "backoff": 2}])
def test_a_retry_policy_that_does_not_hold_is_no_policy(world, retry):
    world["policy"]["retry"] = retry
    assert ovs.policy() is None


@pytest.mark.parametrize("footprint", [{"headroom": 1.25, "quantile": 0, "samples": 4},
                                       {"headroom": 1.25, "quantile": 1.5, "samples": 4},
                                       {"headroom": 1.25, "quantile": 0.9, "samples": 0},
                                       {"headroom": 1.25, "quantile": 0.9, "samples": True},
                                       {"headroom": 1.25, "quantile": 0.9, "samples": 2.5}])
def test_a_footprint_policy_that_does_not_hold_is_no_policy(world, footprint):
    world["policy"]["footprint"] = footprint
    assert ovs.policy() is None


def test_in_low_power_mode_it_starts_sensing_only(world, monkeypatch):
    world["policy"]["power"]["low_power_mode"] = "observe"
    seen: List[Dict[str, Any]] = []
    spawn = sleeper(seen)

    async def go():
        sibling = ovs.OvSibling(spawner=spawn)
        await sibling.on_power("Low Power Mode is on", kind="low_power_mode")
        status = await sibling.bring_up()
        await sibling.stop()
        return status
    try:
        status = asyncio.run(go())
    finally:
        for proc in spawn.procs:                                           # type: ignore[attr-defined]
            proc.kill() if proc.poll() is None else None
            proc.wait()
    assert status.state == ovs.STARTING and "sentinel dormant while the Mac is spared (Low Power Mode is on)" \
        in status.detail
    assert seen[0]["env"]["JARVIS_SENTINEL_MODE_ENABLED"] == "false"


def test_entering_and_leaving_low_power_mode_restarts_it_in_the_posture_that_fits(world, monkeypatch):
    world["policy"]["power"]["low_power_mode"] = "observe"
    seen: List[Dict[str, Any]] = []
    spawn = sleeper(seen)

    async def go():
        sibling = ovs.OvSibling(spawner=spawn)
        await sibling.bring_up()                                          # armed
        await sibling.on_power("Low Power Mode is on", kind="low_power_mode")
        sensing = sibling.status
        await sibling.on_power("Low Power Mode is on", kind="low_power_mode")   # no change: no restart
        await sibling.on_power("", kind="")
        armed = sibling.status
        await sibling.stop()
        return sensing, armed
    try:
        sensing, armed = asyncio.run(go())
    finally:
        for proc in spawn.procs:                                           # type: ignore[attr-defined]
            proc.kill() if proc.poll() is None else None
            proc.wait()
    assert [s["env"]["JARVIS_SENTINEL_MODE_ENABLED"] for s in seen] == ["true", "false", "true"]
    assert "dormant while the Mac is spared" in sensing.detail and "sentinel armed" in armed.detail
    assert [p.poll() is not None for p in spawn.procs] == [True, True, True]   # type: ignore[attr-defined]


def test_a_kind_its_posture_already_fits_is_not_restarted(world, started):
    world["policy"]["power"]["hot"] = "full"

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.on_power("the Mac is running hot", kind="hot")
        state = sibling.status.state
        await sibling.stop()
        return state
    assert asyncio.run(go()) == ovs.STARTING and len(started.procs) == 1   # type: ignore[attr-defined]


def test_the_shipped_policy_answers_low_power_mode_with_sensing(world):
    import yaml
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
    world["policy"] = yaml.safe_load(path.read_text())["ov_sibling"]
    found = ovs.policy()
    assert found["power"] == {"low_power_mode": "observe", "low_battery": "stop", "hot": "stop"}
    assert found["retry"]["first_s"] > 0 and found["quantile"] == 0.95 and found["samples"] >= 1


def test_the_power_authority_says_which_kind_of_spare(monkeypatch):
    from backend.core import power_leases as pl
    from backend.core import power_source as ps
    found = {"thermal": {"yield_at_states": ("serious",)},
             "on_battery": {"yield_on_low_power_mode": True, "min_battery_pct": 10}}
    assert pl.constraint(found, ps.PowerReading(ps.AC, None, None, False, "serious"))[0] == pl.HOT
    assert pl.constraint(found, ps.PowerReading(ps.AC, None, None, True, "nominal")) == (pl.LOW_POWER_MODE,
                                                                                         "Low Power Mode is on")
    assert pl.constraint(found, ps.PowerReading(ps.BATTERY, 8, False, False, "nominal"))[0] == pl.LOW_BATTERY
    assert pl.constraint(found, ps.PowerReading(ps.AC, 8, True, False, "nominal")) == ("", "")
    assert pl.safety(found, ps.PowerReading(ps.AC, None, None, True, "nominal")) == "Low Power Mode is on"


def test_an_ask_that_finds_it_no_longer_waiting_does_nothing(world, started):
    """A retry scheduled while deferred, and meanwhile it was yielded (its
    cooldown governs now): the retry does not start it behind the cooldown."""
    world["policy"]["retry"] = {"first_s": 0.1, "backoff": 2.0, "max_s": 1.0}
    world["broker"] = Broker(grants=False)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        world["broker"].grants = True
        await sibling.on_admission("phase")
        await sibling._set(ovs.YIELDED, "stopped for pressure meanwhile")
        await asyncio.sleep(0.25)
        return sibling.status.state
    assert asyncio.run(go()) == ovs.YIELDED and len(world["broker"].asked) == 1


def test_the_same_power_word_again_asks_nothing_again(world, started):
    world["broker"] = Broker(grants=False)

    async def go():
        sibling = ovs.OvSibling(spawner=started)
        await sibling.bring_up()
        await sibling.on_power("", kind="")                                # nothing changed: not asked again
        await sibling.on_power("", kind="")
        return len(world["broker"].asked)
    assert asyncio.run(go()) == 1
