"""A split multi-task command runs each part through the normal pipeline.

The J-Prime planner that once received the parts is gone (2026-12-17). Each
part now runs, in order, through the same single-command pipeline, and the
whole succeeds only when every part did: the old code answered "All tasks
completed." when every planner call failed, because all([]) is True.
"""
from __future__ import annotations

import ast
import inspect
import textwrap

import pytest

from backend.api import unified_command_processor as ucp
from backend.core.command_cancel import CommandInterrupted
from backend.core.reasoning_chain_orchestrator import ChainConfig, ChainPhase, ChainResult


def _chain(parts, **kw) -> ChainResult:
    return ChainResult(handled=kw.pop("handled", True), phase=ChainPhase.FULL_ENABLE,
                       trace_id="t1", original_command="do a and b",
                       expanded_intents=list(parts), total_ms=1.0, **kw)


@pytest.fixture
def proc(monkeypatch):
    p = ucp.UnifiedCommandProcessor.__new__(ucp.UnifiedCommandProcessor)
    p.calls = []
    p.replies = {}

    async def pipeline(text, **kw):
        p.calls.append((text, kw))
        reply = p.replies.get(text, {"success": True, "response": f"did {text}"})
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(p, "_execute_command_pipeline", pipeline)
    return p


async def test_parts_run_in_order_through_the_pipeline_flagged_as_parts(proc):
    out = await proc._run_chain_parts(_chain(["open a", "check b"]), "do a and b",
                                      speaker_name="Derek", source_context={"source": "voice"})
    assert [c[0] for c in proc.calls] == ["open a", "check b"]
    for _, kw in proc.calls:
        assert kw["speaker_name"] == "Derek"
        assert kw["source_context"] == {"source": "voice", "expanded_from_chain": True,
                                        "parent_command": "do a and b"}
    assert out["success"] is True and out["response"] == "did open a did check b"
    assert out["command_type"] == "reasoning_chain" and out["trace_id"] == "t1"
    assert out["chain_phase"] == "full_enable"


async def test_the_whole_succeeds_only_when_every_part_did(proc):
    proc.replies = {"check b": {"success": False, "response": "no b"}}
    out = await proc._run_chain_parts(_chain(["open a", "check b"]), "x")
    assert out["success"] is False
    assert [(p["intent"], p["success"]) for p in out["parts"]] == [("open a", True), ("check b", False)]


async def test_a_part_that_raises_is_failed_and_the_rest_still_run(proc):
    proc.replies = {"open a": RuntimeError("boom")}
    out = await proc._run_chain_parts(_chain(["open a", "check b"]), "x")
    assert [c[0] for c in proc.calls] == ["open a", "check b"]
    assert out["parts"][0] == {"intent": "open a", "success": False, "response": ""}
    assert out["success"] is False and out["response"] == "did check b"


async def test_no_parts_is_not_a_success(proc):
    out = await proc._run_chain_parts(_chain([]), "x")
    assert out["success"] is False and out["parts"] == [] and out["response"] == ""


async def test_an_interruption_stops_the_remaining_parts(proc):
    proc.replies = {"open a": CommandInterrupted("barge_in")}
    with pytest.raises(CommandInterrupted):
        await proc._run_chain_parts(_chain(["open a", "check b"]), "x")
    assert [c[0] for c in proc.calls] == ["open a"]


class _Orch:
    def __init__(self, result=None, error=None):
        self.result, self.error = result, error

    async def process(self, **_kw):
        if self.error:
            raise self.error
        return self.result


def _active(monkeypatch, orch, active=True):
    import backend.core.reasoning_chain_orchestrator as rco
    monkeypatch.setattr(rco.ChainConfig, "from_env",
                        classmethod(lambda cls: ChainConfig(phase=ChainPhase.FULL_ENABLE, active=active)))
    monkeypatch.setattr(rco, "get_reasoning_chain_orchestrator", lambda: orch)


@pytest.mark.parametrize("result, error, active", [
    (None, None, True),                                   # not multi-task
    (_chain(["a", "b"], needs_confirmation=True), None, True),  # would need a yes
    (_chain(["a"], handled=False), None, True),
    (None, RuntimeError("chain broke"), True),            # chain failure
    (_chain(["a", "b"]), None, False),                    # chain off
])
async def test_the_command_runs_whole_when_the_chain_does_not_split_it(
        proc, monkeypatch, result, error, active):
    _active(monkeypatch, _Orch(result, error), active)
    assert await proc._try_reasoning_chain("do a and b", {}) is None
    assert proc.calls == []


async def test_a_split_command_runs_its_parts(proc, monkeypatch):
    _active(monkeypatch, _Orch(_chain(["a", "b"])))
    out = await proc._try_reasoning_chain("do a and b", {}, speaker_name="Derek")
    assert [c[0] for c in proc.calls] == ["a", "b"] and out["success"] is True


async def test_an_interruption_in_a_part_is_not_retried_as_the_whole(proc, monkeypatch):
    """Parts run outside the chain's error guard: never None after a part ran."""
    _active(monkeypatch, _Orch(_chain(["a", "b"])))
    proc.replies = {"a": CommandInterrupted("barge_in")}
    with pytest.raises(CommandInterrupted):
        await proc._try_reasoning_chain("do a and b", {})


def test_a_part_never_reenters_the_chain():
    """The pipeline asks the chain only when the command is not itself a part."""
    src = textwrap.dedent(inspect.getsource(ucp.UnifiedCommandProcessor._execute_command_pipeline))
    guards = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.If)
              and "expanded_from_chain" in ast.unparse(n.test)]
    assert len(guards) == 1 and ast.unparse(guards[0].test) == (
        "not source_context.get('expanded_from_chain')")
    calls = [n for n in ast.walk(guards[0]) if isinstance(n, ast.Call)
             and ast.unparse(n.func) == "self._try_reasoning_chain"]
    everywhere = [n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.Call)
                  and ast.unparse(n.func) == "self._try_reasoning_chain"]
    assert len(calls) == len(everywhere) == 1
