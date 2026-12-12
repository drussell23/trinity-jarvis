"""The 12.16 s freeze of 2026-12-02 (19:08:17), and the witness that missed it.

* The loop's thread was in ``file_watch``'s reader callback, inside
  ``FileWatch.drain``: the callback took the kqueue's events AND re-armed on
  the loop -- ``exists`` / ``stat`` / ``open`` of every watched file and its
  directories, under ~950 page-ins/s -- and took events in a loop that a file
  written faster than it is drained never ends. Now the loop only wakes; the
  drain runs off it, in one call bounded by what is watched.
* ``StallSampler`` had spent its budget (8 in 900 s) on 0.5-2.4 s stalls by
  19:04:30, so the worst stall of the session had no stack; and its counter
  read "dump 9/8". Now a stall bad enough by the policy's multiple and floor
  is captured past the budget, and the counter never claims more than it has.
"""
from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path
from typing import Any, List

import pytest

from backend.core import file_watch
from backend.hud import stall_sampler as st

needs_kqueue = pytest.mark.skipif(not file_watch.available(), reason="kqueue is macOS/BSD")


def append(path: Path, text: str = "x\n") -> None:
    with open(path, "a") as fh:
        fh.write(text)


# -- file_watch: the loop only wakes ------------------------------------------------------------------

@needs_kqueue
def test_a_drain_ends_while_its_file_is_still_being_written(tmp_path):
    """The old drain looped until the queue was empty: a file written faster
    than it is drained (another process, appending without pause) kept it
    looping for as long as the writing lasted."""
    import subprocess
    import sys
    path = tmp_path / "busy.log"
    path.write_text("")
    writer = subprocess.Popen([sys.executable, "-c", (
        "import os, sys, time\n"
        "fd = os.open(sys.argv[1], os.O_WRONLY | os.O_APPEND)\n"
        "end = time.monotonic() + 3.0\n"
        "while time.monotonic() < end:\n"
        "    os.write(fd, b'x')\n"), str(path)])
    try:
        with file_watch.FileWatch([path]) as watch:
            deadline = time.monotonic() + 2.0
            while path.stat().st_size == 0 and time.monotonic() < deadline:
                time.sleep(0.01)                            # the writer is writing
            real_kq, takes = watch._kq, []

            class Counted:
                """The watch's kqueue, counting the calls that TAKE events."""
                def control(self, changes: Any, maxevents: int, timeout: Any) -> Any:
                    if changes is None:
                        takes.append(maxevents)
                    return real_kq.control(changes, maxevents, timeout)

                def __getattr__(self, name: str) -> Any:
                    return getattr(real_kq, name)
            watch._kq = Counted()
            started = time.monotonic()
            assert watch.drain() is True
            took = time.monotonic() - started
            watch._kq = real_kq
    finally:
        writer.kill()
        writer.wait()
    # Measured against the old loop on this Mac: 6,000-15,000 takes and 20-50 ms
    # per drain against one writer; it ends only when the writer is descheduled.
    assert len(takes) == 1, f"{len(takes)} takes in one drain"
    assert takes[0] == 2                                   # at most one event per watch: the file and its directory
    assert took < 0.5, f"drain ran {took:.2f}s while the file was written"


@needs_kqueue
def test_no_filesystem_work_of_a_follower_runs_on_the_loop(tmp_path, monkeypatch):
    path = tmp_path / "state.json"
    path.write_text("{}")
    on_loop: List[bool] = []
    real_arm = file_watch.FileWatch._arm

    def arm(self: Any) -> None:
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        real_arm(self)
    monkeypatch.setattr(file_watch.FileWatch, "_arm", arm)

    async def go() -> int:
        seen = 0
        follower = file_watch.follow([path])
        async for _ in follower:
            seen += 1
            if seen == 1:
                append(path)
            else:
                await follower.aclose()
                return seen
        return seen
    assert asyncio.run(asyncio.wait_for(go(), 10)) == 2
    assert on_loop and not any(on_loop)                    # construct and every re-arm: off the loop


@needs_kqueue
def test_a_slow_rearm_never_stalls_the_loop(tmp_path, monkeypatch):
    """Re-arming under paging can take seconds; the loop keeps ticking."""
    path = tmp_path / "grant.json"
    path.write_text("{}")
    real_arm = file_watch.FileWatch._arm
    armed = []

    def slow_arm(self: Any) -> None:
        if armed:                                          # the construction's arm is quick; re-arms are slow
            time.sleep(0.6)
        armed.append(True)
        real_arm(self)
    monkeypatch.setattr(file_watch.FileWatch, "_arm", slow_arm)

    async def go() -> float:
        worst = 0.0
        done = asyncio.Event()

        async def ticker() -> None:
            nonlocal worst
            last = time.monotonic()
            while not done.is_set():
                await asyncio.sleep(0.02)
                now = time.monotonic()
                worst = max(worst, now - last)
                last = now

        async def follower() -> None:
            seen = 0
            async for _ in file_watch.follow([path]):
                seen += 1
                if seen == 1:
                    append(path)
                else:
                    break
            done.set()
        await asyncio.gather(ticker(), follower())
        return worst
    worst = asyncio.run(asyncio.wait_for(go(), 10))
    assert len(armed) >= 2 and worst < 0.3, f"the loop went {worst:.2f}s without a tick"


@needs_kqueue
def test_changed_says_true_for_a_change_and_closes_its_watch(tmp_path, monkeypatch):
    path = tmp_path / "ledger.jsonl"
    path.write_text("")
    made: List[Any] = []
    real = file_watch.FileWatch
    monkeypatch.setattr(file_watch, "FileWatch", lambda p: made.append(real(p)) or made[-1])

    async def go() -> bool:
        waiter = asyncio.ensure_future(file_watch.changed([path]))
        await asyncio.sleep(0.1)
        append(path)
        return await asyncio.wait_for(waiter, 5)
    assert asyncio.run(go()) is True and made[0]._closed is True


@needs_kqueue
def test_a_wake_with_nothing_to_take_is_not_a_change(tmp_path, monkeypatch):
    """Readable but drained to nothing (another reader took it): keep waiting."""
    path = tmp_path / "f"
    path.write_text("")
    answers = iter([False, True])
    monkeypatch.setattr(file_watch.FileWatch, "drain", lambda self: next(answers))

    async def go() -> bool:
        waiter = asyncio.ensure_future(file_watch.changed([path]))
        await asyncio.sleep(0.05)
        append(path)
        await asyncio.sleep(0.1)
        append(path)
        return await asyncio.wait_for(waiter, 5)
    assert asyncio.run(go()) is True


@needs_kqueue
def test_cancelling_during_a_drain_still_closes_the_watch(tmp_path, monkeypatch):
    path = tmp_path / "f"
    path.write_text("")
    made: List[Any] = []
    real = file_watch.FileWatch
    monkeypatch.setattr(file_watch, "FileWatch", lambda p: made.append(real(p)) or made[-1])
    in_drain = threading.Event()
    real_drain = real.drain

    def slow_drain(self: Any) -> bool:
        in_drain.set()
        time.sleep(0.3)
        return real_drain(self)
    monkeypatch.setattr(real, "drain", slow_drain)

    async def go() -> None:
        waiter = asyncio.ensure_future(file_watch.changed([path]))
        await asyncio.sleep(0.05)
        append(path)
        while not in_drain.is_set():
            await asyncio.sleep(0.01)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        for _ in range(100):                               # the shielded close finishes off the loop
            if made[0]._closed:
                return
            await asyncio.sleep(0.02)
    asyncio.run(go())
    assert made[0]._closed is True


@needs_kqueue
def test_a_closed_watch_drains_nothing_and_closing_twice_is_harmless(tmp_path):
    path = tmp_path / "f"
    path.write_text("")
    watch = file_watch.FileWatch([path])
    watch.close()
    watch.close()
    assert watch.drain() is False
    watch.set_paths([path])                                # no effect on a closed watch
    assert watch.watched() == []


# -- the sampler: the worst stall always has a stack ---------------------------------------------------

def _sampler(monkeypatch, *, cap: int = 2, window: Any = 900.0, rule: Any = (2.0, 5.0)):
    monkeypatch.setattr(st, "max_dumps", lambda: cap)
    monkeypatch.setattr(st, "dump_window_s", lambda: window)
    monkeypatch.setattr(st, "escalation", lambda: rule)
    monkeypatch.setattr(st, "trigger_s", lambda: 0.5)
    monkeypatch.setattr(st, "min_gap_s", lambda: 1.0)
    monkeypatch.setattr(st, "severe_stall_s", lambda: None)
    return st.StallSampler()


def _once(held: Any, monkeypatch, *, stale_for: float) -> List[float]:
    """One pass of the sampler over a loop wedged *stale_for* seconds now."""
    captured: List[float] = []
    beat = time.monotonic() - stale_for
    monkeypatch.setattr(held, "_heartbeat", lambda: beat)
    monkeypatch.setattr(held, "_capture", captured.append)
    monkeypatch.setattr(held, "_host_is_waking", lambda: False)
    waits = iter([False, True])
    monkeypatch.setattr(held._stop, "wait", lambda _interval: next(waits))
    held._run()
    return captured


def _spent_on(held: Any, lags: List[float]) -> None:
    now = time.monotonic()
    held._dumped_at = [now - 100.0 - i for i in range(len(lags))]
    held._lag_at = dict(zip(held._dumped_at, lags))
    held._dumps = len(lags)
    held._last_dump = now - 50.0


def test_the_live_freeze_is_captured_past_the_spent_budget(monkeypatch):
    held = _sampler(monkeypatch)
    _spent_on(held, [2.41, 0.6])
    assert _once(held, monkeypatch, stale_for=12.16) == [pytest.approx(12.16, abs=0.5)]
    assert "past the cap of 2 in 900 s" in held._label_next and "capture 3 of this run" in held._label_next


def test_a_stall_below_the_floor_or_the_multiple_waits_for_the_budget(monkeypatch):
    held = _sampler(monkeypatch)
    _spent_on(held, [2.41, 0.6])
    assert _once(held, monkeypatch, stale_for=4.0) == []           # under the 5 s floor
    held = _sampler(monkeypatch)
    _spent_on(held, [3.0, 0.6])
    assert _once(held, monkeypatch, stale_for=5.5) == []           # over the floor, under 2 x 3.0


def test_escalations_stay_few_each_must_beat_the_last_by_the_multiple(monkeypatch):
    held = _sampler(monkeypatch)
    _spent_on(held, [2.41, 0.6])
    assert len(_once(held, monkeypatch, stale_for=12.16)) == 1
    held._last_dump -= 50.0                                        # past the gap: only the budget decides
    assert _once(held, monkeypatch, stale_for=15.0) == []          # needs 2 x 12.16
    assert len(_once(held, monkeypatch, stale_for=25.0)) == 1


def test_without_the_policy_there_is_no_escalation(monkeypatch):
    held = _sampler(monkeypatch, rule=None)
    _spent_on(held, [2.41, 0.6])
    assert _once(held, monkeypatch, stale_for=60.0) == []


def test_a_multiple_that_would_not_bound_escalation_is_refused(monkeypatch):
    values = {"stall_escalation_multiple": 1.0, "stall_escalation_floor_s": 5.0}
    monkeypatch.setattr(st, "_startup_policy", lambda key: values.get(key))
    assert st.escalation() is None
    values["stall_escalation_multiple"] = 2.0
    assert st.escalation() == (2.0, 5.0)
    values["stall_escalation_floor_s"] = None
    assert st.escalation() is None


def test_the_counter_never_says_more_dumps_than_the_budget(monkeypatch):
    """dump 9/8: the run's count over the window's budget."""
    held = _sampler(monkeypatch, cap=8)
    held._dumps = 12                                               # this run took 12 ...
    now = time.monotonic()
    held._dumped_at = [now - 10.0, now - 20.0]                     # ... 2 of them in the window
    held._lag_at = {}
    held._last_dump = now - 50.0
    assert len(_once(held, monkeypatch, stale_for=1.0)) == 1
    assert held._label_next == "3/8 in 900 s"


def test_with_no_window_the_counter_is_the_runs(monkeypatch):
    held = _sampler(monkeypatch, cap=8, window=None)
    held._dumps = 3
    held._last_dump = time.monotonic() - 50.0
    assert len(_once(held, monkeypatch, stale_for=1.0)) == 1
    assert held._label_next == "4/8"


def test_the_dump_header_and_log_carry_the_same_honest_count(monkeypatch, tmp_path, caplog):
    held = _sampler(monkeypatch, cap=8)
    monkeypatch.setenv(st.ENV_DUMP_PATH, str(tmp_path / "stalls.log"))
    monkeypatch.setattr(held, "_keep_stall", lambda _s: None)
    held._label_next = "past the cap of 8 in 900 s, the worst stall yet: capture 14 of this run"
    with caplog.at_level("WARNING", logger=st.logger.name):
        held._capture(12.16)
    text = (tmp_path / "stalls.log").read_text()
    assert "STALL DUMP past the cap of 8 in 900 s, the worst stall yet" in text
    assert "(dump past the cap of 8 in 900 s" in caplog.text


def test_the_window_forgets_the_lags_of_dumps_that_left_it(monkeypatch):
    held = _sampler(monkeypatch, cap=2, window=100.0)
    held._dumped_at = [10.0, 60.0]
    held._lag_at = {10.0: 30.0, 60.0: 1.0}
    assert held._spent(150.0) == 1 and held._lag_at == {60.0: 1.0}
    assert held._escalates(5.0) is True                             # 30 s left the window: worst is 1.0


def test_the_shipped_policy_captures_the_live_freeze():
    rule = st.escalation()
    assert rule is not None
    multiple, floor = rule
    assert 12.16 >= max(floor, multiple * 2.41)                     # the session's worst before it: 2.41 s


def test_an_escalation_does_not_make_the_cap_be_said_again(monkeypatch, caplog):
    """The cap is said once while it holds; a capture past it does not reset that."""
    held = _sampler(monkeypatch)
    _spent_on(held, [2.41, 0.6])
    with caplog.at_level("WARNING", logger=st.logger.name):
        assert _once(held, monkeypatch, stale_for=3.0) == []           # capped: said
        held._last_dump -= 50.0
        assert len(_once(held, monkeypatch, stale_for=12.16)) == 1     # escalated
        held._last_dump -= 50.0
        assert _once(held, monkeypatch, stale_for=3.0) == []           # capped again: not said again
    assert caplog.text.count("dump cap (2 in 900 s) reached") == 1



def _on_loop_recorder(monkeypatch) -> List[bool]:
    on_loop: List[bool] = []
    real_arm = file_watch.FileWatch._arm

    def arm(self: Any) -> None:
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        real_arm(self)
    monkeypatch.setattr(file_watch.FileWatch, "_arm", arm)
    return on_loop


@needs_kqueue
def test_no_filesystem_work_of_a_single_wait_runs_on_the_loop(tmp_path, monkeypatch):
    path = tmp_path / "ledger.jsonl"
    path.write_text("")
    on_loop = _on_loop_recorder(monkeypatch)

    async def go() -> bool:
        waiter = asyncio.ensure_future(file_watch.changed([path]))
        await asyncio.sleep(0.1)
        append(path)
        return await asyncio.wait_for(waiter, 5)
    assert asyncio.run(go()) is True
    assert len(on_loop) >= 2 and not any(on_loop)        # construct and the re-arm after the change


@needs_kqueue
def test_a_wake_with_nothing_to_take_does_not_end_a_single_wait(tmp_path, monkeypatch):
    path = tmp_path / "f"
    path.write_text("")
    real_drain = file_watch.FileWatch.drain
    calls: List[int] = []

    def drain(self: Any) -> bool:
        """Takes the events, but the first time says nothing changed (another reader took them)."""
        took = real_drain(self)
        calls.append(1)
        return took and len(calls) > 1
    monkeypatch.setattr(file_watch.FileWatch, "drain", drain)

    async def go() -> tuple:
        waiter = asyncio.ensure_future(file_watch.changed([path]))
        await asyncio.sleep(0.05)
        append(path)
        await asyncio.sleep(0.2)
        early = waiter.done()
        append(path)
        return early, await asyncio.wait_for(waiter, 5)
    early, result = asyncio.run(go())
    assert early is False and result is True


@needs_kqueue
def test_a_wake_with_nothing_to_take_does_not_wake_a_follower(tmp_path, monkeypatch):
    path = tmp_path / "f"
    path.write_text("")
    real_drain = file_watch.FileWatch.drain
    calls: List[int] = []

    def drain(self: Any) -> bool:
        """Takes the events, but the first time says nothing changed (another reader took them)."""
        took = real_drain(self)
        calls.append(1)
        return took and len(calls) > 1
    monkeypatch.setattr(file_watch.FileWatch, "drain", drain)

    async def go() -> tuple:
        yields: List[float] = []

        async def run() -> None:
            async for _ in file_watch.follow([path]):
                yields.append(time.monotonic())
                if len(yields) == 2:
                    return
        task = asyncio.ensure_future(run())
        await asyncio.sleep(0.05)
        append(path)
        await asyncio.sleep(0.2)
        early = len(yields)
        append(path)
        await asyncio.wait_for(task, 5)
        return early, len(yields)
    early, total = asyncio.run(go())
    assert early == 1 and total == 2                       # only the first look, then the real change


@needs_kqueue
def test_a_follower_closed_after_waiting_leaves_no_reader(tmp_path):
    path = tmp_path / "f"
    path.write_text("")

    async def go() -> bool:
        loop = asyncio.get_running_loop()
        follower = file_watch.follow([path])
        await follower.__anext__()
        nxt = asyncio.ensure_future(follower.__anext__())
        await asyncio.sleep(0.05)
        append(path)
        await asyncio.wait_for(nxt, 5)                     # it has waited on the descriptor once
        fd = None
        frame = follower.ag_frame
        if frame is not None:
            fd = frame.f_locals["watch"].fileno()
        await follower.aclose()
        return fd is not None and loop.remove_reader(fd)    # True only if a reader was left behind
    assert asyncio.run(go()) is False


@needs_kqueue
def test_a_close_still_queued_when_its_caller_is_cancelled_again_still_runs(tmp_path, monkeypatch):
    """The off-loop pool may be busy: the close waits its turn. A second
    cancel then must not cancel the close itself, or the watch leaks."""
    from backend.core import async_offload
    path = tmp_path / "f"
    path.write_text("")
    gate = asyncio.Event()
    real = async_offload.call_off_loop

    async def queued(fn: Any, *args: Any) -> Any:
        if getattr(fn, "__name__", "") == "close":
            await gate.wait()                              # still queued behind other work
        return await real(fn, *args)
    monkeypatch.setattr(async_offload, "call_off_loop", queued)
    made: List[Any] = []
    cls = file_watch.FileWatch
    monkeypatch.setattr(file_watch, "FileWatch", lambda p: made.append(cls(p)) or made[-1])

    async def go() -> bool:
        waiter = asyncio.ensure_future(file_watch.changed([path]))
        await asyncio.sleep(0.05)
        waiter.cancel()
        await asyncio.sleep(0.01)
        waiter.cancel()                                    # cancelled again while the close is queued
        with pytest.raises(asyncio.CancelledError):
            await waiter
        gate.set()
        for _ in range(100):
            if made[0]._closed:
                return True
            await asyncio.sleep(0.02)
        return False
    assert asyncio.run(go()) is True


@needs_kqueue
def test_a_close_during_a_rearm_waits_for_it_and_leaves_nothing_open(tmp_path, monkeypatch):
    path = tmp_path / "f"
    path.write_text("")
    watch = file_watch.FileWatch([path])
    real_arm = file_watch.FileWatch._arm
    entered = threading.Event()

    def slow_arm(self: Any) -> None:
        entered.set()
        time.sleep(0.2)
        real_arm(self)
    monkeypatch.setattr(file_watch.FileWatch, "_arm", slow_arm)
    errors: List[BaseException] = []

    def rearm() -> None:
        try:
            watch.set_paths([path, tmp_path / "g"])
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)
    t = threading.Thread(target=rearm)
    t.start()
    entered.wait(2)
    watch.close()
    t.join(5)
    assert errors == [] and watch.watched() == []
