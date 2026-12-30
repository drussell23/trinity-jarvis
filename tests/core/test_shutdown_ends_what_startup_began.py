"""A Ctrl+C during startup ends the boot's work before stopping it (2026-11-14 23:32).

* The Trinity phase runs as its own task behind a shield; cancelling startup
  did not end it, so it started J-Prime after Trinity had been stopped.
  ``_stop_trinity`` ends it first.
* The emergency shutdown's final drain gathered the lifecycle task -- the one
  awaiting the shutdown -- so it waited on itself, then cancelled it.
* A shutdown that runs long says what it is waiting on (its step timeouts
  are DEBUG; the terminal said nothing for a minute)."""
from __future__ import annotations

import asyncio
import types
from pathlib import Path

import pytest

us = pytest.importorskip("unified_supervisor")


def _kernel():
    kernel = object.__new__(us.JarvisSystemKernel)
    logged = []
    kernel.logger = types.SimpleNamespace(
        error=logged.append, info=logged.append, warning=lambda m, *a: logged.append(m % a if a else m),
        debug=lambda *a, **k: None)
    kernel._trinity = None
    kernel._trinity_phase_task = None
    return kernel, logged


def test_the_trinity_phase_ends_before_its_components_are_stopped(monkeypatch):
    kernel, logged = _kernel()
    order = []

    class Trinity:
        async def tiered_stop(self, timeout):
            order.append(("stop", kernel._trinity_phase_task.done()))

    async def phase():
        try:
            await asyncio.get_running_loop().create_future()      # still starting siblings
        except asyncio.CancelledError:
            order.append(("phase ended", True))
            raise

    async def main():
        kernel._trinity = Trinity()
        kernel._trinity_phase_task = asyncio.ensure_future(phase())
        await asyncio.sleep(0)
        await kernel._stop_trinity()

    asyncio.run(main())
    assert order == [("phase ended", True), ("stop", True)]


def test_a_finished_phase_is_left_alone():
    kernel, _ = _kernel()
    stopped = []

    class Trinity:
        async def tiered_stop(self, timeout):
            stopped.append(timeout)

    async def main():
        kernel._trinity = Trinity()
        kernel._trinity_phase_task = asyncio.ensure_future(asyncio.sleep(0))
        await kernel._trinity_phase_task
        await kernel._stop_trinity()

    asyncio.run(main())
    assert len(stopped) == 1 and stopped[0] > 0


def test_both_shutdown_paths_stop_trinity_the_one_way():
    src = Path(us.__file__).read_text(encoding="utf-8")
    assert src.count("await self._stop_trinity()") == 2
    # The kernel's Trinity is stopped only inside _stop_trinity (the phase's
    # own cleanup after a failed start stops the integrator it made).
    assert src.count("self._trinity.tiered_stop(") == 1


def test_the_final_drain_spares_the_task_awaiting_the_shutdown():
    src = Path(us.__file__).read_text(encoding="utf-8")
    body = src[src.index("    async def _emergency_shutdown("):]
    drain = body[body.index("Phase 1: Cooperative drain") - 1200:body.index("Phase 1: Cooperative drain")]
    assert "spared = self._tasks_the_shutdown_needs()" in drain and "task not in spared" in drain
    # ...and what that set holds is in one place (tests/core/test_stop_steps.py runs it).
    needs = src[src.index("    def _tasks_the_shutdown_needs("):]
    needs = needs[:needs.index("\n    def ", 10)]
    assert '"_lifecycle_task"' in needs and "_shutdown_awaiters" in needs


def test_a_slow_shutdown_says_what_it_is_waiting_on(monkeypatch):
    monkeypatch.setenv("JARVIS_FINALLY_SHUTDOWN_TIMEOUT", "5")
    monkeypatch.setenv("JARVIS_SHUTDOWN_REPORTS", "50")             # every 0.1 s
    kernel, logged = _kernel()

    async def infrastructure_cleanup():
        await asyncio.sleep(0.35)

    async def main():
        task = asyncio.ensure_future(infrastructure_cleanup())
        await kernel._report_slow_shutdown(task)

    asyncio.run(main())
    reports = [m for m in logged if "Still shutting down" in str(m)]
    assert 2 <= len(reports) <= 4
    assert "infrastructure_cleanup" in reports[0]
