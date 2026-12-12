"""The boot never waits on what it says, never on itself, and a stalled boot
names what it waited on (2026-11-25 10:52-10:57 boot hang, PR 1).

* 10:52:16 -- the intelligence phase finished in 13.5 s; the boot then
  awaited its own tier announcement behind the speech gate, held by a line
  that never ended, until the 300 s phase-hold hard cap killed it.
* The GCP VM check, a background task, marked "activity" with no stage and so
  kept the intelligence phase looking active the whole time.
* ``startup_state_machine`` held its lock and awaited ``transition_to``,
  which took it again: the boot whose last pending component completed
  waited on itself.
* The stall sampler skipped the 5.85 s freeze at 10:52:04-10 (a 10 s gap after
  dump 1), and the hard cap named a phase, never the await.

Nothing here speaks or touches the desktop.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import time
import types
from pathlib import Path

import pytest

from backend.core import boot_narration
from backend.core import startup_state_machine as ssm
from backend.hud import stall_sampler

us = pytest.importorskip("unified_supervisor")
SUPERVISOR = Path(us.__file__).read_text(encoding="utf-8")


# ---------------------------------------------------------------- latest-wins narration
def test_an_offer_returns_at_once_and_the_line_is_said_by_the_worker():
    said = []

    async def say(text):
        said.append(text)

    async def scenario():
        channel = boot_narration.LatestWins()
        began = time.perf_counter()
        channel.offer("zone 4", say("Intelligence ready."))
        offered_in = time.perf_counter() - began
        assert said == []                                       # not said by the caller
        await asyncio.sleep(0.01)
        return offered_in, channel
    offered_in, channel = asyncio.run(scenario())
    assert said == ["Intelligence ready."] and channel.said == 1
    assert offered_in < 0.001                                   # never delays the boot by 1 ms


def test_a_newer_announcement_replaces_one_not_yet_started_and_the_old_is_closed():
    said = []

    async def scenario():
        playing = asyncio.Event()
        finish = asyncio.Event()

        async def long_line():
            said.append("first")
            playing.set()
            await finish.wait()

        async def line(text):
            said.append(text)
        channel = boot_narration.LatestWins()
        channel.offer("1", long_line())
        await playing.wait()                                    # the first is being said: never cut
        stale = [line(f"stale {n}") for n in range(3)]
        for n, coro in enumerate(stale):
            channel.offer(f"stale {n}", coro)
        channel.offer("latest", line("latest"))
        assert channel.pending == "latest"
        finish.set()
        await asyncio.sleep(0.01)
        return channel, stale
    channel, stale = asyncio.run(scenario())
    assert said == ["first", "latest"] and channel.superseded == 3
    assert all(inspect.getcoroutinestate(c) == inspect.CORO_CLOSED for c in stale)    # never "never awaited"


def test_a_line_that_fails_never_stops_the_next():
    said = []

    async def broken():
        raise RuntimeError("say failed")

    async def line(text):
        said.append(text)

    async def scenario():
        channel = boot_narration.LatestWins()
        channel.offer("broken", broken())
        await asyncio.sleep(0.01)
        channel.offer("next", line("next"))
        await asyncio.sleep(0.01)
        return channel
    channel = asyncio.run(scenario())
    assert said == ["next"] and channel.failed == 1


def test_the_worker_is_handed_over_and_ended_by_close():
    tasks = []

    async def scenario():
        channel = boot_narration.LatestWins(on_worker=tasks.append)
        channel.offer("a", asyncio.sleep(0))
        pending = asyncio.sleep(10)
        await asyncio.sleep(0.01)
        channel.offer("b", asyncio.Event().wait())
        await asyncio.sleep(0.01)
        channel.offer("c", pending)
        await channel.close()
        return channel, pending
    channel, pending = asyncio.run(scenario())
    assert len(tasks) == 1 and tasks[0].done()
    assert channel.pending is None and inspect.getcoroutinestate(pending) == inspect.CORO_CLOSED


def test_outside_a_loop_an_announcement_is_discarded_not_leaked():
    async def line():
        return None
    coro = line()
    boot_narration.LatestWins().offer("no loop", coro)
    assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED


# ---------------------------------------------------------------- the kernel never waits on it
def _kernel():
    kernel = object.__new__(us.JarvisSystemKernel)
    kernel.logger = types.SimpleNamespace(info=lambda *a, **k: None, debug=lambda *a, **k: None,
                                          warning=lambda *a, **k: None, error=lambda *a, **k: None)
    tracked = []
    kernel._track_background_task = lambda task, source="": tracked.append((source, task)) or True
    kernel._narrator = object()
    return kernel, tracked


def test_the_kernel_offers_its_narration_and_never_awaits_it():
    kernel, tracked = _kernel()

    async def scenario():
        never = asyncio.Event()

        async def hung_narration():
            await never.wait()                                  # a line behind a speaker that never frees
        began = time.perf_counter()
        await kernel._safe_narrate(hung_narration(), "zone_complete")
        returned_in = time.perf_counter() - began
        await kernel._boot_narration().close()
        return returned_in
    returned_in = asyncio.run(scenario())
    assert returned_in < 0.01 and tracked and tracked[0][0] == "boot_narration"


def test_the_tier_announcement_never_holds_the_boot_even_with_the_speaker_held(monkeypatch):
    """The exact path of 10:52:16: progressive_readiness's tier listener ->
    _narrate_tier_change -> safe_say -> the speech gate, held."""
    from backend.core.supervisor import unified_voice_orchestrator as uvo
    kernel, tracked = _kernel()

    async def scenario():
        gate = uvo.get_global_speech_gate()
        release = asyncio.Event()

        async def hold():
            async with gate.held("orchestrator startup: a line whose afplay never returns"):
                await release.wait()
        holder = asyncio.ensure_future(hold())
        await asyncio.sleep(0)
        began = time.perf_counter()
        await kernel._narrate_tier_change("Core systems are up. Still starting the rest.")
        returned_in = time.perf_counter() - began
        await kernel._boot_narration().close()
        release.set()
        await holder
        return returned_in
    assert asyncio.run(scenario()) < 0.01


def test_without_a_narrator_nothing_is_left_unawaited():
    kernel, _ = _kernel()
    kernel._narrator = None

    async def line():
        return None
    coro = line()
    asyncio.run(kernel._safe_narrate(coro, "x"))
    assert inspect.getcoroutinestate(coro) == inspect.CORO_CLOSED


# ---------------------------------------------------------------- the state machine
def _machine():
    machine = ssm.StartupStateMachine()
    return machine, [n for n in machine.components]


def test_the_last_component_completing_never_waits_on_itself():
    async def scenario():
        machine, names = _machine()
        for name in names[:-1]:
            await machine.complete_component(name)
        await asyncio.wait_for(machine.complete_component(names[-1]), timeout=3)
        return machine
    machine = asyncio.run(scenario())
    assert machine.phase == ssm.StartupPhase.FULL_MODE and machine._full_mode_event.is_set()


def test_two_last_completions_at_once_neither_deadlock_nor_transition_twice():
    events = []

    async def scenario():
        machine, names = _machine()
        machine.add_listener(lambda event: events.append(event))
        for name in names[:-2]:
            await machine.complete_component(name)
        await asyncio.wait_for(asyncio.gather(machine.complete_component(names[-2]),
                                              machine.complete_component(names[-1])), timeout=3)
        return machine
    machine = asyncio.run(scenario())
    changes = [e for e in events if e["type"] == "phase_change"]
    assert machine.phase == ssm.StartupPhase.FULL_MODE
    assert [(e["old_phase"], e["new_phase"]) for e in changes][-1][1] == ssm.StartupPhase.FULL_MODE.value
    assert sum(1 for e in changes if e["new_phase"] == ssm.StartupPhase.FULL_MODE.value) == 1


def test_a_listener_that_calls_back_into_the_machine_never_deadlocks():
    async def scenario():
        machine, names = _machine()
        seen = []

        async def listener(event):
            if event["type"] == "phase_change":
                seen.append(await asyncio.wait_for(machine.skip_component("frontend", "late"), timeout=1))
        machine.add_listener(listener)
        await asyncio.wait_for(machine.transition_to(ssm.StartupPhase.CORE_LOADING), timeout=3)
        return machine, seen
    machine, seen = asyncio.run(scenario())
    assert machine.phase == ssm.StartupPhase.CORE_LOADING and seen == [None]


def test_a_transition_to_the_phase_already_in_is_no_event():
    events = []

    async def scenario():
        machine, _ = _machine()
        machine.add_listener(lambda e: events.append(e))
        await machine.transition_to(ssm.StartupPhase.CORE_LOADING)
        await machine.transition_to(ssm.StartupPhase.CORE_LOADING)
    asyncio.run(scenario())
    assert len(events) == 1


def test_nothing_is_awaited_while_the_lock_is_held():
    tree = ast.parse(Path(ssm.__file__).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncWith) and any("_lock" in ast.unparse(i.context_expr) for i in node.items):
            awaited = [a for stmt in node.body for a in ast.walk(stmt) if isinstance(a, ast.Await)]
            assert not awaited, f"line {node.lineno} awaits under the lock"


# ---------------------------------------------------------------- the stall sampler
def _sampler(monkeypatch, *, gap=10.0, severe=2.0):
    monkeypatch.setattr(stall_sampler, "min_gap_s", lambda: gap)
    monkeypatch.setattr(stall_sampler, "severe_stall_s", lambda: severe)
    return stall_sampler.StallSampler()


def test_each_stall_is_captured_once_never_twice(monkeypatch):
    s = _sampler(monkeypatch)
    assert s._due(beat=100.0, stale_for=0.6, now=200.0)
    s._last_dump, s._last_dumped_beat = 200.0, 100.0
    assert not s._due(beat=100.0, stale_for=30.0, now=500.0)         # the same stall, however long


def test_a_severe_stall_soon_after_a_capture_is_captured_and_a_lesser_one_waits(monkeypatch):
    """10:52:01 dump 1 (0.62 s); 10:52:04-10 a 5.85 s freeze was skipped by the gap."""
    s = _sampler(monkeypatch)
    s._last_dump, s._last_dumped_beat = 200.0, 100.0
    assert s._due(beat=103.0, stale_for=5.85, now=203.0)             # severe: captured now
    assert not s._due(beat=103.0, stale_for=0.6, now=203.0)          # lesser: the gap bounds the spend
    assert s._due(beat=103.0, stale_for=0.6, now=210.5)              # after the gap: captured
    unread = _sampler(monkeypatch, severe=None)
    unread._last_dump, unread._last_dumped_beat = 200.0, 100.0
    assert not unread._due(beat=103.0, stale_for=30.0, now=203.0)    # no policy: the gap alone


def test_the_watch_records_the_stall_it_captured_and_never_captures_it_again(monkeypatch):
    """Driven through the sampler's own loop: a stall long past severe,
    whose heartbeat never moves, is captured ONCE."""
    s = _sampler(monkeypatch, gap=10.0, severe=2.0)
    beat = time.monotonic() - 60.0
    monkeypatch.setattr(stall_sampler, "trigger_s", lambda: 0.25)
    monkeypatch.setattr(s, "_heartbeat", lambda: beat)
    captured = []
    monkeypatch.setattr(s, "_capture", lambda stale_for: captured.append(stale_for))
    import threading
    runner = threading.Thread(target=s._run, daemon=True)
    runner.start()
    time.sleep(0.6)                      # several watches of the same stall
    s.stop()
    runner.join(2)
    assert len(captured) == 1 and s._last_dumped_beat == beat


def test_the_severe_threshold_comes_from_the_policy_and_its_absence_is_said(monkeypatch, caplog):
    from backend.core import policy_file
    assert stall_sampler.severe_stall_s() == policy_file.section("startup")["severe_stall_s"]
    monkeypatch.setattr(policy_file, "section", lambda name: {})
    monkeypatch.setattr(stall_sampler, "_policy_warned", {})
    with caplog.at_level("WARNING", logger="jarvis.stallsampler"):
        assert stall_sampler.severe_stall_s() is None
    assert "startup.severe_stall_s is not in the policy" in caplog.text


def test_a_capture_names_who_holds_the_speaker(monkeypatch, tmp_path):
    out = tmp_path / "loop-stalls.log"
    monkeypatch.setenv(stall_sampler.ENV_DUMP_PATH, str(out))
    monkeypatch.setattr(stall_sampler, "_HOLDERS", {"speech gate": lambda: "held by task 'x' for 9.0s (afplay)"})
    s = stall_sampler.StallSampler()
    s._dumps = 1
    s._capture(1.2)
    assert "held: speech gate: held by task 'x' for 9.0s (afplay)" in out.read_text()


def test_the_await_chain_names_what_the_stalled_boot_waits_on(monkeypatch, tmp_path):
    out = tmp_path / "loop-stalls.log"
    monkeypatch.setenv(stall_sampler.ENV_DUMP_PATH, str(out))
    monkeypatch.setattr(stall_sampler, "_HOLDERS", {"speech gate": lambda: "held by task 'speaker' for 299.9s"})

    async def narrate_tier_change(gate):
        async with gate:                                         # the wait of 10:52:16
            pass

    async def readiness_phase_end(gate):
        await narrate_tier_change(gate)

    async def scenario():
        gate = asyncio.Lock()
        await gate.acquire()
        boot = asyncio.ensure_future(readiness_phase_end(gate), )
        other = asyncio.ensure_future(asyncio.Event().wait())
        await asyncio.sleep(0.01)
        path = stall_sampler.dump_await_chain(boot, "phase hold hard cap at stage intelligence")
        boot.cancel()
        other.cancel()
        await asyncio.gather(boot, other, return_exceptions=True)
        return path
    path = asyncio.run(scenario())
    text = out.read_text()
    assert path == str(out) and "AWAIT CHAIN — phase hold hard cap at stage intelligence" in text
    assert text.index("in readiness_phase_end") < text.index("in narrate_tier_change")
    assert "held: speech gate: held by task 'speaker' for 299.9s" in text
    assert "other pending tasks" in text


def test_a_chain_never_raises_whatever_it_is_given():
    assert stall_sampler.await_chain(object()) == ["  waiting on object"]
    assert stall_sampler.await_chain(None) == []

    class Broken:
        @property
        def cr_frame(self):
            raise RuntimeError("frame gone")
    [line] = stall_sampler.await_chain(Broken())
    assert line.startswith("  (chain unreadable")


# ---------------------------------------------------------------- the kernel's own seams
def _method(name):
    tree = ast.parse(SUPERVISOR)
    return next(n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def test_every_give_up_on_the_startup_task_writes_its_await_chain_first():
    body = ast.unparse(_method("run_with_progress_aware_timeout"))
    giving_up = body.count("raise asyncio.TimeoutError(")
    assert giving_up == 5 and body.count("self._write_forensics(task,") == giving_up
    for chunk in body.split("raise asyncio.TimeoutError(")[:-1]:
        tail = chunk[chunk.rfind("self._write_forensics(task,"):]
        assert "task.cancel()" in tail                         # forensics, then the cancel, then the raise


def test_the_controller_writes_the_chain_through_the_sampler(monkeypatch):
    calls = []
    monkeypatch.setattr(stall_sampler, "dump_await_chain", lambda task, why: calls.append(why))
    controller = object.__new__(us.ProgressAwareStartupController)
    controller.logger = types.SimpleNamespace(debug=lambda *a, **k: None)
    controller._write_forensics(object(), "startup hard cap")
    assert calls == ["startup hard cap"]


def test_an_activity_mark_names_its_stage_and_the_gcp_check_has_its_own():
    signature = inspect.signature(us.JarvisSystemKernel._mark_startup_activity)
    assert signature.parameters["stage"].default is inspect.Parameter.empty
    tree = ast.parse(SUPERVISOR)
    marks = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", "") == "_mark_startup_activity" and n.args]
    assert marks and all(any(k.arg == "stage" for k in m.keywords) or len(m.args) >= 2 for m in marks)
    gcp = [m for m in marks if ast.unparse(m.args[0]) == "'gcp_verification'"]
    assert len(gcp) == 2 and all(ast.unparse(next(k.value for k in m.keywords if k.arg == "stage"))
                                 == "GCP_ACTIVITY_STAGE" for m in gcp)
    assert us.GCP_ACTIVITY_STAGE not in ("intelligence", "resources", "backend")


def test_a_background_mark_never_refreshes_the_phase_in_progress():
    kernel = object.__new__(us.JarvisSystemKernel)
    kernel._startup_activity_markers, kernel._startup_activity_sources = {}, {}
    kernel._current_startup_phase = "intelligence"
    kernel.logger = types.SimpleNamespace(debug=lambda *a, **k: None)
    kernel._mark_startup_activity("gcp_verification", stage=us.GCP_ACTIVITY_STAGE)
    kernel._mark_startup_activity("no stage", stage="")
    assert set(kernel._startup_activity_markers) == {us.GCP_ACTIVITY_STAGE}
    assert kernel._get_recent_startup_activity("intelligence", 60.0) == (0.0, "none")
