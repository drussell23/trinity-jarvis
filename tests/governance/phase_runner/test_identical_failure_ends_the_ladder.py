"""The VALIDATE ladder stops asking a lane that keeps failing an operation the same way.

The ladder asked a lane again for as long as it had retries and then handed it to
L2, whatever the attempts had died of: three regenerations that each failed the
same test with the same error class were three attempts and an L2 dispatch. North
Star design 2.5: "when the same signature recurs twice on one task, no further
attempt on that lane is admitted". The escalation the design names next (2.3) is
not built, so the operation ends ``identical_failure`` and its ledger row says so.

The ladder is the real ``VALIDATERunner``. Everything it reaches is a stand-in --
the orchestrator, the generator, and the micro-fix's sandbox and repair loop -- so
no model, subprocess or network is touched. The rule's parts are tested on their
own in ``tests/governance/test_identical_failure.py``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

from backend.core import policy_file
from backend.core.ouroboros.governance import identical_failure as idf
from backend.core.ouroboros.governance import interactive_repair as IR
from backend.core.ouroboros.governance.ledger import OperationState
from backend.core.ouroboros.governance.op_context import OperationPhase, ValidationResult
from backend.core.ouroboros.governance.phase_runners import validate_runner as VR
from backend.core.ouroboros.governance.phase_runners.validate_runner import VALIDATERunner

from tests.governance.phase_runner.test_micro_fix_success_reaches_gate import _FakeSandbox
from tests.governance.phase_runner.test_validate_retry_regen import _AMPLE_S, _CountingGenerator
from tests.governance.phase_runner.test_validate_runner_parity import (
    _FakeOrchestrator,
    _generation,
    _mk_validation,
    _orch,
    _validate_ctx,
)

X, Y = "tests/test_a.py::test_x", "tests/test_a.py::test_y"
_L2_CANDIDATE = {
    "candidate_id": "l2_fresh", "candidate_hash": "h_fresh", "file_path": "a.py", "full_content": "x = 2\n",
    "source_hash": "src", "source_path": "a.py",
}


def _failed(*tests: str, error: str = "AssertionError") -> ValidationResult:
    return ValidationResult(
        passed=False, best_candidate=None, validation_duration_s=0.01, error="validation failed: test",
        failure_class="test", short_summary="fail", adapter_names_run=("pytest",),
        failed_node_ids=tuple(tests), error_class=error,
    )


@dataclass
class _NotRepaired:
    fixed: bool = False
    iterations_used: int = 1
    repaired_content: str = ""


class _RepairLoopThatFixesNothing:
    def __init__(self, *a, **k):
        pass

    async def repair(self, **kwargs):
        return _NotRepaired()


@dataclass
class _ScriptedOrchestrator(_FakeOrchestrator):
    """Judges each pool as the script says; an L2 dispatch is recorded and converges."""

    script: Dict[str, ValidationResult] = field(default_factory=dict)
    seen: List[str] = field(default_factory=list)
    l2_dispatches: List[Any] = field(default_factory=list)

    async def _run_validation(self, ctx, cand, remaining_s):
        self.seen.append(cand.get("candidate_id", "?"))
        return self.script[cand.get("candidate_id", "?")]

    async def _l2_hook(self, ctx, bv, deadline):
        self.l2_dispatches.append(bv)
        return ("break", dict(_L2_CANDIDATE), _mk_validation(True))


class _Memory:
    def __init__(self, text: str):
        self._text = text

    def has_failures(self) -> bool:
        return bool(self._text)

    def format_for_prompt(self) -> str:
        return self._text


@pytest.fixture(autouse=True)
def no_real_repair(monkeypatch):
    """The micro-fix between attempts is a stand-in: no sandbox tree, no pytest run."""
    monkeypatch.setattr(VR, "RepairSandbox", _FakeSandbox)
    monkeypatch.setattr(IR, "InteractiveRepairLoop", _RepairLoopThatFixesNothing)


def _ladder(tmp_path, script, *, retries=2, generator=None, l2=True) -> _ScriptedOrchestrator:
    base = _orch(
        tmp_path, cfg_max_validate_retries=retries, cfg_validation_timeout_s=_AMPLE_S,
        cfg_repair_engine=MagicMock() if l2 else None,
    )
    return _ScriptedOrchestrator(
        _stack=base._stack, _config=base._config, _generator=generator or _CountingGenerator(), script=dict(script),
    )


async def _run(orch, tmp_path):
    return await VALIDATERunner(
        orch, None, generation=_generation(n_cands=1), generate_retries_remaining=3,
    ).run(_validate_ctx(tmp_path))


# ---------------------------------------------------------------------------
# The third identical failure ends the attempts
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_a_third_identical_failure_ends_the_ladder_before_l2(tmp_path):
    orch = _ladder(tmp_path, {"c0": _failed(X), "regen1": _failed(X), "regen2": _failed(X)})
    result = await _run(orch, tmp_path)

    assert orch.seen == ["c0", "regen1", "regen2"], "the first and the second failure each earned another attempt"
    assert len(orch._generator.calls) == 2
    assert result.status == "fail" and result.next_phase is None
    assert result.reason == "identical_failure"
    assert result.next_ctx.phase is OperationPhase.CANCELLED
    assert result.next_ctx.terminal_reason_code == "identical_failure"
    assert orch.l2_dispatches == [], "L2 is a further attempt on the lane that was refused one"


@pytest.mark.asyncio
async def test_the_ledger_says_why_the_operation_ended(tmp_path):
    orch = _ladder(tmp_path, {"c0": _failed(X), "regen1": _failed(X), "regen2": _failed(X)})
    result = await _run(orch, tmp_path)

    phase, state, row = orch.ledger_records[-1]
    assert phase is OperationPhase.CANCELLED and state is OperationState.FAILED
    assert row["reason"] == "identical_failure" and row["lane"] == "test/test-model"
    assert row["failures"] == 3 and row["recurrences"] == 2
    assert row["failed_as"] == [{"validator_verdict": "test", "error_class": "AssertionError", "failing_tests": 1}]
    assert row["escalation"] == "not_built", "North Star 2.3's escalation does not exist yet, and the row says so"
    assert result.next_ctx.validation.failed_node_ids == (X,), "the terminal carries the verdict that names the test"
    assert result.artifacts["best_candidate"] is None


# ---------------------------------------------------------------------------
# And nothing else does
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("third", [_failed(Y), _failed(X, error="TypeError"), _failed(X, Y)])
async def test_a_different_third_failure_goes_on_to_l2(tmp_path, third):
    orch = _ladder(tmp_path, {"c0": _failed(X), "regen1": _failed(X), "regen2": third})
    result = await _run(orch, tmp_path)

    assert orch.seen == ["c0", "regen1", "regen2"]
    assert len(orch.l2_dispatches) == 1, "a new failure is not the same failure again"
    assert result.status == "ok" and result.next_phase is OperationPhase.GATE


@pytest.mark.asyncio
async def test_two_identical_failures_leave_the_ladder_as_it_was(tmp_path):
    orch = _ladder(tmp_path, {"c0": _failed(X), "regen1": _failed(X)}, retries=1, l2=False)
    result = await _run(orch, tmp_path)

    assert orch.seen == ["c0", "regen1"], "the retry after the first failure was admitted"
    assert result.reason == "no_candidate_valid", "the ladder's own end, not the rule's"


@pytest.mark.asyncio
async def test_a_passing_third_attempt_goes_to_gate(tmp_path):
    orch = _ladder(tmp_path, {"c0": _failed(X), "regen1": _failed(X), "regen2": _mk_validation(True)})
    result = await _run(orch, tmp_path)

    assert result.status == "ok" and result.next_phase is OperationPhase.GATE
    assert result.artifacts["best_candidate"]["candidate_id"] == "regen2" and orch.l2_dispatches == []


@pytest.mark.asyncio
async def test_a_pool_judged_again_is_one_attempt(tmp_path):
    """Regeneration failed, so the ladder re-judges the pool it has: the lane
    was asked once, and failing three times over is not three failures of it."""
    dead = _CountingGenerator(raises=RuntimeError("provider down"))
    orch = _ladder(tmp_path, {"c0": _failed(X)}, generator=dead)
    result = await _run(orch, tmp_path)

    assert orch.seen == ["c0", "c0", "c0"]
    assert len(orch.l2_dispatches) == 1 and result.status == "ok"


@pytest.mark.asyncio
async def test_without_the_policys_bound_the_ladder_is_as_it_was(tmp_path, monkeypatch):
    real = policy_file.section
    section = {k: v for k, v in real(idf.SECTION).items() if k != idf.KEY}
    monkeypatch.setattr(policy_file, "section", lambda name: section if name == idf.SECTION else real(name))
    monkeypatch.setattr(idf, "_SAID", set())
    orch = _ladder(tmp_path, {"c0": _failed(X), "regen1": _failed(X), "regen2": _failed(X)})
    result = await _run(orch, tmp_path)

    assert len(orch.l2_dispatches) == 1 and result.status == "ok"


# ---------------------------------------------------------------------------
# The seam
# ---------------------------------------------------------------------------


def test_the_seam_holds_the_refusal_as_a_pending_terminal(tmp_path):
    ctx, verdict = _validate_ctx(tmp_path), _failed(X)
    held = [VR._identical_failure_terminal(ctx, _generation(), [({}, verdict, 0.1)]) for _ in range(3)]

    assert held[:2] == [None, None]
    assert held[2].phase is OperationPhase.CANCELLED and held[2].reason_code == "identical_failure"
    assert held[2].validation is verdict and held[2].ledger["failures"] == 3 and not held[2].substitute


def test_a_sibling_whose_judging_raised_leaves_the_attempt_uncounted(tmp_path):
    ctx = _validate_ctx(tmp_path)
    results = [({}, _failed(X), 0.1), RuntimeError("validation boom")]

    assert [VR._identical_failure_terminal(ctx, _generation(), results) for _ in range(4)] == [None] * 4


def test_the_ladder_asks_at_one_seam():
    source = Path(VR.__file__).read_text(encoding="utf-8")

    assert source.count("_judged(ctx, generation, _validation_results, best_candidate, _pending_terminal)") == 1
    assert source.count("identical_failure.after_failed_attempt(") == 1


def test_the_retry_context_still_carries_the_failed_attempts_critique():
    """The lines moved out of the ladder to make room for the seam."""
    bare, primed = SimpleNamespace(strategic_memory_prompt=""), SimpleNamespace(strategic_memory_prompt="direction")

    assert VR._retry_memory_kwargs(bare, None) == {} == VR._retry_memory_kwargs(bare, _Memory(""))
    assert VR._retry_memory_kwargs(bare, _Memory("critique")) == {"strategic_memory_prompt": "critique"}
    assert VR._retry_memory_kwargs(primed, _Memory("critique")) == {"strategic_memory_prompt": "direction\n\ncritique"}
