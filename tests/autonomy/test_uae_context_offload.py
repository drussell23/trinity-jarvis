"""The screen-context sampler stops eating the event loop.

`StallSampler` dumped the main thread while the loop was provably wedged.
Across 24 captures this module held it in 8 — the single largest share::

    subprocess.run -> communicate -> selectors.select
    uae_context_manager.py:394 in _get_cursor_position
    uae_context_manager.py:319 in _capture_screen_state
    uae_context_manager.py:282 in _update_context
    asyncio/events.py:84 in _run              <- ON the loop

Every one of those call sites was ALREADY `async def`. That is the whole
lesson: a coroutine that calls `subprocess.run` blocks the loop for exactly
as long as the child runs — here an `osascript` that launches a Python
interpreter to import Quartz, and a `screencapture` with a 5s timeout.

These tests assert the PROPERTY (the loop keeps breathing) rather than the
refactor, so a future change that reintroduces blocking fails here even if it
keeps the helper's name.
"""
from __future__ import annotations

import asyncio
import time

import pytest

from backend.autonomy import uae_context_manager as uae


async def _loop_responsiveness(during, *, ticks=40, gap=0.01):
    """Run *during* while sampling how late the loop's own ticks are.

    Returns the worst delay between scheduled 10ms ticks. On a healthy loop
    this stays near `gap`; a blocked loop shows the full block duration.
    """
    worst = 0.0

    async def _ticker():
        nonlocal worst
        for _ in range(ticks):
            t0 = time.monotonic()
            await asyncio.sleep(gap)
            worst = max(worst, time.monotonic() - t0)

    ticker = asyncio.create_task(_ticker())
    await during
    ticker.cancel()
    try:
        await ticker
    except asyncio.CancelledError:
        pass
    return worst


class TestBlockingWorkLeavesTheLoop:
    async def test_a_slow_blocking_call_does_not_stall_the_loop(self):
        """THE regression, in miniature: 300ms of blocking work must not
        cost the loop 300ms of responsiveness."""
        def _blocks():
            time.sleep(0.3)
            return "done"

        worst = await _loop_responsiveness(uae._off_loop(_blocks))
        assert worst < 0.15, f"loop was blocked for {worst:.3f}s"

    async def test_the_result_still_comes_back(self):
        assert await uae._off_loop(lambda: 21 * 2) == 42

    async def test_an_exception_becomes_None_not_a_crash(self, caplog):
        """A screen-context probe must never take down the loop it was moved
        off of — and must not fail silently either."""
        def _boom():
            raise RuntimeError("osascript exploded")

        with caplog.at_level("DEBUG"):
            assert await uae._off_loop(_boom) is None
        assert any("failed" in r.message for r in caplog.records)

    async def test_cancellation_is_not_swallowed_by_the_wrapper(self, monkeypatch):
        """Swallowing CancelledError is how a task becomes unkillable.

        Asserted against OUR wrapper, not against thread-pool semantics: a
        `run_in_executor` future whose work has already begun cannot be
        cancelled, so a test that races the worker measures scheduling luck
        rather than the contract. What is ours to guarantee is that
        `_off_loop` re-raises CancelledError instead of folding it into the
        `except Exception -> None` path that every other failure takes.
        """
        async def _cancelled(*_a, **_k):
            raise asyncio.CancelledError()

        monkeypatch.setattr(
            "backend.core.async_offload.call_off_loop", _cancelled)
        with pytest.raises(asyncio.CancelledError):
            await uae._off_loop(lambda: "never reached")

    async def test_an_ordinary_error_is_still_absorbed(self, monkeypatch):
        """The other half of the same contract: everything that is NOT a
        cancellation becomes None, so a failed probe cannot kill the loop."""
        async def _boom(*_a, **_k):
            raise RuntimeError("worker exploded")

        monkeypatch.setattr(
            "backend.core.async_offload.call_off_loop", _boom)
        assert await uae._off_loop(lambda: "x") is None

    async def test_it_degrades_to_inline_rather_than_failing(self, monkeypatch):
        """Fail-open: a missing offload helper must not break context
        capture. Better a brief stall than a blind organism."""
        import builtins
        real = builtins.__import__

        def _no_offload(name, *a, **k):
            if "async_offload" in name:
                raise ImportError("simulated")
            return real(name, *a, **k)

        monkeypatch.setattr(builtins, "__import__", _no_offload)
        assert await uae._off_loop(lambda: "still works") == "still works"


class TestTheContextComesFromTheDesktopWatch:
    """The front app and window are macOS's notifications (backend.core.
    desktop_watch), the cursor one call to the CGEvent worker -- no
    ``osascript``, no Python interpreter started for the cursor, and no
    full-screen PNG every 2 s that nothing read (2026-11-13)."""

    @staticmethod
    def _live(monkeypatch, state):
        from backend.core import desktop_watch as dw
        watch = dw.DesktopWatch()
        watch.state, watch._live = state, True
        monkeypatch.setattr(dw, "_WATCH", watch)
        return watch

    async def test_the_window_is_the_watchs_and_no_process_is_run(self, monkeypatch):
        from backend.core import desktop_watch as dw
        import backend.core.bounded_subprocess as bsp

        self._live(monkeypatch, dw.DesktopState(app="Notes", window="Shopping", frame=(10, 20, 800, 600)))
        monkeypatch.setattr(bsp, "run_bounded", lambda *a, **k: pytest.fail("a process was run"))
        app, window, bounds = await uae.UAEContextManager()._get_active_window_info()
        assert (app, window) == ("Notes", "Shopping")
        assert bounds == {"x": 10, "y": 20, "width": 800, "height": 600}

    async def test_the_cursor_is_one_call_to_the_worker(self, monkeypatch):
        from backend.ghost_hands import silent_actuator as sa
        asked = []

        class Actuator:
            async def request(self, cmd, **_k):
                asked.append(cmd)
                return {"ok": True, "x": 512, "y": 300}
        monkeypatch.setattr(sa.SilentActuator, "get_instance", classmethod(lambda cls: Actuator()))
        assert await uae.UAEContextManager()._get_cursor_position() == (512, 300)
        assert asked == [{"cmd": "cursor"}]

    async def test_the_screen_is_not_photographed(self, monkeypatch):
        from backend.core import desktop_watch as dw
        import backend.core.bounded_subprocess as bsp

        self._live(monkeypatch, dw.DesktopState(app="Notes", window="A", frame=(0, 0, 1, 1)))
        ran = []
        monkeypatch.setattr(bsp, "run_bounded", lambda cmd, **k: ran.append(cmd))
        manager = uae.UAEContextManager()
        monkeypatch.setattr(manager, "_get_cursor_position", lambda: asyncio.sleep(0, (0, 0)))
        state = await manager._capture_screen_state()
        assert state.active_app == "Notes" and state.screen_hash and not ran
        assert not hasattr(uae.UAEContextManager, "_capture_screenshot_blocking")

    async def test_an_update_waits_for_a_desktop_change_not_a_timer(self, monkeypatch):
        from backend.core import desktop_watch as dw

        watch = self._live(monkeypatch, dw.DesktopState(app="Notes"))
        monkeypatch.setattr(watch, "start", lambda: True)
        manager = uae.UAEContextManager()
        updates = []

        async def update():
            updates.append(watch.state.app)
        monkeypatch.setattr(manager, "_update_context", update)
        task = asyncio.ensure_future(manager._update_loop())
        await asyncio.sleep(0.2)
        assert updates == ["Notes"]                        # once, then it waits (update_interval is 2 s)
        watch.state = dw.DesktopState(app="Mail")
        watch._deliver(dw.DesktopEvent(dw.APP_ACTIVATED, watch.state, None))
        await asyncio.sleep(0.05)
        task.cancel()
        assert updates == ["Notes", "Mail"]


class TestTheSameTrapInTheYabaiHealthMonitor:
    """Found by the same sweep: `_check_service_running` shells out to
    `yabai -m query` with a 3s timeout and was called directly from the
    periodic monitor. `ensure_running_async` already offloaded its own probe;
    this path did not — which is why only the periodic one showed up in the
    dumps."""

    async def test_a_blocking_probe_does_not_stall_the_loop(self):
        from backend.vision.yabai_space_detector import _yabai_off_loop

        def _blocks():
            time.sleep(0.3)
            return True

        worst = await _loop_responsiveness(_yabai_off_loop(_blocks))
        assert worst < 0.15, f"loop was blocked for {worst:.3f}s"

    async def test_a_failed_probe_is_None_not_False(self):
        """A probe that could not RUN is not evidence the service STOPPED —
        returning False there would trigger spurious auto-recovery."""
        from backend.vision.yabai_space_detector import _yabai_off_loop

        def _boom():
            raise RuntimeError("yabai missing")

        assert await _yabai_off_loop(_boom) is None
