"""The workflow "unlock" step says what is true of the session.

It answered ``{"status": "success", "message": "System unlocked"}`` whenever
the Mac had a Touch ID sensor -- having unlocked nothing -- and every later
step of the workflow then ran against a locked screen. JARVIS does not unlock
the Mac (it does not store or type the login password: operator rule,
2026-08-07). The step wakes the display and reports the lock as it IS, read
where every cursor-free action reads it (``backend.core.secure_input``); a
session that stays locked FAILS the step with a refusal a caller can test.

Every test fakes the lock state and the process runner.
"""
from __future__ import annotations

import asyncio
import inspect
from typing import Any, Dict, List, Optional

import pytest

from backend.api import action_executors as ae
from backend.api import workflow_engine as we
from backend.api.workflow_parser import ActionType, WorkflowAction


class Mac:
    """The lock state, reading by reading (the last one stands), and every
    process the step started."""

    def __init__(self, *locked: Optional[bool]) -> None:
        self.readings: List[Optional[bool]] = list(locked)
        self.read, self.ran = 0, []

    def state(self) -> Any:
        self.read += 1
        value = self.readings.pop(0) if len(self.readings) > 1 else self.readings[0]
        return type("SecureInput", (), {"screen_locked": value})()


@pytest.fixture
def mac(monkeypatch):
    def make(*locked: Optional[bool]) -> Mac:
        m = Mac(*locked)
        from backend.core import secure_input

        class Ran:
            returncode = 0

            async def wait(self) -> int:
                return 0

        async def run(*argv: str, **_kw: Any) -> Ran:
            m.ran.append(list(argv))
            return Ran()
        monkeypatch.setattr(secure_input, "read", m.state)
        monkeypatch.setattr(ae.asyncio, "create_subprocess_exec", run)
        monkeypatch.setenv("JARVIS_UNLOCK_AFTER_WAKE_S", "0.3")
        return m
    return make


def context() -> we.ExecutionContext:
    from datetime import datetime
    return we.ExecutionContext(workflow_id="w", start_time=datetime.now(), user_id="u")


def unlock(ctx: Optional[we.ExecutionContext] = None) -> Dict[str, Any]:
    step = WorkflowAction(action_type=ActionType.UNLOCK, target="screen")
    return asyncio.run(ae.SystemUnlockExecutor().execute(step, ctx or context()))


def test_an_unlocked_session_is_said_to_be_and_nothing_is_run(mac):
    m = mac(False)
    assert unlock() == {"status": "already_unlocked", "message": "Screen is already unlocked"}
    assert m.ran == [] and m.read == 1


def test_a_locked_screen_is_woken_and_the_step_fails_with_a_refusal_a_caller_can_test(mac):
    m, ctx = mac(True), context()
    with pytest.raises(ae.ActionRefused) as refused:
        unlock(ctx)
    assert refused.value.refusal == ae.MANUAL_UNLOCK_REQUIRED == "screen_locked_manual_unlock_required"
    assert str(refused.value).startswith("screen_locked_manual_unlock_required: the screen is locked")
    assert refused.value.as_dict()["status"] == "refused" and "does not store or type your password" in str(refused.value)
    assert m.ran == [["caffeinate", "-u", "-t", "1"]]          # the display is woken; nothing else is started
    assert ctx.get_variable("unlock_method") == "manual_required"


def test_a_session_someone_else_unlocks_after_the_wake_is_seen_on_the_lock_itself(mac):
    m, ctx = mac(True, True, False), context()                # Touch ID, an Apple Watch: not JARVIS
    assert unlock(ctx) == {"status": "unlocked", "message": "The display is awake and the session is unlocked"}
    assert ctx.get_variable("unlock_method") == "user" and m.ran == [["caffeinate", "-u", "-t", "1"]]


def test_a_lock_that_cannot_be_told_is_never_taken_as_unlocked(mac):
    mac(None)
    with pytest.raises(ae.ActionRefused) as refused:
        unlock()
    assert refused.value.refusal == ae.LOCK_STATE_UNKNOWN

    def broken() -> Any:
        raise OSError("no session")
    from backend.core import secure_input
    import pytest as _pytest
    with _pytest.MonkeyPatch.context() as patch:
        patch.setattr(secure_input, "read", broken)
        with pytest.raises(ae.ActionRefused) as refused:
            unlock()
    assert refused.value.refusal == ae.LOCK_STATE_UNKNOWN


def test_a_display_that_cannot_be_woken_does_not_change_what_is_said(mac, monkeypatch):
    mac(True)

    async def absent(*argv: str, **_kw: Any) -> Any:
        raise FileNotFoundError("caffeinate")
    monkeypatch.setattr(ae.asyncio, "create_subprocess_exec", absent)
    with pytest.raises(ae.ActionRefused) as refused:
        unlock()
    assert refused.value.refusal == ae.MANUAL_UNLOCK_REQUIRED


def engine_with(monkeypatch, tmp_path, executors: Dict[Any, Any], *, alternatives: Any = None) -> Any:
    """The workflow engine with the test's executors, no pause between
    retries, and (optionally) a learning engine that suggests *alternatives*."""
    monkeypatch.setattr(we.ActionExecutorRegistry, "_register_default_executors", lambda self: None)
    engine = we.WorkflowExecutionEngine.__new__(we.WorkflowExecutionEngine)
    engine.executor_registry = we.ActionExecutorRegistry(config_path=str(tmp_path / "no-executors.json"))
    engine.executor_registry.executors = executors
    engine.config = {}
    engine.learning_engine = type("Learning", (), {
        "suggest_alternative_actions": lambda self, action: list(alternatives(action)) if alternatives else []})()

    async def quiet(*_a: Any, **_k: Any) -> None:
        return None
    engine._send_update = quiet
    real_sleep = asyncio.sleep

    async def no_pause(seconds: float, *a: Any, **k: Any) -> None:
        await real_sleep(0)
    monkeypatch.setattr(we.asyncio, "sleep", no_pause)
    return engine


def test_the_engine_fails_the_step_and_runs_nothing_after_it(mac, monkeypatch, tmp_path):
    """A refusal that was RETURNED was a completed step, and the next one ran
    against a locked screen."""
    mac(True)
    ran: List[str] = []

    async def opened(action: Any, ctx: Any) -> Dict[str, Any]:
        ran.append("open")
        return {"status": "success"}
    engine = engine_with(monkeypatch, tmp_path, {ActionType.UNLOCK: ae.unlock_system, ActionType.OPEN_APP: opened})
    steps = [WorkflowAction(action_type=ActionType.UNLOCK, target="screen", retry_count=0),
             WorkflowAction(action_type=ActionType.OPEN_APP, target="Notes", retry_count=0)]
    workflow = type("Workflow", (), {"actions": steps})()
    results = asyncio.run(engine._execute_sequential(workflow, context()))
    assert [r.status for r in results] == [we.ExecutionStatus.FAILED] and ran == []
    assert "screen_locked_manual_unlock_required" in (results[0].error or "")


def test_an_action_that_keeps_failing_ends_after_its_retries_and_one_alternative(monkeypatch, tmp_path):
    """The retry loop had no way out: once the retries were spent an action
    that kept failing was run again without end, and the workflow never
    returned -- which a step that now FAILS honestly would have hit every
    time the screen was locked."""
    runs: List[str] = []

    async def failing(action: Any, ctx: Any) -> Dict[str, Any]:
        runs.append(action.description or "the action")
        raise RuntimeError("it cannot be done")
    step = WorkflowAction(action_type=ActionType.OPEN_APP, target="Notes", retry_count=2)

    engine = engine_with(monkeypatch, tmp_path, {ActionType.OPEN_APP: failing})
    result = asyncio.run(asyncio.wait_for(engine._execute_action(step, 0, context()), timeout=20))
    assert result.status == we.ExecutionStatus.FAILED and "it cannot be done" in result.error
    assert runs == ["the action"] * 3                          # once, and its two retries: no more

    runs.clear()
    again = WorkflowAction(action_type=ActionType.OPEN_APP, target="Notes", retry_count=1, description="another way")
    engine = engine_with(monkeypatch, tmp_path, {ActionType.OPEN_APP: failing}, alternatives=lambda action: [again])
    result = asyncio.run(asyncio.wait_for(engine._execute_action(step, 0, context()), timeout=20))
    assert result.status == we.ExecutionStatus.FAILED
    assert runs == ["the action"] * 3 + ["another way"] * 2    # one alternative, with its own retries, then it ends


def test_the_step_never_claims_an_unlock_and_reads_the_lock_where_every_action_does():
    source = inspect.getsource(ae.SystemUnlockExecutor)
    for gone in ('"message": "System unlocked"', "system_profiler", "ioreg", '"status": "success"'):
        assert gone not in source, gone
    assert "backend.core.secure_input" in source and "caffeinate" in source
    # The pointer gate and this step ask the same reader.
    from backend.ghost_hands import cgevent_worker
    assert "backend.core.secure_input" in inspect.getsource(cgevent_worker._locked_refusal)
