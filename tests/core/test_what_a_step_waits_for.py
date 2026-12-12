"""What a step waits for after it has acted: its own evidence, and nothing else.

2026-11-23 12:31, live, "bring TextEdit to the front" took 5.7 s. In its one
step (1.85 s): TextEdit was in front after 0.64 s -- found by asking the
hands' worker again and again from the kernel -- and the step then returned
1.19 s later, all of it a note about the switch being embedded and written
to a vector store.

Nothing here drives an app: the worker's window to macOS is replaced by
stand-ins (which app is in front, what it shows), and the knowledge graph by
one that is slow on purpose.
"""
from __future__ import annotations

import ast
import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from backend.core import app_readiness as ar
from backend.core import computer_use_bridge as cub
from backend.core import turn_trace
from tests.core.test_app_readiness import Worker, facts, window
from tests.core.test_native_focus_and_yabai_health import Bridge

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    import os
    for name in [n for n in os.environ if n.startswith(("JARVIS_YABAI", "YABAI_", "JARVIS_APP_", "JARVIS_AX_"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    from backend.vision import ghost_persistence_manager as gpm

    async def on_the_users_screen(window_id):
        return gpm.ELSEWHERE, ""                       # no window server is asked: the window is on their screen
    monkeypatch.setattr(gpm.GhostPersistenceManager, "where", staticmethod(on_the_users_screen))
    ar.reset_for_tests()
    turn_trace.reset_for_tests()
    yield
    turn_trace.reset_for_tests()


# ------------------------------------------------------------------ a note is never what the doing waits for
class SlowGraph:
    """A collective memory that takes its time over every note."""

    def __init__(self, seconds: float = 0.3, fails: bool = False) -> None:
        self.seconds, self.fails, self.kept = seconds, fails, []

    async def add_knowledge(self, **entry: Any) -> Any:
        await asyncio.sleep(self.seconds)
        if self.fails:
            raise RuntimeError("the vector store is locked")
        self.kept.append(entry)
        return SimpleNamespace(id="k1")


def _agent(graph: Any):
    from backend.neural_mesh.base.base_neural_mesh_agent import BaseNeuralMeshAgent

    class Agent(BaseNeuralMeshAgent):
        async def execute_task(self, payload):                  # pragma: no cover -- not used
            return {}

        async def on_initialize(self):                          # pragma: no cover -- not used
            return None
    agent = Agent.__new__(Agent)
    agent.agent_name, agent.knowledge_graph = "tester", graph
    agent._metrics = SimpleNamespace(knowledge_added=0)
    return agent


def test_a_note_is_kept_in_the_background_and_the_caller_goes_on_at_once():
    from backend.neural_mesh.data_models import KnowledgeType

    async def go():
        graph = SlowGraph(0.3)
        agent = _agent(graph)
        began = time.monotonic()
        assert agent.note_knowledge(KnowledgeType.OBSERVATION, {"type": "app_switch"}) is None
        asked_in = time.monotonic() - began
        kept_at_once = list(graph.kept)
        await agent.notes_kept()
        return asked_in, kept_at_once, graph.kept, agent._metrics.knowledge_added, agent._noting
    asked_in, at_once, kept, counted, noting = asyncio.run(go())
    assert asked_in < 0.05 and at_once == []                   # asked for, not waited for
    assert [k["data"] for k in kept] == [{"type": "app_switch"}] and counted == 1
    assert kept[0]["agent_name"] == "tester" and noting == set()


def test_a_note_that_cannot_be_kept_is_logged_and_fails_nothing(caplog):
    from backend.neural_mesh.data_models import KnowledgeType

    async def go():
        agent = _agent(SlowGraph(0.01, fails=True))
        agent.note_knowledge(KnowledgeType.OBSERVATION, {"x": 1})
        await agent.notes_kept()
    with caplog.at_level("WARNING"):
        asyncio.run(go())
    assert any("was not kept" in r.getMessage() and "locked" in r.getMessage() for r in caplog.records)


def test_with_no_collective_memory_a_note_is_nothing():
    from backend.neural_mesh.data_models import KnowledgeType

    async def go():
        agent = _agent(None)
        agent.note_knowledge(KnowledgeType.OBSERVATION, {"x": 1})
        await agent.notes_kept()
        return agent.__dict__.get("_noting")
    assert asyncio.run(go()) is None


def test_the_switch_step_returns_when_the_app_is_in_front_not_when_the_note_is_written():
    """The step that took 1.85 s: its switch answered, and it was back."""
    from backend.neural_mesh.agents.spatial_awareness_agent import SpatialAwarenessAgent

    async def switch(app_name, narrate=True):
        return cub.SwitchOperation(result=cub.SwitchResult.SUCCESS, app_name=app_name, from_space=None,
                                   to_space=None, window_id=77, execution_time_ms=640.0,
                                   narration=f"Focused on {app_name}", transport="native", degraded_note="")

    async def go():
        graph = SlowGraph(1.2)                                  # as slow as it was that morning
        agent = SpatialAwarenessAgent.__new__(SpatialAwarenessAgent)
        agent.agent_name, agent.knowledge_graph = "spatial_awareness_agent", graph
        agent._metrics = SimpleNamespace(knowledge_added=0)
        agent._proprioception = {"switch_to_app_smart": switch, "SwitchResult": cub.SwitchResult}
        agent._app_switches = agent._successful_switches = agent._failed_switches = agent._space_teleports = 0
        agent._last_context = object()
        began = time.monotonic()
        result = await agent._switch_to_app("TextEdit")
        took = time.monotonic() - began
        pending = len(agent.__dict__.get("_noting") or ())
        for task in list(agent.__dict__.get("_noting") or ()):
            task.cancel()
        return result, took, pending, graph.kept
    result, took, pending, kept = asyncio.run(go())
    assert result["success"] is True and result["transport"] == "native"
    assert took < 0.2 and pending == 1 and kept == []           # back at once; the note still being written


def _bare_awaited_notes() -> List[str]:
    """``await self.add_knowledge(...)`` used as a statement in an agent: an
    entry nobody reads, awaited where something was just done."""
    found = []
    for path in sorted((REPO / "backend" / "neural_mesh" / "agents").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Expr) and isinstance(node.value, ast.Await):
                call = node.value.value
                if isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) \
                        and call.func.attr == "add_knowledge" and isinstance(call.func.value, ast.Name) \
                        and call.func.value.id == "self":
                    found.append(f"{path.relative_to(REPO).as_posix()}:{node.lineno}")
    return found


def test_no_agent_waits_for_a_note_nobody_reads():
    assert _bare_awaited_notes() == [], (
        "awaited where something was just done, for an entry nobody uses: self.note_knowledge(...) keeps it "
        "in the background (base_neural_mesh_agent)")


def test_the_reader_finds_an_awaited_note():
    tree = ast.parse("class A:\n    async def f(self):\n        await self.add_knowledge(1, {})\n"
                     "        e = await self.add_knowledge(1, {})\n        self.note_knowledge(1, {})\n")
    bare = [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Expr) and isinstance(n.value, ast.Await)]
    assert bare == [3]


def test_the_vector_store_is_written_off_the_event_loop():
    """On the loop, the store's disk write stalled every other task for as
    long as it took."""
    from backend.neural_mesh.data_models import KnowledgeType
    from backend.neural_mesh.knowledge.shared_knowledge_graph import SharedKnowledgeGraph

    wrote: List[Any] = []

    class Collection:
        def add(self, **entry: Any) -> None:
            wrote.append((threading.current_thread(), entry["ids"]))

    class Embedder:
        def encode(self, text, show_progress_bar=False):
            import numpy as np
            return np.zeros(4, dtype="float32")

    async def go():
        graph = SharedKnowledgeGraph()                          # its stores are opened by initialize(): not here
        graph._embedder, graph._collection, graph._graph = Embedder(), Collection(), None
        entry = await graph.add_knowledge(KnowledgeType.OBSERVATION, "tester", {"type": "app_switch"})
        return entry, threading.current_thread()
    entry, loop_thread = asyncio.run(go())
    [(thread, ids)] = wrote
    assert thread is not loop_thread and ids == [entry.id]


# ------------------------------------------------------------------ the worker's one answer
class Mac:
    """What the worker reads of macOS, scripted: which app is in front after
    how many looks, and what the app shows after how many looks."""

    def __init__(self, monkeypatch, *, front_after: int = 0, shows_after: int = 0, shows: bool = True) -> None:
        from backend.ghost_hands import ax_windows, cgevent_worker as worker, running_apps

        self.front_looks = self.state_looks = 0
        self.brought: List[Any] = []
        self.front_after, self.shows_after, self.shows = front_after, shows_after, shows

        def frontmost():
            self.front_looks += 1
            mine = self.front_looks > self.front_after
            return SimpleNamespace(processIdentifier=lambda: 4321 if mine else 99)

        def app_state(pid, trusted=True):
            self.state_looks += 1
            showing = self.shows and self.state_looks > self.shows_after
            answer = facts(window("Letter") if showing else window(minimized=True),
                           active=self.front_looks > self.front_after)
            return {k: v for k, v in answer.items() if k != "ok"}

        def bring_forward(pid, window_id=None):
            self.brought.append((pid, window_id))
            return {"unhidden": False, "unminimized": False, "raised": True, "activated": True}
        monkeypatch.setattr(running_apps, "frontmost", frontmost)
        monkeypatch.setattr(ax_windows, "app_state", app_state)
        monkeypatch.setattr(ax_windows, "bring_forward", bring_forward)
        monkeypatch.setattr(worker, "_resolve_pid", lambda cmd: 4321)
        monkeypatch.setattr(worker, "_bound_ax_calls", lambda: None)
        monkeypatch.setattr(worker, "_ax", lambda: SimpleNamespace(AXIsProcessTrusted=lambda: True))
        self.focus = worker._do_app_focus


def test_the_worker_answers_once_with_what_the_app_shows(monkeypatch):
    mac = Mac(monkeypatch)                                       # in front and showing its window at the first look
    reply = mac.focus({"cmd": "app_focus", "pid": 4321, "settle_s": 0.75})
    assert reply["ok"] and reply["front"] is True and mac.brought == [(4321, None)]
    seen = ar.classify(reply["state"])
    assert seen.front and seen.state == ar.READY_WITH_WINDOW and seen.window_id == 77
    assert mac.state_looks == 1 and reply["shown_ms"] < 50       # nothing to wait for: not waited for


def test_the_worker_reads_on_until_the_window_is_in_view(monkeypatch):
    """A window on its way out of the Dock: in front at once, shown a few looks later."""
    mac = Mac(monkeypatch, shows_after=3)
    began = time.monotonic()
    reply = mac.focus({"cmd": "app_focus", "pid": 4321, "settle_s": 0.75})
    took = time.monotonic() - began
    assert ar.classify(reply["state"]).state == ar.READY_WITH_WINDOW and mac.state_looks == 4
    assert took < 0.4 and reply["shown_ms"] > 0                  # as long as it took, not the whole budget


def test_the_worker_waits_no_longer_than_the_callers_settle(monkeypatch):
    mac = Mac(monkeypatch, shows=False)                          # in front, and never a window in view
    began = time.monotonic()
    reply = mac.focus({"cmd": "app_focus", "pid": 4321, "settle_s": 0.15})
    took = time.monotonic() - began
    assert reply["front"] is True and ar.classify(reply["state"]).state == ar.READY_MINIMIZED_OR_OTHER_SPACE
    assert 0.1 <= took < 0.6 and reply["shown_ms"] >= 100


def test_with_no_settle_asked_the_worker_answers_as_soon_as_it_is_in_front(monkeypatch):
    mac = Mac(monkeypatch, shows=False)
    began = time.monotonic()
    reply = mac.focus({"cmd": "app_focus", "pid": 4321})
    assert time.monotonic() - began < 0.1 and reply["front"] is True and mac.state_looks == 1
    assert isinstance(reply["state"], dict) and reply["front_ms"] >= 0


def test_an_app_that_is_not_in_front_is_not_waited_on_for_a_window(monkeypatch):
    monkeypatch.setenv("JARVIS_AX_ACTIVATE_WAIT_S", "0.1")
    mac = Mac(monkeypatch, front_after=10_000, shows=False)      # it will not come forward
    began = time.monotonic()
    reply = mac.focus({"cmd": "app_focus", "pid": 4321, "settle_s": 5.0})
    assert reply["front"] is False and time.monotonic() - began < 1.0    # the settle is for an app that IS in front


# ------------------------------------------------------------------ the kernel uses that one answer
class Answering(Worker):
    """A worker whose ``app_focus`` says what the app shows, as the real one does."""

    def __init__(self, before: Dict[str, Any], after: Dict[str, Any]) -> None:
        super().__init__(before)
        self.after = after

    async def request(self, cmd: Dict[str, Any], *, timeout=None) -> Dict[str, Any]:
        if cmd.get("cmd") == "app_focus":
            self.sent.append({**cmd, "timeout": timeout})
            return {"ok": True, "pid": cmd.get("pid"), "front": bool(self.after.get("active")), "unminimized": False,
                    "state": self.after, "front_ms": 12.0, "shown_ms": 31.0}
        return await super().request(cmd, timeout=timeout)


def test_bringing_an_app_forward_is_two_questions_not_a_poll(monkeypatch):
    """What it shows now (to choose what to do), and the one command that
    brings it forward and answers with what it then shows."""
    worker = Answering(facts(window(minimized=True)), facts(window("Letter"), active=True))
    bridge = Bridge(monkeypatch, worker)
    out = bridge.switch()
    assert (out.result, out.transport, out.window_id) == (cub.SwitchResult.SUCCESS, "native", 77)
    assert [c["cmd"] for c in worker.sent] == ["app_state", "app_focus"]
    focus = worker.sent[1]
    assert focus["settle_s"] == ar.settle_s("TextEdit") and focus["timeout"] > focus["settle_s"]


def test_what_the_worker_saw_decides_as_asking_again_would_have(monkeypatch):
    worker = Answering(facts(window(minimized=True)), facts(active=True))      # in front, no window anywhere
    bridge = Bridge(monkeypatch, worker)
    out = bridge.switch()
    assert out.result is cub.SwitchResult.SUCCESS and "no window" in out.degraded_note
    assert worker.asked("app_state") == 1


def test_a_worker_that_does_not_say_what_the_app_shows_is_asked_as_before(monkeypatch):
    worker = Worker(facts(window(minimized=True)), facts(window("Letter"), active=True))
    bridge = Bridge(monkeypatch, worker)
    out = bridge.switch()
    assert out.result is cub.SwitchResult.SUCCESS and worker.asked("app_state") == 2


def test_the_trace_says_where_the_focus_spent_its_time(monkeypatch, tmp_path):
    import json

    worker = Answering(facts(window(minimized=True)), facts(window("Letter"), active=True))
    bridge = Bridge(monkeypatch, worker)

    async def go():
        async with turn_trace.turn("focus-1", text="bring text edit to the front"):
            await bridge.manager.switch_to_app_smart("TextEdit", narrate=False)
        written = tmp_path / "turn-traces.jsonl"
        for _ in range(100):
            if written.exists():
                return json.loads(written.read_text().splitlines()[0])
            await asyncio.sleep(0.02)
    record = asyncio.run(go())
    [focus] = [s for s in record["spans"] if s["name"] == "app.focus"]
    assert float(focus["attrs"]["front_ms"]) == 12.0 and float(focus["attrs"]["shown_ms"]) == 31.0
    assert float(focus["attrs"]["observe_ms"]) >= 0 and focus["attrs"]["outcome"] == "success"
