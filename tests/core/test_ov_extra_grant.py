"""O+V asks the kernel for more memory than it was granted; the memory authority decides (step 7, kernel side)."""
from __future__ import annotations

import asyncio
import json
import os
import stat
import time
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from backend.core import memory_budget_broker as mbb
from backend.core import ov_extra_grant as xg
from backend.core import ov_sibling as ovs
from backend.core import ov_work_state as ows
from backend.core import policy_file
from backend.core.memory_types import LeaseState, StartupPhase
from tests.core.test_ov_work_burst import MB, LeasingBroker, by_hand, say, started, until, world  # noqa: F401

SHIPPED = policy_file.section


class ExtraBroker(LeasingBroker):
    """Refuses the extra grant while ``full``; gives every lease its own name."""

    def __init__(self) -> None:
        super().__init__()
        self.full = ""

    async def request(self, component, wanted, priority, phase, *, ttl_seconds):
        if component == xg.COMPONENT and self.full:
            self.asked.append((component, wanted, priority.name, phase.name, ttl_seconds))
            raise mbb.BudgetDeniedError(self.full)
        grant = await super().request(component, wanted, priority, phase, ttl_seconds=ttl_seconds)
        grant.lease_id = f"{component}#{len(self.given)}"
        return grant

    def extra(self) -> List[int]:
        return [asked[1] // MB for asked in self.asked if asked[0] == xg.COMPONENT]


@pytest.fixture
def room(world):  # noqa: F811
    world["policy"]["extra"] = {"max_mb": 1000}
    world["broker"] = broker = ExtraBroker()
    return broker


def ask(wanted: float, epoch: int = 1, taken: bool = False) -> Dict[str, Any]:
    return {"ask_epoch": epoch, "wanted_mb": wanted, "taken": taken, "at": time.time()}


def holder(others: int = 0) -> xg.ExtraGrant:
    return xg.ExtraGrant(lambda: others * MB, lambda: None)


def told() -> Any:
    found = xg.read_grant() or {}
    return found.get("for_ask_epoch"), found.get("state"), found.get("extra_mb"), found.get("total_mb")


# -- asking and being answered -----------------------------------------------------------------------------

def test_what_is_wanted_is_granted_and_said_with_the_total(room):
    async def go():
        extra = holder(others=800)
        await extra.to(ask(300, epoch=7))
        assert told() == (7, "granted", 300, 1100) and extra.held == 300 * MB
        found = xg.read_grant()
        assert found["kernel_pid"] == os.getpid() and found["reason"] == "" and time.time() - found["emitted_at"] < 5
    asyncio.run(go())
    assert room.asked == [(xg.COMPONENT, 300 * MB, "BACKGROUND", "BACKGROUND", 30.0)]


def test_wanting_more_asks_only_for_the_difference_and_the_same_again_for_nothing(room):
    async def go():
        extra = holder()
        for epoch, wanted in enumerate((300, 500, 500), 1):
            await extra.to(ask(wanted, epoch))
            assert told() == (epoch, "granted", wanted, wanted)
    asyncio.run(go())
    assert room.extra() == [300, 200]


def test_wanting_less_gives_the_newest_back_first_then_part_of_the_one_before(room):
    async def go():
        extra = holder()
        await extra.to(ask(300, 1)), await extra.to(ask(500, 2))
        await extra.to(ask(100, 3))
        assert told() == (3, "granted", 100, 100) and room.extra() == [300, 200]
        await extra.to(ask(0, 4))
        assert told() == (4, "none", 0, 0)
    asyncio.run(go())
    assert [grant.events for grant in room.given] == [[("rollback", "O+V needs less")]] * 2
    assert room.amended == [(f"{xg.COMPONENT}#1", 100)]


def test_a_refusal_says_why_and_takes_nothing_back(room):
    async def go():
        extra = holder(others=800)
        await extra.to(ask(300, 1))
        room.full = "swap is growing"
        await extra.to(ask(500, 2))
        assert told() == (2, "refused", 300, 1100) and xg.read_grant()["reason"] == "swap is growing"
    asyncio.run(go())


def test_a_refused_ask_is_asked_again_at_the_authoritys_word_and_a_granted_one_is_not(room):
    async def go():
        extra = holder()
        room.full = "full"
        await extra.to(ask(300))
        room.full = ""
        await extra.again()
        assert told() == (1, "granted", 300, 300)
        await extra.again()
    asyncio.run(go())
    assert room.extra() == [300, 300]


def test_more_than_the_policy_allows_is_refused_without_asking_the_authority(room):
    async def go():
        extra = holder()
        await extra.to(ask(1000, 1))
        await extra.to(ask(1001, 2))
        assert told() == (2, "refused", 1000, 1000)
        assert xg.read_grant()["reason"] == "1001 MB is more than the 1000 MB O+V may ask for"
    asyncio.run(go())
    assert room.extra() == [1000]


@pytest.mark.parametrize("extra", [None, {}, 5, {"max_mb": 0}, {"max_mb": -1}, {"max_mb": True}, {"max_mb": "9"}])
def test_a_limit_that_does_not_hold_grants_nothing_and_is_named(room, world, extra):  # noqa: F811
    world["policy"]["extra"] = extra

    async def go():
        await holder().to(ask(300))
    asyncio.run(go())
    assert told() == (1, "none", 0, 0) and room.extra() == []
    assert xg.read_grant()["reason"] == ("the kernel could not handle it (ov_sibling.extra.max_mb is not a number "
                                         "above 0)")


def test_with_no_authority_nothing_is_granted_and_it_says_so(room, world):  # noqa: F811
    world["broker"] = None

    async def go():
        await holder().to(ask(300))
    asyncio.run(go())
    assert told() == (1, "none", 0, 0) and xg.read_grant()["reason"] == "no memory authority runs here"


def test_memory_stays_pending_until_o_v_says_it_has_taken_it(room):
    async def go():
        extra = holder()
        await extra.to(ask(300, 1))
        assert room.given[0].events == []
        await extra.to(ask(500, 2, taken=True))
        assert room.given[0].events == [("commit", 300 * MB)] and room.given[1].events == []
        await extra.drop("stopped")
    asyncio.run(go())
    assert room.given[0].events[-1] == "release" and room.given[1].events == [("rollback", "stopped")]


def test_a_dropped_ask_is_not_asked_again(room):
    async def go():
        extra = holder(others=800)
        room.full = "full"
        await extra.to(ask(300))
        await extra.drop("stopped")
        room.full = ""
        await extra.again()
        assert told() == (0, "none", 0, 800) and xg.read_grant()["reason"] == "stopped"
    asyncio.run(go())
    assert room.extra() == [300]


def test_a_retry_that_comes_as_o_v_stops_grants_nothing_to_nobody(room):
    async def go():
        extra = holder()
        room.full = "full"
        await extra.to(ask(300))
        room.full = ""
        async with extra._lock:                                            # the stop is first in line, then the retry
            stopping = asyncio.ensure_future(extra.drop("stopped"))
            await asyncio.sleep(0)
            retrying = asyncio.ensure_future(extra.again())
            await asyncio.sleep(0)
        await asyncio.gather(stopping, retrying)
        assert extra.held == 0
    asyncio.run(go())
    assert room.extra() == [300] and told()[1] == "none"


def test_a_grant_never_said_to_be_taken_does_not_stay_pending_for_good(room, world):  # noqa: F811
    world["policy"]["grant_ttl_s"] = 0.05

    async def go():
        extra = holder()
        await extra.to(ask(300))
        assert room.given[0].events == []
        assert await until(lambda: room.given[0].events == [("commit", 300 * MB)])
        assert extra.held == 300 * MB                                      # still O+V's: only no longer pending
        await extra.to(ask(500, 2))
        await extra.drop("stopped")
        await asyncio.sleep(0.15)
    asyncio.run(go())
    assert room.given[1].events == [("rollback", "stopped")]               # one given back is not committed after


def test_no_ask_gives_back_nothing_it_was_not_told_to_and_says_so(room):
    async def go():
        await holder(others=800).to(None)
    asyncio.run(go())
    assert told() == (0, "none", 0, 800) and xg.read_grant()["reason"] == "nothing was asked"


def test_a_grant_that_cannot_be_returned_is_not_raised():
    class Stuck:
        _committed = True

        async def release(self):
            raise RuntimeError("no")
    asyncio.run(xg.give_back(Stuck(), "x"))


def test_why_is_said_only_where_there_is_something_to_say(room):
    async def go():
        extra = holder()
        extra.tell()
        assert await until(lambda: told() == (0, "none", 0, 0)) and xg.read_grant()["reason"] == ""
        await extra.to(ask(300, 1)), await extra.to(ask(300, 2))
        assert xg.read_grant()["reason"] == ""
        await extra.to(ask(0, 3))
        assert xg.read_grant()["reason"] == "nothing more is wanted"
    asyncio.run(go())


def test_one_byte_more_is_asked_for_and_amounts_are_said_to_a_tenth(room):
    async def go():
        extra = holder(others=0.06)                                        # type: ignore[arg-type]
        await extra.to(ask(300.25, 1))
        assert told()[2:] == (300.2, 300.3)
        await extra.to(ask(300.25 + 1 / MB, 2))
        assert room.asked[-1][1] == 1
    asyncio.run(go())


def test_what_is_held_is_marked_when_it_changes_and_when_it_goes(room):
    marks: List[int] = []

    async def go():
        extra = xg.ExtraGrant(lambda: 0, lambda: marks.append(extra.held // MB))
        await extra.to(ask(300))
        await extra.drop("stopped")
    asyncio.run(go())
    assert marks == [300, 0]


def test_what_it_starts_is_held_until_it_is_done(room):
    async def go():
        extra = holder()
        extra.tell()
        assert len(extra._tasks) == 1
        assert await until(lambda: not extra._tasks)
    asyncio.run(go())


def test_with_the_authority_gone_a_part_is_kept_not_lost(room, world):  # noqa: F811
    async def go():
        extra = holder()
        await extra.to(ask(300, 1))
        world["broker"] = None
        await extra.to(ask(100, 2))
        assert told() == (2, "granted", 300, 300)
        await extra.drop("stopped")
    asyncio.run(go())


# -- the two files -----------------------------------------------------------------------------------------

def test_the_names_both_processes_use():
    assert (xg.ask_path().name, xg.grant_path().name, xg.COMPONENT) == ("extra_ask.json", "extra_grant.json",
                                                                        "ov_sibling:extra")


def test_an_ask_is_private_and_comes_back_as_it_was_said(room):
    assert xg.write_ask(250.5, epoch=3, taken=True)
    found = xg.read_ask()
    assert (found["wanted_mb"], found["ask_epoch"], found["taken"]) == (250.5, 3, True) and time.time() - found["at"] < 5
    assert xg.write_ask(1, epoch=4) and xg.read_ask()["taken"] is False
    assert stat.S_IMODE(xg.ask_path().stat().st_mode) == 0o600
    assert xg.ask_path().parent == ows.state_path().parent == xg.grant_path().parent != xg.ask_path()


@pytest.mark.parametrize("wanted, epoch, taken", [(-1, 1, False), (float("nan"), 1, False), (float("inf"), 1, False),
                                                  (True, 1, False), (1, -1, False), (1, True, False), (1, 1, 1)])
def test_an_ask_not_of_its_shape_is_not_written(room, wanted, epoch, taken):
    assert xg.write_ask(wanted, epoch=epoch, taken=taken) is False and xg.read_ask() is None


@pytest.mark.parametrize("change", [{"state": "maybe"}, {"state": []}, {"extra_mb": -1}, {"total_mb": None}, {"reason": 3},
                                    {"kernel_pid": 0}, {"kernel_pid": "1"}, {"kernel_pid": 1.5}, {"for_ask_epoch": 1.5}, {"emitted_at": "now"}])
def test_an_answer_not_of_its_shape_is_no_answer(room, change):
    asyncio.run(holder().to(ask(300)))
    good = json.loads(xg.grant_path().read_text())
    assert xg.read_grant() == good
    xg.grant_path().write_text(json.dumps({**good, "kernel_pid": 1}))      # a kernel may be a container's first process
    assert xg.read_grant()["kernel_pid"] == 1
    xg.grant_path().write_text(json.dumps({**good, **change}))
    assert xg.read_grant() is None
    xg.grant_path().write_text(json.dumps({k: v for k, v in good.items() if k not in change}))
    assert xg.read_grant() is None
    xg.grant_path().write_text("[1")
    assert xg.read_grant() is None


def test_a_record_that_cannot_be_written_is_not_raised(room, monkeypatch):
    from backend.core import kernel_runtime_identity as kri

    def full(*_a: Any) -> None:
        raise OSError("disk full")
    monkeypatch.setattr(kri, "write_private_json", full)
    assert xg.write_ask(1, epoch=1) is False
    asyncio.run(holder().to(ask(300)))


def test_the_shipped_limit_holds(monkeypatch):
    monkeypatch.setattr(policy_file, "section", SHIPPED)
    most, ttl_s = xg.limits()
    assert most > 0 and ttl_s > 0


# -- with the real authority -------------------------------------------------------------------------------

def _authority(tmp_path, monkeypatch, free_mb: int) -> mbb.MemoryBudgetBroker:
    """The real one with its real reading, over a machine that has *free_mb* to give above the safety floor."""
    from backend.core import memory_quantizer as mq
    total = 16 * 1024 * MB
    monkeypatch.setattr(mq.psutil, "virtual_memory", lambda: SimpleNamespace(
        total=total, available=free_mb * MB + int(total * 0.10), free=0, wired=0, active=0, inactive=0, percent=50.0))
    monkeypatch.setattr(mq.psutil, "swap_memory", lambda: SimpleNamespace(total=0, used=0, percent=0.0))
    quantizer = mq.MemoryQuantizer()
    quantizer.current_tier = mq.MemoryTier.OPTIMAL

    async def calm() -> Any:
        await asyncio.sleep(0)                                             # the real reading waits here too
        return mq.MemoryPressure.NORMAL

    async def no_pageins() -> float:
        await asyncio.sleep(0)
        return 0.0
    monkeypatch.setattr(quantizer, "_get_memory_pressure_async", calm)
    monkeypatch.setattr(quantizer, "_get_pagein_rate_async", no_pageins)
    broker = mbb.MemoryBudgetBroker(quantizer, epoch=1, lease_file=tmp_path / "leases.json")
    broker.set_phase(StartupPhase.RUNTIME_INTERACTIVE)
    return broker


def test_the_same_memory_is_never_promised_twice(room, world, tmp_path, monkeypatch):  # noqa: F811
    async def go():
        world["broker"] = broker = _authority(tmp_path, monkeypatch, free_mb=500)
        first, second = holder(), holder()
        await asyncio.gather(first.to(ask(300, 1)), second.to(ask(300, 2)))
        assert sorted((first.held // MB, second.held // MB)) == [0, 300]
        winner, loser = (first, second) if first.held else (second, first)
        await loser.again()
        assert loser.held == 0                                             # granted, not yet taken: still spoken for
        await winner.to(ask(0, 3))
        await loser.again()
        assert loser.held == 300 * MB and broker.get_pending_bytes() == 300 * MB
        await loser.to(ask(300, 4, taken=True))
        assert broker.get_pending_bytes() == 0 and broker.get_committed_bytes() == 300 * MB
        await loser.drop("ended")
        assert broker.get_committed_bytes() == 0
        assert all(lease.state is not LeaseState.GRANTED for lease in broker.get_active_leases())
    asyncio.run(go())


# -- in the kernel, beside a running O+V ----------------------------------------------------------------------

async def _up(started: Any) -> ovs.OvSibling:  # noqa: F811
    sibling = ovs.OvSibling(spawner=started)
    await sibling.bring_up()
    return sibling


def test_a_running_o_v_is_told_its_total_without_asking_and_at_each_change(room, started, by_hand):  # noqa: F811
    async def go():
        sibling = await _up(started)
        assert await until(lambda: told() == (0, "none", 0, 800))
        await sibling.burst_to(True)                                       # the seed: 300 MB
        assert await until(lambda: told() == (0, "none", 0, 1100)) and sibling._marked["granted"] == 1100
        await sibling.burst_to(False)
        assert await until(lambda: told() == (0, "none", 0, 800))
        await sibling.stop()
        assert await until(lambda: told() == (0, "none", 0, 0))
    asyncio.run(go())


def test_an_ask_is_read_from_its_file_and_everything_goes_back_when_o_v_stops(room, started):  # noqa: F811
    async def go():
        sibling = await _up(started)
        await asyncio.to_thread(xg.write_ask, 200, epoch=5)
        assert await until(lambda: told() == (5, "granted", 200, 1000))
        await asyncio.sleep(0.2)                                           # its own answer is no new ask
        assert room.extra() == [200]
        await sibling.stop()
        assert sibling._extra.held == 0 and room.given[-1].events == [("rollback", "stopped")]
    asyncio.run(go())


def test_an_ask_left_by_an_earlier_o_v_is_not_believed(room, started):  # noqa: F811
    async def go():
        xg.ask_path().parent.mkdir(parents=True, exist_ok=True)
        xg.ask_path().write_text(json.dumps({**ask(200, 5), "at": time.time() - 60}))
        sibling = await _up(started)
        await asyncio.sleep(0.3)
        assert room.extra() == [] and told()[:2] == (0, "none")
        await sibling.stop()
    asyncio.run(go())


def test_an_ask_as_old_as_its_o_v_is_believed_and_one_that_cannot_be_read_stops_nothing(room, started):  # noqa: F811
    async def go():
        sibling = await _up(started)
        xg.ask_path().parent.mkdir(parents=True, exist_ok=True)
        xg.ask_path().write_text(json.dumps({**ask(200, 1), "at": sibling._started_wall}))
        assert await until(lambda: told() == (1, "granted", 200, 1000))
        xg.ask_path().write_text("[")
        assert await until(lambda: told()[0] == 0)
        await asyncio.to_thread(xg.write_ask, 300, epoch=2)
        assert await until(lambda: told() == (2, "granted", 300, 1100))
        await sibling.stop()
    asyncio.run(go())


def test_an_ask_already_handled_is_not_handled_again_when_the_work_changes(room, started, monkeypatch):  # noqa: F811
    async def go():
        sibling = await _up(started)
        handled, real = [], sibling._extra.to

        async def counted(said):
            handled.append(said)
            await real(said)
        monkeypatch.setattr(sibling._extra, "to", counted)
        await asyncio.to_thread(xg.write_ask, 200, epoch=1)
        assert await until(lambda: len(handled) == 1)
        say(ows.state_path(), True, 1, time.time())
        assert await until(lambda: sibling._burst is not None)
        assert len(handled) == 1
        await sibling.stop()
    asyncio.run(go())


def test_an_o_v_that_ends_on_its_own_returns_it(room, started, by_hand):  # noqa: F811
    async def go():
        sibling = await _up(started)
        await sibling._extra.to(ask(200))
        started.procs[-1].kill()
        started.procs[-1].wait()
        await sibling._ended_on_its_own()
        assert sibling._extra.held == 0
        await sibling.stop()
    asyncio.run(go())
    assert [g.events for g in room.given if g.lease_id.startswith(xg.COMPONENT)] == [[("rollback", "ended on its own")]]


def test_the_authoritys_word_asks_again_only_while_o_v_runs(room, started, by_hand):  # noqa: F811
    async def go():
        sibling = await _up(started)
        room.full = "full"
        await sibling._extra.to(ask(200))
        room.full = ""
        proc, sibling._proc = sibling._proc, None
        await sibling.on_admission("changed")
        assert room.extra() == [200]
        sibling._proc = proc
        await sibling.on_admission("changed")
        assert room.extra() == [200, 200] and sibling._extra.held == 200 * MB
        await sibling.stop()
    asyncio.run(go())


def test_what_the_extra_holds_is_not_counted_in_the_start_grant_too(room, started, monkeypatch, by_hand):  # noqa: F811
    monkeypatch.setattr(ovs, "tree_rss", lambda pid: 1000 * MB)

    async def go():
        sibling = await _up(started)                                       # 800 MB
        await sibling._extra.to(ask(200))
        await sibling.measure()
        assert room.amended == [] and sibling._held_mb() == 800            # the burst gate's figure leaves it out
        assert sibling._marked["granted"] == 1000                          # the recording's does not
        await sibling._extra.to(ask(150, 2))
        await sibling.measure()
        assert room.amended[-1] == ("ov_sibling#1", 850)
        await sibling.stop()
    asyncio.run(go())
