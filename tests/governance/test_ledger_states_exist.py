"""Every ledger state an operation records is one the ledger has (audit 2026-12-02).

``OperationState`` never had ``COMPLETED``, yet three endings recorded it:
the speculative deferral (orchestrator and GENERATE runner) and the hand-off
to chunking when the egress interceptor refuses an over-ceiling body. Each
raised ``AttributeError`` the moment it was reached -- a benign ending turned
into a crash. They now record the ledger's convention for an ending that is
not a failure of the change (``FAILED`` with the reason saying what), and no
code can name a state the ledger does not have.
"""
from __future__ import annotations

import ast
import asyncio
import subprocess
from pathlib import Path
from typing import Any, List


from backend.core.ouroboros.governance.ledger import OperationState
from backend.core.ouroboros.governance.op_context import OperationPhase
from backend.core.ouroboros.governance.phase_runners.generate_runner import GENERATERunner
from tests.governance.phase_runner.test_generate_runner_parity import (
    _FakeCandidateGenerator, _generate_ctx, _orch)

ROOT = Path(__file__).resolve().parents[2]


# ------------------------------------------------------------------ no code names a state the ledger lacks
def _named_states(tree: ast.AST) -> List[tuple]:
    """``(line, attribute)`` for every ``<name>.<ATTR>`` whose name is
    ``OperationState`` here -- imported under its own name or another."""
    aliases = {"OperationState"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "OperationState" and alias.asname:
                    aliases.add(alias.asname)
    return [(node.lineno, node.attr) for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
            and node.value.id in aliases]


def test_no_code_names_a_ledger_state_that_does_not_exist():
    tracked = subprocess.run(["git", "grep", "-l", "-F", "OperationState", "--", "backend", "*.py"],
                             cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    assert tracked, "nothing found to check: the scan itself is broken"
    known = set(OperationState.__members__) | {"__members__", "_value2member_map_", "_member_map_"}
    missing = []
    for rel in tracked:
        if not rel.endswith(".py"):
            continue
        tree = ast.parse((ROOT / rel).read_text(encoding="utf-8"), filename=rel)
        missing += [f"{rel}:{line} OperationState.{attr}" for line, attr in _named_states(tree)
                    if attr not in known and not attr.startswith("_")]
    assert not missing, "states the ledger does not have:\n" + "\n".join(missing)


def test_the_scan_finds_a_missing_state_under_an_alias():
    tree = ast.parse("from backend.core.ouroboros.governance.ledger import OperationState as OS\n"
                     "OS.COMPLETED\nOS.FAILED\n")
    assert _named_states(tree) == [(2, "COMPLETED"), (3, "FAILED")]


# ------------------------------------------------------------------ the endings that crashed now end
def _speculative(tmp_path: Path):
    ctx = _generate_ctx(tmp_path)
    object.__setattr__(ctx, "provider_route", "speculative")
    return ctx


class _Raises(_FakeCandidateGenerator):
    def __init__(self, exc: BaseException) -> None:
        super().__init__()
        self._exc = exc

    async def generate(self, ctx, deadline):
        self.call_count += 1
        raise self._exc


def test_a_deferred_speculative_op_ends_as_deferred_in_generate(tmp_path):
    orch = _orch(tmp_path, generator=_Raises(RuntimeError("speculative_deferred: DW background")))
    result = asyncio.run(GENERATERunner(orch, None, None).run(_speculative(tmp_path)))
    assert result.status == "fail" and result.next_ctx.phase is OperationPhase.CANCELLED
    assert result.next_ctx.terminal_reason_code == "speculative_deferred"
    states = [(state, extra.get("reason")) for _, state, extra in orch.ledger_records]
    assert (OperationState.FAILED, "speculative_deferred") in states


def test_an_over_ceiling_body_is_handed_to_chunking_and_recorded(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance.dw_egress_interceptor import LocalEgressOverweightError
    monkeypatch.setenv("JARVIS_RECURSIVE_CHUNKING_ENABLED", "true")
    handed: List[Any] = []

    orch = _orch(tmp_path, generator=_Raises(
        LocalEgressOverweightError(attempted_size=90_000, max_allowed_size=30_000, model="m")))

    async def decompose(ctx, advisory, *, compression_target):
        handed.append(compression_target)
        return ctx.advance(OperationPhase.CANCELLED, terminal_reason_code="decomposed")
    orch._decompose_block_or_legacy = decompose                            # type: ignore[attr-defined]
    result = asyncio.run(GENERATERunner(orch, None, None).run(_generate_ctx(tmp_path)))
    assert handed == [30_000] and result.reason == "decomposed"
    state, extra = orch.ledger_records[-1][1], orch.ledger_records[-1][2]
    assert state is OperationState.FAILED and extra["reason"] == "local_egress_overweight_rechunk"
    assert extra["max_allowed_size"] == 30_000


def test_the_orchestrators_own_speculative_ending_records_a_real_state():
    """The inline twin of the GENERATE ending (``orchestrator.py``): the state
    it records is one the ledger has, beside the reason it records."""
    import inspect
    from backend.core.ouroboros.governance import orchestrator
    source = inspect.getsource(orchestrator)
    at = source.index('{"reason": "speculative_deferred", "route": "speculative"}')
    recorded = source[source.rindex("OperationState.", 0, at):at].split(",")[0]
    assert recorded.split(".")[1].strip() in OperationState.__members__
