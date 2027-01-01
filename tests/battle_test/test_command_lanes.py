"""A command's lane says how it runs, from either surface (Item 5 part 2, audit 2026-12-01).

``/ask`` waits on a provider for up to 30 s inside its turn, and every line ran
in its turn: nothing typed after it ran -- ``/cancel`` included. Now control
commands run the moment they are typed, background commands (``/ask``, ``/btw``,
``/plan``, ``/goal``) run as their own task that ``/cancel`` stops, and the
rest keep their order.
"""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any, List

import pytest

from backend.core import policy_file
from backend.core.ouroboros.battle_test import command_plane as cp
from backend.core.ouroboros.battle_test.attach_session import current_session, session_scope
from backend.core.ouroboros.battle_test.harness import BattleTestHarness
from backend.core.ouroboros.battle_test.operator_input_queue import OperatorInputQueue
from backend.core.ouroboros.battle_test.serpent_flow import SerpentREPL

POLICY = {"lanes": {"control_fast": ["/cancel", "/accept", "/reject", "/risk", "/status"],
                    "background_cancellable": ["/ask", "/btw", "/plan", "/goal"]},
          "background": {"max_per_session": 2}}


@pytest.fixture
def held(monkeypatch):
    section = json.loads(json.dumps(POLICY))
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda n, *a, **k: json.loads(json.dumps(section)) if n == cp.SECTION else real(n, *a, **k))
    cp.reset_for_tests()
    yield section
    cp.reset_for_tests()


def run(coro):
    return asyncio.run(coro)


async def until(check, tries: int = 300) -> bool:
    for _ in range(tries):
        if check():
            return True
        await asyncio.sleep(0.01)
    return False


# ------------------------------------------------------------------ the policy and the lanes
def test_the_shipped_policy_holds():
    cp.reset_for_tests()
    found = cp.policy()
    assert found is not None and "/ask" in found["lanes"][cp.BACKGROUND] and "/cancel" in found["lanes"][cp.CONTROL]
    assert found["max_per_session"] >= 1


@pytest.mark.parametrize("line,lane", [
    ("/ask why is it slow", cp.BACKGROUND), ("/BTW what now", cp.BACKGROUND), ("/cancel", cp.CONTROL),
    ("/risk safe_auto", cp.CONTROL), ("/ops", cp.SERIAL), ("ask why", cp.SERIAL), ("", cp.SERIAL),
])
def test_each_command_has_its_lane(held, line, lane):
    assert cp.lane_of(line) == lane


@pytest.mark.parametrize("change", [
    {"lanes": {"control_fast": "/cancel", "background_cancellable": []}},
    {"lanes": {"control_fast": {"/cancel": True}, "background_cancellable": []}},   # a mapping, not a list
    {"lanes": {"control_fast": ["cancel"], "background_cancellable": []}},
    {"lanes": {"control_fast": ["/ask"], "background_cancellable": ["/ask"]}},
    {"lanes": {"control_fast": []}},
    {"background": {"max_per_session": 0}}, {"background": {"max_per_session": True}}, {"background": {}},
])
def test_a_policy_that_does_not_hold_puts_every_command_in_its_turn_and_says_so_once(held, caplog, change):
    held.update(change)
    with caplog.at_level("WARNING"):
        assert cp.policy() is None and cp.lane_of("/ask x") == cp.SERIAL and cp.lane_of("/cancel") == cp.SERIAL
        cp.policy()
    assert len([r for r in caplog.records if "does not hold" in r.getMessage()]) == 1


# ------------------------------------------------------------------ background commands
def test_a_background_command_runs_as_its_own_task_and_ends_cleanly(held):
    async def go():
        lane = cp.background()
        gate = asyncio.Event()
        seen: List[Any] = []

        async def ask():
            seen.append(cp.in_background())
            await gate.wait()
        task_id, why = lane.start("s-1", "/ask why", ask, limit=2)
        await asyncio.sleep(0.01)
        running = [(r.task_id, r.session, r.line) for r in lane.running("s-1")]
        gate.set()
        await until(lambda: not lane.running("s-1"))
        return task_id, why, running, seen, cp.in_background()
    task_id, why, running, seen, outside = run(go())
    assert task_id == "bg-1" and why == "" and running == [("bg-1", "s-1", "/ask why")]
    assert seen == [True] and outside is False


def test_each_surface_has_its_own_cap_and_a_refusal_says_what_runs(held):
    async def go():
        lane = cp.background()
        forever = asyncio.Event()
        a = lane.start("s-1", "/ask a", forever.wait, limit=2)
        b = lane.start("s-1", "/ask b", forever.wait, limit=2)
        c = lane.start("s-1", "/ask c", forever.wait, limit=2)
        other = lane.start("s-2", "/ask d", forever.wait, limit=2)
        seen = ([r.line for r in lane.running("s-1")], [r.line for r in lane.running("s-2")])
        lane.cancel("s-1")
        lane.cancel("s-2")
        return a, b, c, other, seen
    a, b, c, other, seen = run(go())
    assert seen == (["/ask a", "/ask b"], ["/ask d"])                    # each surface sees its own
    assert a[0] and b[0] and c == (None, "2 background commands are already running here (bg-1, bg-2): /cancel one, or wait")
    assert other[0] == "bg-3"                                               # a refusal used no id


def test_cancel_stops_only_this_surfaces_commands_or_the_one_named(held):
    async def go():
        lane = cp.background()
        stopped_inside: List[str] = []

        def waiter(name):
            async def body():
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    stopped_inside.append(name)
                    raise
            return body
        lane.start("s-1", "/ask a", waiter("a"), limit=4)
        lane.start("s-1", "/btw b", waiter("b"), limit=4)
        lane.start("s-2", "/ask c", waiter("c"), limit=4)
        await asyncio.sleep(0.02)                                          # each is running, waiting on its provider
        named = [r.task_id for r in lane.cancel("s-1", "bg-2")]
        await until(lambda: stopped_inside == ["b"])
        rest = [r.task_id for r in lane.cancel("s-1")]
        await until(lambda: len(stopped_inside) == 2)
        left = [r.task_id for r in lane.running("s-2")]
        stopped = list(stopped_inside)                                     # before the other surface is cleaned up
        lane.cancel("s-2")
        return named, rest, left, stopped
    named, rest, left, stopped = run(go())
    assert named == ["bg-2"] and rest == ["bg-1"] and left == ["bg-3"] and stopped == ["b", "a"]


def test_a_failing_background_command_is_logged_and_leaves_the_lane(held, caplog):
    async def go():
        async def broken():
            raise RuntimeError("provider down")
        cp.background().start(None, "/ask x", broken, limit=1)
        await until(lambda: not cp.background().running(None))
        return cp.background().running(None)
    with caplog.at_level("WARNING"):
        assert run(go()) == []
    assert any("background bg-1 (/ask x) failed" in r.getMessage() for r in caplog.records)


# ------------------------------------------------------------------ the cockpit's queue
def test_a_control_command_runs_while_a_background_one_waits_on_its_provider(held):
    """The audit's case: /ask waiting on a provider, /cancel typed behind it."""
    async def go():
        provider = asyncio.Event()
        order: List[str] = []

        async def handler(text, session):
            order.append(f"start {text}")
            if text.startswith("/ask"):
                try:
                    await provider.wait()                                  # the provider, slow
                except asyncio.CancelledError:
                    order.append("ask stopped")
                    raise
            if text == "/cancel":
                cp.background().cancel(session)
        q = OperatorInputQueue(handler)
        q.start()
        q.submit("/ask why", "s-1")
        await until(lambda: "start /ask why" in order)
        began = time.monotonic()
        q.submit("/cancel", "s-1")
        await until(lambda: "ask stopped" in order)
        took = time.monotonic() - began
        await q.aclose()
        return order, took
    order, took = run(go())
    assert order == ["start /ask why", "start /cancel", "ask stopped"] and took < 0.5


def test_serial_commands_keep_their_order_and_do_not_wait_for_background_ones(held):
    """The background command starts as its own task, so a serial line typed
    after it may begin first; the serial lines keep their order between them."""
    async def go():
        forever = asyncio.Event()
        order: List[str] = []

        async def handler(text, session):
            order.append(text)
            if text.startswith("/ask"):
                await forever.wait()
        q = OperatorInputQueue(handler)
        q.start()
        for line in ("/ask slow", "/intake pause", "/ops"):
            q.submit(line, "s-1")
        await until(lambda: len(order) == 3)
        cp.background().cancel("s-1")
        await q.aclose()
        return order
    order = run(go())
    assert sorted(order) == sorted(["/ask slow", "/intake pause", "/ops"])
    assert [x for x in order if x != "/ask slow"] == ["/intake pause", "/ops"]


def test_a_refused_background_command_is_said_to_the_surface_that_typed_it(held):
    held["background"]["max_per_session"] = 1

    async def go():
        forever = asyncio.Event()
        said: List[Any] = []

        async def handler(text, session):
            await forever.wait()
        q = OperatorInputQueue(handler, say=lambda markup, session: said.append((session, markup)))
        q.start()
        q.submit("/ask one", "s-1")
        q.submit("/ask two", "s-1")
        await until(lambda: bool(said))
        cp.background().cancel("s-1")
        await q.aclose()
        return said
    [(session, markup)] = run(go())
    assert session == "s-1" and markup.startswith("⚠ /ask two not run: 1 background commands are already running")


def test_a_control_command_that_fails_is_logged_and_the_queue_goes_on(held):
    async def go():
        seen: List[str] = []

        async def handler(text, session):
            seen.append(text)
            if text == "/risk x":
                raise RuntimeError("bad")
        q = OperatorInputQueue(handler)
        q.start()
        q.submit("/risk x", None)
        q.submit("/ops", None)
        await until(lambda: len(seen) == 2)
        await q.aclose()
        return seen
    assert sorted(run(go())) == ["/ops", "/risk x"]


def test_without_lanes_every_line_waits_its_turn_as_before(held):
    held["lanes"] = "broken"

    async def go():
        gate = asyncio.Event()
        order: List[str] = []

        async def handler(text, session):
            order.append(f"start {text}")
            if text.startswith("/ask"):
                await gate.wait()
        q = OperatorInputQueue(handler)
        q.start()
        q.submit("/ask slow", None)
        q.submit("/cancel", None)
        await asyncio.sleep(0.1)
        before = list(order)
        gate.set()
        await until(lambda: len(order) == 2)
        await q.aclose()
        return before
    assert run(go()) == ["start /ask slow"]


# ------------------------------------------------------------------ the terminal
def repl() -> Any:
    r = SerpentREPL.__new__(SerpentREPL)
    r._printed = []
    r._flow = SimpleNamespace(console=SimpleNamespace(print=lambda text, **kw: r._printed.append(text)))
    return r


def test_at_the_terminal_a_background_command_frees_the_prompt_at_once(held, monkeypatch):
    async def go():
        r = repl()
        gate = asyncio.Event()
        ran: List[Any] = []
        real = SerpentREPL._dispatch_repl_command

        async def dispatch(self, line):
            if cp.in_background():
                ran.append((line, current_session()))
                await gate.wait()
                return True
            return await real(self, line)
        monkeypatch.setattr(SerpentREPL, "_dispatch_repl_command", dispatch)
        with session_scope("cockpit-9"):
            began = time.monotonic()
            handled = await r._dispatch_repl_command("/ask why")
            took = time.monotonic() - began
        await until(lambda: bool(ran))
        running = [(x.line, x.session) for x in cp.background().running("cockpit-9")]
        gate.set()
        return handled, took, ran, running
    handled, took, ran, running = run(go())
    assert handled is True and took < 0.1
    assert ran == [("/ask why", "cockpit-9")] and running == [("/ask why", "cockpit-9")]


def test_at_the_terminal_a_refusal_is_said_and_a_serial_command_is_not_backgrounded(held):
    held["background"]["max_per_session"] = 1

    async def go():
        r = repl()
        forever = asyncio.Event()
        cp.background().start(None, "/ask one", forever.wait, limit=1)
        refused = r._run_in_background("/ask two")
        serial = r._run_in_background("/ops")
        cp.background().cancel(None)
        return refused, serial, r._printed
    refused, serial, printed = run(go())
    assert refused is True and serial is False and "already running here (bg-1)" in printed[-1]


def test_inside_its_task_a_background_command_runs_inline(held):
    async def go():
        token = cp._IN_BACKGROUND.set("bg-9")
        try:
            return repl()._run_in_background("/ask why")
        finally:
            cp._IN_BACKGROUND.reset(token)
    assert run(go()) is False


# ------------------------------------------------------------------ /cancel's one owner
def organism() -> Any:
    h = BattleTestHarness.__new__(BattleTestHarness)
    h._printed = []
    h._repl_print = h._printed.append
    ops: List[Any] = []

    class Repl:
        async def _cancel_operation(self, op_id, immediate=False):
            ops.append((op_id, immediate))
    h._serpent_repl = Repl()
    h._ops = ops
    return h


def test_cancel_stops_this_surfaces_background_commands_before_any_operation(held):
    async def go():
        h = organism()
        forever = asyncio.Event()
        cp.background().start("s-1", "/ask why", forever.wait, limit=2)
        cp.background().start("s-2", "/btw what", forever.wait, limit=2)
        with session_scope("s-1"):
            await h._plane_cancel(cp.CommandEnvelope("/cancel", cp.ATTACHED, "s-1"))
        await until(lambda: not cp.background().running("s-1"))
        left = [r.line for r in cp.background().running("s-2")]
        cp.background().cancel("s-2")
        return h, left
    h, left = run(go())
    assert h._ops == [] and left == ["/btw what"] and h._printed[-1].endswith("stopped /ask (bg-1)[/]")


def test_cancel_names_one_background_command(held):
    async def go():
        h = organism()
        forever = asyncio.Event()
        cp.background().start(None, "/ask a", forever.wait, limit=2)
        cp.background().start(None, "/ask b", forever.wait, limit=2)
        await h._plane_cancel(cp.CommandEnvelope("/cancel bg-2"))
        await h._plane_cancel(cp.CommandEnvelope("/cancel bg-7"))
        left = [r.task_id for r in cp.background().running(None)]
        cp.background().cancel(None)
        return h, left
    h, left = run(go())
    assert left == ["bg-1"] and "(bg-2)" in h._printed[0] and h._printed[1] == "[dim]nothing running here as bg-7[/dim]"
    assert h._ops == []


@pytest.mark.parametrize("line,op", [
    ("/cancel", ("", False)), ("/cancel op-7", ("op-7", False)), ("/cancel op-7 --immediate", ("op-7", True)),
    ("/cancel op-7 -i", ("op-7", True)), ("/cancel -i", ("", True)),
])
def test_with_nothing_of_its_own_running_cancel_is_the_operation_as_before(held, line, op):
    h = organism()
    run(h._plane_cancel(cp.CommandEnvelope(line)))
    assert h._ops == [op]


def test_with_no_repl_cancel_says_why_it_cannot(held):
    h = organism()
    h._serpent_repl = None
    h._repl_chain = lambda: None
    run(h._plane_cancel(cp.CommandEnvelope("/cancel op-1")))
    assert "the REPL is not up" in h._printed[-1]


# ------------------------------------------------------------------ Esc
def esc(monkeypatch, *, background: bool, op: Any):
    from backend.core.ouroboros.battle_test import repl_input_polish as polish
    sent: List[str] = []

    async def go():
        forever = asyncio.Event()
        if background:
            cp.background().start(None, "/ask x", forever.wait, limit=2)
        holder = SimpleNamespace(_plane_dispatch=lambda line: _record(line))

        async def _record(line):
            sent.append(line)
        monkeypatch.setattr(polish, "_pick_active_op_id", lambda flow: op)
        handler = _esc_handler(polish, holder)
        handler(None)
        await asyncio.sleep(0.05)
        cp.background().cancel(None)
        return sent
    return run(go())


def _esc_handler(polish, holder):
    """The Esc binding's handler, from the module's own binding builder."""
    import inspect
    for name, fn in inspect.getmembers(polish, inspect.isfunction):
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            continue
        if "repl_instance" in params:
            kwargs = {"repl_instance": holder}
            for p in params.values():
                if p.name != "repl_instance" and p.default is inspect.Parameter.empty:
                    kwargs[p.name] = None
            bindings = fn(**kwargs)
            for b in getattr(bindings, "bindings", []):
                if any(str(k) in ("Keys.Escape", "escape") or getattr(k, "value", "") == "escape" for k in b.keys):
                    return b.handler
    raise AssertionError("no Esc binding found")


def test_esc_stops_a_background_command_first(held, monkeypatch):
    assert esc(monkeypatch, background=True, op="op-1") == ["/cancel"]


def test_esc_with_nothing_in_the_background_cancels_the_latest_operation(held, monkeypatch):
    assert esc(monkeypatch, background=False, op="op-1") == ["/cancel op-1"]


def test_esc_with_nothing_running_does_nothing(held, monkeypatch):
    assert esc(monkeypatch, background=False, op=None) == []


def test_a_control_command_does_not_wait_behind_a_slow_serial_one(held):
    """Serial lines keep their turn; a control line never takes one."""
    async def go():
        slow = asyncio.Event()
        order: List[str] = []

        async def handler(text, session):
            order.append(f"start {text}")
            if text == "/intake pause":
                await slow.wait()
            order.append(f"end {text}")
        q = OperatorInputQueue(handler)
        q.start()
        q.submit("/intake pause", None)
        await until(lambda: "start /intake pause" in order)
        q.submit("/status", None)
        ran = await until(lambda: "end /status" in order)
        slow.set()
        await until(lambda: "end /intake pause" in order)
        await q.aclose()
        return ran, order
    ran, order = run(go())
    assert ran and order.index("end /status") < order.index("end /intake pause")


def test_a_headless_organism_cancels_the_operation_through_its_dispatch_repl(held):
    h = organism()
    chain_ops: List[Any] = []

    class Chain:
        async def _cancel_operation(self, op_id, immediate=False):
            chain_ops.append(op_id)
    h._serpent_repl = None                                                 # no terminal: cockpits only
    h._repl_chain = lambda: Chain()
    run(h._plane_cancel(cp.CommandEnvelope("/cancel op-3", cp.ATTACHED, "s-1")))
    assert chain_ops == ["op-3"]


def test_a_refusal_is_said_to_the_surface_that_typed_the_command():
    h = BattleTestHarness.__new__(BattleTestHarness)
    heard: List[Any] = []
    h._repl_print = lambda markup: heard.append((current_session(), markup))
    h._say_to("⚠ not run", "s-3")
    h._say_to("⚠ not run here", None)
    assert heard == [("s-3", "⚠ not run"), (None, "⚠ not run here")]
