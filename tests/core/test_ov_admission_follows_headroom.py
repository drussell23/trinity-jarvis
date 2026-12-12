"""A deferred O+V is offered memory when memory frees, and a cockpit waits for the kernel's O+V.

Live session 2026-12-02: at 19:01:13 the memory authority refused O+V's
1500 MB ("Insufficient headroom") and nothing asked again for 23 minutes,
while free memory rose to 42 %. The authority announced only a phase move, a
returned grant or a pressure-TIER change, and memory freed within one tier
is none of those. Then `ov`, finding no O+V answering, booted its own outside
the authority (about 860 MB on a Mac already at 87 %).

So: a refusal on the machine's state is remembered, each of the memory
monitor's own samples checks whether it would now be admitted (with the
policy's margin, so a requester is not woken to be refused again), and the
kernel says what its O+V is in a record a cockpit reads -- a cockpit waits
for a kernel that means to run O+V, and never starts a second one.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
import types
from typing import Any, Dict, List

import pytest

from backend.core import memory_budget_broker as mbb
from backend.core import memory_quantizer as mq
from backend.core import ov_work_state as ows
from backend.core import policy_file
from backend.core.memory_types import BudgetPriority, StartupPhase, ThrashState
from backend.core.ouroboros.cli import thin_client
from tests.core.test_memory_authority import GB, quantizer, vm  # noqa: F401 -- the real quantizer, a 16 GB Mac

MB = 1024 * 1024


@pytest.fixture
def margin(monkeypatch):
    held = {"memory_authority": {"headroom_wake_margin": 0.10}}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda n, *a, **k: json.loads(json.dumps(held[n])) if n in held else real(n, *a, **k))
    return held


def _broker(quantizer, tmp_path):
    b = mbb.MemoryBudgetBroker(quantizer, 1, lease_file=tmp_path / "leases.json")
    b.set_phase(StartupPhase.RUNTIME_INTERACTIVE)
    return b


async def _refused(broker, wanted, priority=BudgetPriority.BACKGROUND):
    with pytest.raises(mbb.BudgetDeniedError):
        await broker.request("ov_sibling", wanted, priority, broker.current_phase)


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0.01)


def _free(monkeypatch, gb):
    monkeypatch.setattr(mq.psutil, "virtual_memory",
                        lambda: vm(free=gb * GB, inactive=0, available=gb * GB))


# ------------------------------------------------------------------ the authority offers freed memory
def test_the_live_case_memory_freed_within_one_tier_is_offered_to_the_refused(quantizer, tmp_path,
                                                                              monkeypatch, margin):
    told: List[str] = []

    async def go():
        _free(monkeypatch, 1)
        broker = _broker(quantizer, tmp_path)

        async def heard(why):
            told.append(why)
        broker.register_admission_observer(heard)
        assert broker.forward_pressure()
        await _refused(broker, 1500 * MB)
        told.clear()
        _free(monkeypatch, 4)                              # freed; the tier is not asked
        await quantizer._tell_sample(object())
        await _settle()
    asyncio.run(go())
    assert len(told) == 1 and "1500 MB background request" in told[0]


def test_headroom_that_only_touches_the_request_does_not_wake_it(quantizer, tmp_path, monkeypatch, margin):
    told: List[str] = []

    async def go():
        _free(monkeypatch, 1)
        broker = _broker(quantizer, tmp_path)

        async def heard(why):
            told.append(why)
        broker.register_admission_observer(heard)
        await _refused(broker, 1500 * MB)
        told.clear()
        _free(monkeypatch, 4)
        headroom = broker.effective_headroom(await quantizer.snapshot())
        # Ask for just under what is free now: covered, but not with the margin.
        broker._waiting.clear()
        await _refused(broker, headroom + 1)
        told.clear()
        broker._waiting[BudgetPriority.BACKGROUND] = int(headroom / 1.05)
        broker.headroom_sample()
        await _settle()
        assert told == []
        broker._waiting[BudgetPriority.BACKGROUND] = int(headroom / 1.2)
        broker.headroom_sample()
        await _settle()
    asyncio.run(go())
    assert len(told) == 1


def test_nobody_waiting_takes_no_measurement(quantizer, tmp_path, monkeypatch, margin):
    calls: List[int] = []

    async def go():
        broker = _broker(quantizer, tmp_path)
        real = quantizer.snapshot

        async def counted(*a, **k):
            calls.append(1)
            return await real(*a, **k)
        monkeypatch.setattr(quantizer, "snapshot", counted)
        broker.headroom_sample()
        await _settle()
    asyncio.run(go())
    assert calls == []


def test_one_announcement_per_refusal_and_a_new_refusal_is_remembered_afresh(quantizer, tmp_path,
                                                                             monkeypatch, margin):
    told: List[str] = []

    async def go():
        _free(monkeypatch, 1)
        broker = _broker(quantizer, tmp_path)

        async def heard(why):
            told.append(why)
        broker.register_admission_observer(heard)
        await _refused(broker, 1500 * MB)
        told.clear()
        _free(monkeypatch, 4)
        broker.headroom_sample()
        await _settle()
        broker.headroom_sample()                          # nobody waits now
        await _settle()
        assert len(told) == 1
        await _refused(broker, 20 * GB)                   # refused again: remembered afresh
        assert broker._waiting == {BudgetPriority.BACKGROUND: 20 * GB}
    asyncio.run(go())


def test_the_smallest_waiting_request_is_the_one_measured(quantizer, tmp_path, monkeypatch, margin):
    async def go():
        _free(monkeypatch, 1)
        broker = _broker(quantizer, tmp_path)
        await _refused(broker, 3000 * MB)
        await _refused(broker, 1500 * MB)
        await _refused(broker, 2000 * MB)
        assert broker._waiting == {BudgetPriority.BACKGROUND: 1500 * MB}
    asyncio.run(go())


def test_a_paging_refusal_is_offered_when_paging_stops(quantizer, tmp_path, monkeypatch, margin):
    told: List[str] = []
    state = {"thrash": ThrashState.THRASHING}

    async def go():
        broker = _broker(quantizer, tmp_path)
        real = quantizer.snapshot

        async def snap(*a, **k):
            s = await real(*a, **k)
            object.__setattr__(s, "thrash_state", state["thrash"])
            return s
        monkeypatch.setattr(quantizer, "snapshot", snap)

        async def heard(why):
            told.append(why)
        broker.register_admission_observer(heard)
        await _refused(broker, 100 * MB)
        assert broker._waiting == {BudgetPriority.BACKGROUND: 100 * MB}
        told.clear()
        broker.headroom_sample()                           # still paging: nothing said
        await _settle()
        assert told == []
        state["thrash"] = ThrashState.HEALTHY
        broker.headroom_sample()
        await _settle()
    asyncio.run(go())
    assert len(told) == 1


def test_the_memory_monitor_itself_tells_each_sample(quantizer, monkeypatch):
    seen: List[Any] = []

    async def go():
        def heard(metrics):
            seen.append(metrics)
            quantizer.monitoring = False                   # one turn of the monitor is enough
        quantizer.register_sample_callback(heard)
        quantizer.register_sample_callback(heard)          # once, however often registered
        quantizer.monitor_interval = 0
        quantizer.monitoring = True
        await asyncio.wait_for(quantizer._monitor_loop(), timeout=30)
    asyncio.run(go())
    assert len(seen) == 1 and hasattr(seen[0], "tier")


def test_a_failing_sample_callback_never_stops_the_monitor(quantizer):
    seen: List[int] = []

    async def go():
        def broken(metrics):
            raise RuntimeError("no")

        async def fine(metrics):
            seen.append(1)
        quantizer.register_sample_callback(broken)
        quantizer.register_sample_callback(fine)
        await quantizer._tell_sample(object())
        quantizer.unregister_sample_callback(fine)
        await quantizer._tell_sample(object())
    asyncio.run(go())
    assert seen == [1]


def test_the_authority_follows_its_quantizers_samples(quantizer, tmp_path):
    broker = mbb.MemoryBudgetBroker(quantizer, 1, lease_file=tmp_path / "l.json")
    assert broker.forward_pressure()
    assert broker.headroom_sample in quantizer._sample_callbacks


def test_a_quantizer_without_samples_still_forwards_its_tiers(tmp_path):
    q = types.SimpleNamespace(register_tier_change_callback=lambda cb: None)
    assert mbb.MemoryBudgetBroker(q, 1, lease_file=tmp_path / "l.json").forward_pressure() is True


def test_without_a_running_loop_a_sample_is_ignored(quantizer, tmp_path):
    broker = mbb.MemoryBudgetBroker(quantizer, 1, lease_file=tmp_path / "l.json")
    broker._waiting[BudgetPriority.BACKGROUND] = 1
    broker.headroom_sample()                               # no loop: nothing scheduled, nothing raised
    assert broker._headroom_check is None


@pytest.mark.parametrize("value, expected", [
    (0.10, 0.10), (0, 0.0), (2, 2.0), (-0.5, 0.0), (True, 0.0), ("0.1", 0.0), (None, 0.0),
])
def test_the_margin_is_the_policys_and_a_bad_one_guesses_nothing(monkeypatch, value, expected):
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: {"headroom_wake_margin": value}
                        if n == "memory_authority" else {})
    assert mbb.headroom_wake_margin() == expected


def test_the_shipped_policy_names_a_margin():
    policy_file.reset_for_tests()
    assert mbb.headroom_wake_margin() > 0


# ------------------------------------------------------------------ the kernel says what its O+V is
def test_the_record_round_trips_private_and_names_the_kernel(tmp_path):
    where = tmp_path / "ov_lifecycle.json"
    assert ows.write_lifecycle("deferred", "the authority refused 1500 MB", path=where) is True
    found = ows.read_lifecycle(where)
    assert found["state"] == "deferred" and found["kernel_pid"] == os.getpid() and found["ov_pid"] is None
    assert stat.S_IMODE(where.stat().st_mode) == 0o600
    assert ows.write_lifecycle("starting", "", pid=4242, path=where)
    assert ows.read_lifecycle(where)["ov_pid"] == 4242


@pytest.mark.parametrize("payload", [
    {"state": "dancing", "reason": "", "ov_pid": None, "kernel_pid": 5, "emitted_at": 1.0},
    {"state": "deferred", "reason": 3, "ov_pid": None, "kernel_pid": 5, "emitted_at": 1.0},
    {"state": "deferred", "reason": "", "ov_pid": None, "kernel_pid": True, "emitted_at": 1.0},
    {"state": "deferred", "reason": "", "ov_pid": "7", "kernel_pid": 5, "emitted_at": 1.0},
    {"state": "deferred", "reason": "", "ov_pid": None, "kernel_pid": 5, "emitted_at": "now"},
])
def test_a_record_not_of_the_shape_is_not_read(tmp_path, payload):
    where = tmp_path / "ov_lifecycle.json"
    where.write_text(json.dumps(payload))
    assert ows.read_lifecycle(where) is None


def test_a_state_that_is_not_one_is_never_written(tmp_path):
    where = tmp_path / "ov_lifecycle.json"
    assert ows.write_lifecycle("running", path=where) is False and not where.exists()


def _identity(pid, started):
    return types.SimpleNamespace(pid=pid, started=started)


def test_only_the_kernel_running_now_is_believed(tmp_path, monkeypatch):
    from backend.core import kernel_runtime_identity as kri
    where = tmp_path / "ov_lifecycle.json"
    ows.write_lifecycle("deferred", "no headroom", path=where)
    said = ows.read_lifecycle(where)
    monkeypatch.setattr(kri, "read_live", lambda: _identity(os.getpid(), said["emitted_at"] - 10))
    assert ows.kernel_lifecycle(where)["state"] == "deferred"
    monkeypatch.setattr(kri, "read_live", lambda: _identity(os.getpid() + 1, 0.0))     # another kernel
    assert ows.kernel_lifecycle(where) is None
    monkeypatch.setattr(kri, "read_live", lambda: _identity(os.getpid(), said["emitted_at"] + 10))
    assert ows.kernel_lifecycle(where) is None                                          # said before it started
    monkeypatch.setattr(kri, "read_live", lambda: None)                                 # no kernel
    assert ows.kernel_lifecycle(where) is None

    def unknowable():
        raise kri.IdentityUnknown("cannot tell")
    monkeypatch.setattr(kri, "read_live", unknowable)
    assert ows.kernel_lifecycle(where) is None


def test_the_sibling_says_every_state_it_takes(tmp_path, monkeypatch):
    from backend.core import ov_sibling as ovs
    where = tmp_path / "ov_lifecycle.json"
    monkeypatch.setattr(ows, "lifecycle_path", lambda: where)
    sibling = ovs.OvSibling()
    asyncio.run(sibling._set(ovs.DEFERRED, "the authority refused 1500 MB"))
    sibling.said.result(timeout=10)
    assert ows.read_lifecycle(where)["state"] == "deferred"
    for state in (ovs.YIELDED, ovs.DEFERRED, ovs.STARTING):      # in the order said, the last one standing
        asyncio.run(sibling._set(state, "1200 MB granted", 777))
    sibling.said.result(timeout=10)
    found = ows.read_lifecycle(where)
    assert found["state"] == "starting" and found["ov_pid"] == 777 and found["reason"] == "1200 MB granted"


def test_a_record_that_cannot_be_written_never_loses_the_status(tmp_path, monkeypatch):
    from backend.core import ov_sibling as ovs

    def broken(*a, **k):
        raise OSError("read-only")
    monkeypatch.setattr(ows, "write_lifecycle", broken)
    sibling = ovs.OvSibling()
    status = asyncio.run(sibling._set(ovs.DEFERRED, "x"))
    assert status.state == ovs.DEFERRED and sibling.status is status
    with pytest.raises(OSError):
        sibling.said.result(timeout=10)                          # failed in the writer, never here


def test_setting_a_status_yields_to_nothing_else(tmp_path, monkeypatch):
    """The status is set and returned in one step: another task cannot
    change it in between (an adopted O+V's follower once could)."""
    from backend.core import ov_sibling as ovs
    monkeypatch.setattr(ows, "lifecycle_path", lambda: tmp_path / "ov_lifecycle.json")
    sibling = ovs.OvSibling()
    order: List[str] = []

    async def go():
        async def other():
            order.append("other")
        task = asyncio.ensure_future(other())
        await sibling._set(ovs.ADOPTED, "x")
        order.append("set")
        await task
    asyncio.run(go())
    assert order == ["set", "other"]


# ------------------------------------------------------------------ a cockpit waits for the kernel's O+V
class Kernel:
    """The kernel's record, as a cockpit reads it, and the kernel ending."""

    def __init__(self, tmp_path, monkeypatch, state="deferred", reason="the authority refused 1500 MB"):
        self.path = tmp_path / "ov_lifecycle.json"
        self.path.write_text("{}")
        self.said: Any = {"state": state, "reason": reason, "kernel_pid": 99999, "ov_pid": None,
                          "emitted_at": 1.0}
        self.ended = None
        monkeypatch.setattr(ows, "lifecycle_path", lambda: self.path)
        monkeypatch.setattr(ows, "kernel_lifecycle", lambda path=None: self.said)
        from backend.core import process_exit

        async def exited(pid, **kw):
            self.ended = asyncio.Event() if self.ended is None else self.ended
            await self.ended.wait()
            return True
        monkeypatch.setattr(process_exit, "exited", exited)

    def say(self, said):
        self.said = said
        self.path.write_text(json.dumps(said or {}) + " ")      # the change a cockpit is woken by


def _serves(monkeypatch, answer=True):
    calls: List[int] = []

    async def await_socket(path, **kw):
        calls.append(1)
        return answer
    monkeypatch.setattr(thin_client, "await_socket", await_socket)
    return calls


def test_no_kernel_means_the_cockpit_may_start_one(tmp_path, monkeypatch):
    monkeypatch.setattr(ows, "kernel_lifecycle", lambda path=None: None)
    said: List[str] = []
    assert asyncio.run(thin_client.await_kernel_ov(tmp_path / "s", say=said.append)) is None
    assert said == []


@pytest.mark.parametrize("state", ["not_started"])
def test_a_kernel_that_will_not_run_o_v_leaves_it_to_the_cockpit(tmp_path, monkeypatch, state):
    Kernel(tmp_path, monkeypatch, state=state)
    said: List[str] = []
    assert asyncio.run(thin_client.await_kernel_ov(tmp_path / "s", say=said.append)) is None
    assert said == []                                      # nothing waited for, nothing said


def test_a_kernel_that_stops_meaning_to_run_o_v_hands_it_back(tmp_path, monkeypatch):
    kernel = Kernel(tmp_path, monkeypatch)
    _serves(monkeypatch)
    said: List[str] = []

    async def go():
        waiting = asyncio.ensure_future(thin_client.await_kernel_ov(tmp_path / "s", say=said.append))
        await asyncio.sleep(0.2)
        kernel.say({**kernel.said, "state": "not_started", "reason": "bring-up failed"})
        return await asyncio.wait_for(waiting, timeout=10)
    assert asyncio.run(go()) is None
    assert any("no longer runs O+V" in m for m in said)


def test_the_live_case_a_deferred_kernel_is_waited_for_and_attached_when_admitted(tmp_path, monkeypatch):
    kernel = Kernel(tmp_path, monkeypatch)
    serves = _serves(monkeypatch)
    said: List[str] = []

    async def go():
        waiting = asyncio.ensure_future(thin_client.await_kernel_ov(tmp_path / "s", say=said.append))
        await asyncio.sleep(0.2)
        assert not waiting.done() and serves == []           # deferred: waits, never asks the socket
        kernel.say({**kernel.said, "state": "starting", "reason": "1200 MB granted", "ov_pid": 5})
        return await asyncio.wait_for(waiting, timeout=10)
    assert asyncio.run(go()) is True
    assert serves == [1]
    assert any("deferred" in m and "the authority refused 1500 MB" in m for m in said)
    assert any("never a second O+V" in m for m in said)


def test_each_new_reason_is_said_once(tmp_path, monkeypatch):
    kernel = Kernel(tmp_path, monkeypatch)
    _serves(monkeypatch)
    said: List[str] = []

    async def go():
        waiting = asyncio.ensure_future(thin_client.await_kernel_ov(tmp_path / "s", say=said.append))
        await asyncio.sleep(0.2)
        kernel.say(dict(kernel.said))                        # touched, nothing new
        await asyncio.sleep(0.2)
        kernel.say({**kernel.said, "state": "yielded", "reason": "pressure"})
        await asyncio.sleep(0.2)
        kernel.say({**kernel.said, "state": "starting", "reason": "granted"})
        return await asyncio.wait_for(waiting, timeout=10)
    asyncio.run(go())
    status = [m for m in said if "runs O+V itself" in m]
    assert len(status) == 3                                   # deferred, yielded, starting: the touch said nothing
    assert "deferred" in status[0] and "yielded" in status[1] and "starting" in status[2]


def test_the_kernel_ending_ends_the_wait(tmp_path, monkeypatch):
    kernel = Kernel(tmp_path, monkeypatch)
    _serves(monkeypatch)
    said: List[str] = []

    async def go():
        waiting = asyncio.ensure_future(thin_client.await_kernel_ov(tmp_path / "s", say=said.append))
        await asyncio.sleep(0.2)
        kernel.ended.set()
        return await asyncio.wait_for(waiting, timeout=10)
    assert asyncio.run(go()) is None
    assert any("ended" in m for m in said)


def test_a_kernel_that_gives_up_on_o_v_hands_it_back(tmp_path, monkeypatch):
    kernel = Kernel(tmp_path, monkeypatch)
    _serves(monkeypatch)

    async def go():
        waiting = asyncio.ensure_future(thin_client.await_kernel_ov(tmp_path / "s", say=lambda m: None))
        await asyncio.sleep(0.2)
        kernel.say(None)
        return await asyncio.wait_for(waiting, timeout=10)
    assert asyncio.run(go()) is None


def test_an_o_v_that_has_not_served_yet_is_still_waited_for(tmp_path, monkeypatch):
    kernel = Kernel(tmp_path, monkeypatch, state="starting", reason="granted")
    answers = iter([False, True])

    async def await_socket(path, **kw):
        return next(answers)
    monkeypatch.setattr(thin_client, "await_socket", await_socket)

    async def go():
        waiting = asyncio.ensure_future(thin_client.await_kernel_ov(tmp_path / "s", say=lambda m: None))
        await asyncio.sleep(0.2)
        assert not waiting.done()
        kernel.say({**kernel.said, "reason": "still booting"})
        return await asyncio.wait_for(waiting, timeout=10)
    assert asyncio.run(go()) is True


def test_where_files_cannot_be_watched_the_cockpit_does_not_wait(tmp_path, monkeypatch):
    from backend.core import file_watch
    Kernel(tmp_path, monkeypatch)
    _serves(monkeypatch)
    monkeypatch.setattr(file_watch, "available", lambda: False)
    said: List[str] = []
    assert asyncio.run(asyncio.wait_for(
        thin_client.await_kernel_ov(tmp_path / "s", say=said.append), timeout=10)) is None


def test_ensure_daemon_never_ignites_beside_a_kernel_that_holds_o_v(tmp_path, monkeypatch):
    kernel = Kernel(tmp_path, monkeypatch)
    _serves(monkeypatch)

    async def absent(path, **kw):
        return "absent"
    monkeypatch.setattr(thin_client, "probe_socket", absent)
    monkeypatch.setattr(thin_client, "_live_incumbent", lambda: None)
    spawned: List[Any] = []

    def spawner(*a, **k):
        spawned.append(a)
        raise AssertionError("a second O+V was started beside the kernel's")

    async def go():
        waiting = asyncio.ensure_future(thin_client.ensure_daemon(spawner=spawner))
        await asyncio.sleep(0.3)
        kernel.say({**kernel.said, "state": "starting", "reason": "granted"})
        return await asyncio.wait_for(waiting, timeout=10)
    assert asyncio.run(go()) is True
    assert spawned == []


def test_a_refusal_for_swap_growth_is_remembered(quantizer, tmp_path, monkeypatch, margin):
    async def go():
        broker = _broker(quantizer, tmp_path)
        real = quantizer.snapshot

        async def snap(*a, **k):
            s = await real(*a, **k)
            object.__setattr__(s, "swap_growth_rate_bps", 10 ** 12)
            return s
        monkeypatch.setattr(quantizer, "snapshot", snap)
        if not (await quantizer.snapshot()).swap_hysteresis_active:
            pytest.skip("this layout cannot show swap growth")
        await _refused(broker, 100 * MB)
        assert broker._waiting == {BudgetPriority.BACKGROUND: 100 * MB}
    asyncio.run(go())


def test_what_is_committed_is_not_offered_twice(quantizer, tmp_path, monkeypatch):
    async def go():
        broker = _broker(quantizer, tmp_path)
        snapshot = await quantizer.snapshot()
        free = broker.effective_headroom(snapshot)
        monkeypatch.setattr(broker, "get_committed_bytes", lambda: 10 ** 15)
        assert free > 0 and broker.effective_headroom(snapshot) == 0
    asyncio.run(go())


def test_samples_close_together_measure_once(quantizer, tmp_path, monkeypatch, margin):
    calls: List[int] = []

    async def go():
        _free(monkeypatch, 1)
        broker = _broker(quantizer, tmp_path)
        await _refused(broker, 20 * GB)
        real = quantizer.snapshot

        async def slow(*a, **k):
            calls.append(1)
            await asyncio.sleep(0.05)
            return await real(*a, **k)
        monkeypatch.setattr(quantizer, "snapshot", slow)
        broker.headroom_sample()
        broker.headroom_sample()
        broker.headroom_sample()
        await asyncio.sleep(0.2)
    asyncio.run(go())
    assert calls == [1]
