"""The kernel's host observers start only when the policy says so, and never
decide a boot (backend/core/topology/kernel_observers.py)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.core.topology import kernel_observers as ko


class _Observer:
    def __init__(self, fails=False, hangs=False):
        self.fails, self.hangs, self.started, self.stopped = fails, hangs, False, False

    async def start(self):
        if self.fails:
            raise RuntimeError("no kqueue")
        if self.hangs:
            await asyncio.Event().wait()
        self.started = True

    async def stop(self):
        self.stopped = True

    def health(self):
        return "ok"


@pytest.fixture
def world(monkeypatch):
    from backend.core.topology import macos_host_observer, tendril_manager
    made = SimpleNamespace(host=_Observer(), tendrils=_Observer(), args={})

    def host(*args, **kw):
        made.args["host"] = (args, kw)
        return made.host

    def tendrils(*args, **kw):
        made.args["tendrils"] = (args, kw)
        return made.tendrils
    monkeypatch.setattr(macos_host_observer, "MacOSHostObserver", host)
    monkeypatch.setattr(tendril_manager, "TendrilManager", tendrils)
    monkeypatch.setattr(ko, "_settings", lambda: {"enabled": True, "start_timeout_s": 0.05})
    return made


@pytest.mark.parametrize("settings", [{}, {"enabled": False, "start_timeout_s": 1}, {"enabled": "yes", "start_timeout_s": 1}, {"start_timeout_s": 1},
                                      {"enabled": True}, {"enabled": True, "start_timeout_s": "soon"}])
def test_nothing_starts_unless_the_policy_is_whole_and_says_so(world, monkeypatch, settings) -> None:
    monkeypatch.setattr(ko, "_settings", lambda: settings)
    assert asyncio.run(ko.start_kernel_observers()) == (None, None)
    assert world.args == {}


def test_the_shipped_policy_is_off() -> None:
    settings = ko._settings()
    assert settings["enabled"] is False and settings["start_timeout_s"] > 0


def test_a_malformed_block_reads_as_empty(monkeypatch) -> None:
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: ["enabled"])
    assert ko._settings() == {}


def test_both_are_started_on_one_bus_and_one_topology(world) -> None:
    from backend.core.telemetry_contract import get_telemetry_bus
    host, tendrils = asyncio.run(ko.start_kernel_observers())
    assert host is world.host and tendrils is world.tendrils and host.started and tendrils.started
    (bus, topology), _ = world.args["host"]
    given = world.args["tendrils"][1]
    assert bus is get_telemetry_bus() is given["telemetry_bus"] and topology is given["topology"]
    assert topology.nodes


@pytest.mark.parametrize("broken", [{"fails": True}, {"hangs": True}])
def test_one_that_does_not_start_is_stopped_and_the_other_runs(world, monkeypatch, broken) -> None:
    world.host = _Observer(**broken)
    asked = []
    wait_for = asyncio.wait_for

    async def counted(awaitable, timeout):
        asked.append(timeout)
        return await wait_for(awaitable, timeout)
    monkeypatch.setattr(ko.asyncio, "wait_for", counted)
    host, tendrils = asyncio.run(ko.start_kernel_observers())
    assert asked == [0.05, 0.05, 0.05]          # the policy's budget: start, its stop, the other's start
    assert host is None and world.host.stopped
    assert tendrils is world.tendrils and tendrils.started


def test_a_stop_that_fails_too_does_not_reach_the_boot(world) -> None:
    async def stop():
        raise OSError("gone")
    world.host = _Observer(fails=True)
    world.host.stop = stop
    assert asyncio.run(ko.start_kernel_observers()) == (None, world.tendrils)


def test_one_that_cannot_be_made_is_none(world, monkeypatch) -> None:
    from backend.core.topology import macos_host_observer

    def refuse(*_a, **_k):
        raise RuntimeError("no such platform")
    monkeypatch.setattr(macos_host_observer, "MacOSHostObserver", refuse)
    assert asyncio.run(ko.start_kernel_observers()) == (None, world.tendrils)
