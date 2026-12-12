"""The Body makes no graduation offer that nothing can accept (paper §114.8 defect 6).

A task whose steps synthesized a tool used to count each such step in a file
under the data folder and, from the third use on, say after EVERY later task
"Want me to create a persistent agent and open a PR?" -- with no deduplication,
and with nothing anywhere that handled the answer (the graduation module was
archived on 2026-05-04). The offer and its counter are gone: a task with a
synthesized step, run again and again, says nothing about graduating and
writes no counter.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, List

import pytest

from backend.core import runtime_task_orchestrator as rto
from backend.core.state_dirs import get as state_dirs


def _synthesized_step() -> rto.StepResolution:
    return rto.StepResolution(
        step_goal="convert the csv to json", resolution=rto.TaskResolution.EPHEMERAL_TOOL,
        agent_name=None, capability_used="csv_to_json", synthesized=True, result="ok",
    )


def _orchestrator() -> rto.RuntimeTaskOrchestrator:
    orch = rto.RuntimeTaskOrchestrator()
    plan = [{"goal": "convert the csv to json", "capability": "csv_to_json"}]

    async def decompose(query: str, ctx: Any) -> Any:
        return plan, "one step"

    async def authorize(steps: Any, query: str) -> Any:
        return SimpleNamespace(blocked="", steps=steps, refusals={}, declined={}, messages=())

    async def resolve(step: Any, ctx: Any) -> Any:
        return _synthesized_step()

    async def execute(resolutions: Any, steps: Any, ctx: Any) -> Any:
        return list(resolutions)

    async def record(*_: Any) -> None:
        return None

    orch._decompose = decompose  # type: ignore[method-assign]
    orch._authorize = authorize  # type: ignore[method-assign]
    orch._resolve_step = resolve  # type: ignore[method-assign]
    orch._execute_steps = execute  # type: ignore[method-assign]
    orch._record_outcome = record  # type: ignore[method-assign]
    orch._emit_task_telemetry = lambda result: None  # type: ignore[method-assign]
    return orch


async def _settle() -> None:
    """Let every task the runs scheduled finish."""
    me = asyncio.current_task()
    for _ in range(5):
        pending = [t for t in asyncio.all_tasks() if t is not me and not t.done()]
        if not pending:
            return
        await asyncio.gather(*pending, return_exceptions=True)


@pytest.mark.asyncio
async def test_a_synthesized_step_used_many_times_is_never_offered_for_graduation(monkeypatch):
    said: List[tuple] = []

    async def fake_say(text: str, *args: Any, **kwargs: Any) -> bool:
        said.append((text, kwargs.get("source")))
        return True

    from backend.core.supervisor import unified_voice_orchestrator as uvo
    monkeypatch.setattr(uvo, "safe_say", fake_say)
    orch = _orchestrator()
    hooks = SimpleNamespace()   # a caller that speaks for itself: no "Done." from here
    for _ in range(6):
        result = await orch.execute("convert the csv to json", {"step_hooks": hooks})
        assert result.success and result.steps[0].synthesized
        await _settle()

    assert [s for s in said if s[1] == "graduation_offer" or "persistent agent" in s[0]] == []
    assert not (state_dirs().data_dir / "ouroboros" / "graduation").exists()


def test_the_offer_and_its_counter_are_gone_from_the_orchestrator():
    """Nothing in the orchestrator still offers persistence or keeps the per-step counter."""
    assert not hasattr(rto.RuntimeTaskOrchestrator, "_analyze_and_offer_persistence")
    import inspect
    source = inspect.getsource(rto)
    assert "ephemeral_usage.json" not in source
    assert "graduation_offer" not in source
