"""The process's event bus as a shared resource: held, pinned, released, shut down.

The REAL bus on a real loop (its tasks, its UDP socket). Adversarial: a
service that stops twice beside a live one, a release called twice or never
preceded by a get, a loop that closed under the bus, a shutdown under a
holder -- and a source ratchet on callers that pin the bus instead of
holding it.
"""
from __future__ import annotations

import ast
import asyncio
import subprocess
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.core import policy_file
from backend.core import shared_resources as sr
from backend.core import trinity_event_bus as teb

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    """No linger, and nothing of the bus left for the next test."""
    section = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: (
        {"linger_s": 0, "stop_timeout_s": 5} if name == sr.SECTION else section(name)))
    sr.reset_for_tests()
    yield
    asyncio.run(teb.shutdown_trinity_event_bus())
    teb.SHARED.reset_for_tests()
    sr.reset_for_tests()


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def bus_tasks() -> List[str]:
    me = asyncio.current_task()
    return sorted(getattr(t.get_coro(), "__qualname__", "?") for t in asyncio.all_tasks()
                  if t is not me and not t.done())


def sockets(bus: Any) -> Dict[str, Any]:
    return dict(bus._transport._sockets)


# ------------------------------------------------------------------ a service's hold
def test_the_last_holder_stops_the_bus_its_tasks_and_its_sockets():
    async def go():
        before = bus_tasks()
        a, b = sr.Holding(), sr.Holding()
        bus = await a.take(teb.SHARED)
        same = await b.take(teb.SHARED) is bus
        up = (bus._running, len(bus_tasks()) > len(before), bool(sockets(bus)), teb._bus is bus)
        opened = list(sockets(bus).values())
        await a.release()
        await a.release()                           # a service stopping twice
        beside = (bus._running, teb.SHARED.holders())
        await b.release()
        return same, up, beside, (bus._running, bus_tasks() == before, sockets(bus),
                                  [s.fileno() for s in opened], teb._bus, teb.SHARED.running())
    same, up, beside, end = run(go())
    assert same and up == (True, True, True, True)
    assert beside == (True, 1), "the sibling's bus was not touched by the double stop"
    running, no_tasks, socks, filenos, module_bus, shared = end
    assert (running, no_tasks, socks, module_bus, shared) == (False, True, {}, None, None)
    assert filenos and all(n == -1 for n in filenos), "every socket the bus opened is closed"


# ------------------------------------------------------------------ the process's pin
def test_a_caller_that_only_asks_keeps_the_bus_through_a_services_stop():
    async def go():
        bus = await teb.get_trinity_event_bus()
        again = await teb.get_trinity_event_bus()
        pinned = teb.SHARED.holders()
        service = sr.Holding()
        held = await service.take(teb.SHARED)
        await service.release()
        return bus is again, bus is held, pinned, bus._running, teb.SHARED.holders()
    assert run(go()) == (True, True, 1, True, 1), "one pin however often it is asked for"


def test_asking_again_takes_no_second_hold_and_never_lets_the_first_go(monkeypatch):
    """A release-and-retake on every ask would leave an instant with no holder: the bus's stop could start in it."""
    takes: List[int] = []
    take = teb.SHARED.take

    async def counted() -> Any:
        takes.append(1)
        return await take()
    monkeypatch.setattr(teb.SHARED, "take", counted)

    async def go():
        first = await teb.get_trinity_event_bus()
        pin = teb._bus_pin
        again = [await teb.get_trinity_event_bus() for _ in range(5)]
        return all(b is first for b in again), teb._bus_pin is pin, pin.released
    assert run(go()) == (True, True, False) and takes == [1]


def test_releasing_the_process_lease_stops_a_bus_nobody_holds():
    async def go():
        before = bus_tasks()
        bus = await teb.get_trinity_event_bus()
        await teb.release_process_event_bus_lease()
        stopped = (bus._running, bus_tasks() == before, sockets(bus), teb.SHARED.holders(),
                   teb._bus_pin, teb.is_event_bus_running(), teb.get_event_bus_if_exists())
        await teb.release_process_event_bus_lease()         # again: nothing to give back
        return stopped
    assert run(go()) == (False, True, {}, 0, None, False, None), "stopped when the call returned"


def test_releasing_it_without_ever_asking_starts_and_stops_nothing():
    async def go():
        await teb.release_process_event_bus_lease()
        await teb.release_process_event_bus_lease()
        return teb.SHARED.running(), teb.SHARED.holders(), teb._bus
    assert run(go()) == (None, 0, None)


def test_releasing_it_leaves_the_bus_to_a_service_that_still_holds_it():
    async def go():
        service = sr.Holding()
        held = await service.take(teb.SHARED)
        bus = await teb.get_trinity_event_bus()
        await teb.release_process_event_bus_lease()
        await teb.release_process_event_bus_lease()         # twice: never the service's hold
        kept = (bus is held, bus._running, teb.SHARED.holders(), bool(sockets(bus)))
        await service.release()
        return kept, bus._running, teb.SHARED.holders()
    assert run(go()) == ((True, True, 1, True), False, 0)


def test_the_next_ask_after_a_release_takes_a_new_hold_on_a_new_bus():
    async def go():
        first = await teb.get_trinity_event_bus()
        await teb.release_process_event_bus_lease()
        second = await teb.get_trinity_event_bus()
        return first is second, first._running, second._running, teb.SHARED.holders()
    assert run(go()) == (False, False, True, 1)


def test_concurrent_releases_and_asks_leave_one_consistent_bus():
    async def go():
        await teb.get_trinity_event_bus()
        got = await asyncio.gather(*[teb.release_process_event_bus_lease() if n % 2 else
                                     teb.get_trinity_event_bus() for n in range(12)])
        buses = [b for b in got if b is not None]
        live = [b for b in set(buses) if b._running]
        await teb.release_process_event_bus_lease()
        return len(live) <= 1, teb.SHARED.holders(), [b._running for b in set(buses)].count(True)
    assert run(go()) == (True, 0, 0), "never two live buses, and none left running or held"


# ------------------------------------------------------------------ shutdown
def test_shutdown_stops_the_bus_whoever_holds_it_and_late_releases_are_harmless():
    async def go():
        service = sr.Holding()
        bus = await service.take(teb.SHARED)
        await teb.get_trinity_event_bus()
        await teb.shutdown_trinity_event_bus()
        down = (bus._running, sockets(bus), teb._bus, teb._bus_pin, teb.SHARED.running())
        await service.release()
        await teb.release_process_event_bus_lease()
        await teb.shutdown_trinity_event_bus()
        return down, teb.SHARED.holders()
    assert run(go()) == ((False, {}, None, None, None), 0)


# ------------------------------------------------------------------ a loop that closed under the bus
def test_a_bus_whose_loop_closed_is_replaced_and_its_sockets_are_closed():
    async def ask():
        return await teb.get_trinity_event_bus()
    first = run(ask())
    old_pin = teb._bus_pin
    opened = list(sockets(first).values())
    assert teb._loop_gone(first) and teb._bus_dead(first), "its loop ended with asyncio.run"
    assert not old_pin.released

    async def again():
        second = await teb.get_trinity_event_bus()
        return second, teb.SHARED.holders(), teb._bus is second
    second, holders, current = run(again())
    assert second is not first and second._running and holders == 1 and current
    assert old_pin.released and teb._bus_pin is not old_pin, "a pin that was replaced is given back, never dropped held"
    assert first._running is False and sockets(first) == {}
    assert opened and all(s.fileno() == -1 for s in opened), "closed without the dead loop"


def test_a_service_holding_across_loops_gets_a_live_bus_each_time():
    async def hold():
        holding = sr.Holding()
        bus = await holding.take(teb.SHARED)
        alive = bus._running and not teb._loop_gone(bus)
        await holding.release()
        return bus, alive
    (one, one_alive), (two, two_alive) = run(hold()), run(hold())
    assert one_alive and two_alive and one is not two
    assert not one._running and not two._running


def test_dead_means_stopped_or_loopless_and_nothing_else():
    class Loop:
        def __init__(self, closed: bool) -> None:
            self.closed = closed

        def is_closed(self) -> bool:
            return self.closed

    class Bus:
        def __init__(self, running: bool, loop: Any) -> None:
            self._running = running
            if loop is not None:
                self._shared_loop = loop
    assert teb._bus_dead(Bus(False, Loop(False))) and teb._bus_dead(Bus(True, Loop(True)))
    assert not teb._bus_dead(Bus(True, Loop(False)))
    assert not teb._bus_dead(Bus(True, None)), "a bus nobody stamped is judged by its flag alone"
    assert not teb._loop_gone(Bus(True, None)) and teb._loop_gone(Bus(False, Loop(True)))


def test_the_repo_asked_for_first_is_the_repo_of_the_bus(monkeypatch):
    seen: List[Any] = []
    create = teb.TrinityEventBus.create

    async def spy(repo: Any, *a: Any, **k: Any) -> Any:
        seen.append(repo)
        return await create(repo, *a, **k)
    monkeypatch.setattr(teb.TrinityEventBus, "create", spy)

    async def go():
        await teb.get_trinity_event_bus(teb.RepoType.REACTOR)
        await teb.get_trinity_event_bus(teb.RepoType.JARVIS)       # running: the repo does not change
        return teb._bus_repo
    assert run(go()) is teb.RepoType.REACTOR and seen == [teb.RepoType.REACTOR]


def test_the_first_ask_does_not_rename_a_bus_a_service_already_runs(monkeypatch):
    monkeypatch.setattr(teb, "_bus_repo", teb.RepoType.JARVIS)

    async def go():
        service = sr.Holding()
        held = await service.take(teb.SHARED)              # started for the default repo
        before = teb._bus_repo
        asked = await teb.get_trinity_event_bus(teb.RepoType.REACTOR)       # the process's FIRST ask: a pin is taken
        after = teb._bus_repo
        await teb.release_process_event_bus_lease()
        await service.release()
        return asked is held, before, after
    assert run(go()) == (True, teb.RepoType.JARVIS, teb.RepoType.JARVIS)


def test_the_transports_loops_have_ended_when_its_stop_returns():
    """Cancelled is not ended: a loop left to end by itself still held the socket's reader for a turn."""
    async def go():
        holding = sr.Holding()
        bus = await holding.take(teb.SHARED)
        transport = bus._transport
        loops = [task for task in (transport._receive_task, transport._sync_task) if task is not None]
        await transport.stop()
        ended = [task.done() for task in loops]             # read with no turn of the loop in between
        await holding.release()
        return len(loops) >= 1, ended, transport._receive_task, transport._sync_task
    some, ended, receive, sync = run(go())
    assert some and all(ended) and receive is None and sync is None


# ------------------------------------------------------------------ the ratchet on callers that pin
#: Production call sites of get_trinity_event_bus(), by file. Each PINS the
#: bus for the life of the process, which is right for a part that lives as
#: long as the process and wrong for anything that starts and stops: that
#: holds ``SHARED`` (a ``Holding``) so its stop lets the bus go. The numbers
#: only go down. A new caller that should let go: hold SHARED. A caller
#: moved to a hold: lower its number here.
PINNING_CALL_SITES: Dict[str, int] = {
    "backend/api/converged_headless.py": 1,
    "backend/core/lifecycle_event_orchestrator.py": 1,
    "backend/core/ouroboros/governance/brain_keeper.py": 1,
    "backend/core/ouroboros/governance/cognitive_bus.py": 1,
    "backend/core/ouroboros/governance/transport/organism_bus_host.py": 1,
    "backend/core/ouroboros/native_integration.py": 2,
    "backend/core/ouroboros/trinity_integration.py": 1,
    "backend/core/trinity_knowledge_graph.py": 1,
    "backend/core/trinity_monitoring.py": 1,
    "backend/core/trinity_training_pipeline.py": 1,
    "backend/intelligence/agi_orchestrator.py": 1,
    "backend/intelligence/cross_repo_experience_forwarder.py": 1,
    "backend/supervisor/cross_repo_startup_orchestrator.py": 1,
    "backend/system/trinity_bridge_adapter.py": 6,
    "backend/vision/yabai_space_detector.py": 1,
    "scripts/run_body_mode.py": 1,
    "scripts/verify_trinity_life.py": 1,
    "unified_supervisor.py": 1,
}
NAME = "get_trinity_event_bus"
HOME = "backend/core/trinity_event_bus.py"


def calls_in(source: str) -> int:
    return sum(1 for node in ast.walk(ast.parse(source)) if isinstance(node, ast.Call)
               and NAME in (getattr(node.func, "id", None), getattr(node.func, "attr", None)))


def pinning_call_sites() -> Dict[str, int]:
    """Tracked production files that call it, by a text search first (two seconds, not a parse of the tree)."""
    listed = subprocess.run(["git", "grep", "-l", "-F", NAME, "--", "*.py", ":!tests", ":!" + HOME],
                            cwd=REPO, capture_output=True, text=True, check=False).stdout.split("\n")
    found = {}
    for path in filter(None, listed):
        count = calls_in((REPO / path).read_text(encoding="utf-8", errors="replace"))
        if count:
            found[path] = count
    return found


def test_the_counter_counts_calls_and_not_imports_or_mentions():
    assert calls_in("from x import get_trinity_event_bus\n# get_trinity_event_bus()\n") == 0
    assert calls_in("async def f():\n    a = await get_trinity_event_bus()\n    b = await m.get_trinity_event_bus(r)\n") == 2
    assert calls_in("s = 'get_trinity_event_bus()'\nget_trinity_event_bus_if(x)\n") == 0


def test_no_new_caller_pins_the_bus_and_the_table_only_goes_down():
    found = pinning_call_sites()
    grown = {p: (n, PINNING_CALL_SITES.get(p, 0)) for p, n in found.items() if n > PINNING_CALL_SITES.get(p, 0)}
    assert not grown, (
        f"new get_trinity_event_bus() call sites (found, allowed): {grown}. It pins the bus for the "
        "process. A part that starts and stops holds trinity_event_bus.SHARED through a "
        "shared_resources.Holding and releases it in its stop.")
    stale = {p: (found.get(p, 0), n) for p, n in PINNING_CALL_SITES.items() if found.get(p, 0) < n}
    assert not stale, f"call sites went down (found, listed): {stale}. Lower the table to match."
    assert len(found) == 18 and sum(found.values()) == 24


def test_the_intake_layer_holds_the_bus_and_never_pins_it():
    source = (REPO / "backend/core/ouroboros/governance/intake/intake_layer_service.py").read_text(encoding="utf-8")
    assert calls_in(source) == 0 and NAME not in source
