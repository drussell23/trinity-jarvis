"""The visual browser agent notices when its browser has gone
(backend/neural_mesh/agents/visual_browser_agent.py).

2026-11-17: a Chrome launched through Playwright ended in SIGTRAP 30 s after
it started. The agent kept the dead browser as its own, so every later task
failed on a closed browser and nothing said why. Playwright here is a
stand-in: nothing is started.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import types
from typing import Any, List

import pytest

from backend.neural_mesh.agents.visual_browser_agent import VisualBrowserAgent


class FakeBrowser:
    def __init__(self) -> None:
        self.connected = True
        self.closed = False
        self._gone: List[Any] = []

    def is_connected(self) -> bool:
        return self.connected

    def on(self, event: str, handler) -> None:
        assert event == "disconnected"
        self._gone.append(handler)

    def end(self) -> None:                  # Playwright fires "disconnected" however it ends
        self.connected = False
        for handler in self._gone:
            handler(self)

    def crash(self) -> None:
        self.end()

    async def close(self) -> None:
        self.closed = True
        if self.connected:
            self.end()


class FakePlaywright:
    def __init__(self, world: "World") -> None:
        self.stopped = False
        self.chromium = types.SimpleNamespace(launch=self._launch)
        self._world = world

    async def _launch(self, **kwargs) -> FakeBrowser:
        browser = FakeBrowser()
        self._world.browsers.append(browser)
        return browser

    async def stop(self) -> None:
        self.stopped = True


class World:
    def __init__(self) -> None:
        self.drivers: List[FakePlaywright] = []
        self.browsers: List[FakeBrowser] = []

    def async_playwright(self):
        world = self

        class Starter:
            async def start(self) -> FakePlaywright:
                driver = FakePlaywright(world)
                world.drivers.append(driver)
                return driver
        return Starter()


@pytest.fixture
def world(monkeypatch):
    w = World()
    monkeypatch.setitem(sys.modules, "playwright", types.ModuleType("playwright"))
    monkeypatch.setitem(sys.modules, "playwright.async_api",
                        types.SimpleNamespace(async_playwright=w.async_playwright))
    monkeypatch.delenv("BROWSE_CDP_URL", raising=False)
    return w


def agent() -> VisualBrowserAgent:
    """The agent's browser half only: its brain and clients are not built."""
    a = object.__new__(VisualBrowserAgent)
    a._playwright, a._browser, a._browser_started, a._browser_lock = None, None, 0.0, None
    return a


def test_a_live_browser_is_reused(world):
    a = agent()

    async def scenario() -> None:
        await a._ensure_browser()
        await a._ensure_browser()
    asyncio.run(scenario())
    assert len(world.browsers) == 1 and len(world.drivers) == 1


def test_a_browser_that_died_is_reported_when_it_dies_and_replaced_at_the_next_task(world, caplog):
    a = agent()
    caplog.set_level(logging.WARNING, logger="backend.neural_mesh.agents.visual_browser_agent")

    async def scenario() -> None:
        await a._ensure_browser()
        world.browsers[0].crash()
        assert any("ended" in r.getMessage() and "unasked" in r.getMessage() for r in caplog.records)
        await a._ensure_browser()
    asyncio.run(scenario())

    assert len(world.browsers) == 2 and a._browser is world.browsers[1]
    assert world.drivers[0].stopped and not world.drivers[1].stopped   # the old driver is not left running
    assert sum("unasked" in r.getMessage() for r in caplog.records) == 1


def test_a_close_the_agent_asked_for_is_not_reported_as_a_crash(world, caplog):
    a = agent()
    caplog.set_level(logging.WARNING, logger="backend.neural_mesh.agents.visual_browser_agent")

    async def scenario() -> None:
        await a._ensure_browser()
        await a.cleanup()
    asyncio.run(scenario())

    assert world.browsers[0].closed and world.drivers[0].stopped
    assert a._browser is None and a._playwright is None              # it holds nothing after a close
    assert not any("unasked" in r.getMessage() for r in caplog.records)
