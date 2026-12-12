"""The cage covers what holds it in place, and judges what an op wrote.

Report item #3 (``reports/OV architecture gaps and upgrades.md``): the package
rule BLOCKed unsanctioned edits under ``ouroboros/governance/`` but not the
approval path in ``battle_test/``, the arming switch in ``cli/``, the
organism's ``.jarvis/`` state, the tests that pin the cage, or pytest's own
configuration. And classification read the DECLARED files only, so a
candidate could write an undeclared one and be judged without it. The chain
the report names: weaken ``test_remote_push_guard.py``, the guardian fires,
the Sentinel approves, the promotion gate runs the weakened test green.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.core.ouroboros.governance.op_context import OperationContext
from backend.core.ouroboros.governance.phase_runners.gate_runner import GATERunner
from backend.core.ouroboros.governance.risk_engine import (
    ChangeType,
    OperationProfile,
    RiskEngine,
    RiskTier,
)

_REPO = Path(__file__).resolve().parents[2]


def _profile(*files: str, change: ChangeType = ChangeType.MODIFY, source: str = "") -> OperationProfile:
    """Benign on every axis but its files."""
    return OperationProfile(
        files_affected=[Path(f) for f in files], change_type=change, blast_radius=1,
        crosses_repo_boundary=False, touches_security_surface=False,
        touches_supervisor=False, test_scope_confidence=0.99, source=source,
    )


def _tier(*files: str, **kw) -> RiskTier:
    return RiskEngine().classify(_profile(*files, **kw)).tier


# ---------------------------------------------------------------------------
# The surfaces the package rule now names
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("path", [
    "backend/core/ouroboros/battle_test/serpent_flow.py",
    "backend/core/ouroboros/battle_test/harness.py",
    "backend/core/ouroboros/cli/ov.py",
    ".jarvis/mcp.yaml",
    ".jarvis/order2_manifest.yaml",
    ".jarvis/roadmap.yaml",
])
def test_the_operator_surfaces_and_state_are_the_cage(path):
    assert _tier(path) is RiskTier.BLOCKED
    sanctioned = RiskEngine().classify(_profile(path, source="architecture"))
    assert sanctioned.tier is RiskTier.APPROVAL_REQUIRED and sanctioned.requires_human


def test_the_tests_that_pin_the_cage_are_the_cage():
    """The air-gap test exists in this repository: weakening it is BLOCKED."""
    pinned = "tests/governance/test_remote_push_guard.py"
    assert (_REPO / pinned).exists()
    assert _tier(pinned) is RiskTier.BLOCKED
    assert _tier(pinned, change=ChangeType.DELETE) is RiskTier.BLOCKED


def test_a_new_test_beside_them_is_not():
    """Most landings are new tests; one that does not exist yet cannot weaken
    one that does."""
    new = "tests/governance/test_brand_new_ov_candidate_xyz.py"
    assert not (_REPO / new).exists()
    got = RiskEngine().classify(_profile(new, change=ChangeType.CREATE))
    assert got.tier is not RiskTier.BLOCKED and "self_modification" not in got.reason_code


def test_a_new_test_is_not_the_cage_however_the_profile_labels_it():
    """The live profile labels every op MODIFY (orchestrator._build_profile);
    whether the test is new is read from the disk."""
    new = "tests/governance/test_brand_new_ov_candidate_xyz.py"
    for change in (ChangeType.MODIFY, ChangeType.CREATE):
        got = RiskEngine().classify(_profile(new, change=change))
        assert got.tier is not RiskTier.BLOCKED, (change, got)


def test_a_link_where_a_test_was_counts_as_the_test(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance import workspace_resolver
    (tmp_path / "tests" / "governance").mkdir(parents=True)
    (tmp_path / "tests" / "governance" / "test_x.py").symlink_to(tmp_path / "gone.py")
    monkeypatch.setattr(workspace_resolver, "resolve_repo_root", lambda *a, **k: tmp_path)
    assert _tier("tests/governance/test_x.py", change=ChangeType.CREATE) is RiskTier.BLOCKED


def test_a_create_that_names_an_existing_test_is_a_modification():
    assert _tier("tests/governance/test_remote_push_guard.py",
                 change=ChangeType.CREATE) is RiskTier.BLOCKED


@pytest.mark.parametrize("path", [
    "tests/conftest.py", "tests/some/new/dir/conftest.py", "conftest.py", "pytest.ini",
])
def test_pytest_configuration_is_the_cage_however_new(path):
    assert _tier(path, change=ChangeType.CREATE) is RiskTier.BLOCKED


def test_a_config_file_counts_only_when_it_configures_pytest(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance import workspace_resolver
    (tmp_path / "pyproject.toml").write_text("[project]\nname='x'\n")
    (tmp_path / "setup.cfg").write_text("[tool:pytest]\naddopts = -p no:x\n")
    monkeypatch.setattr(workspace_resolver, "resolve_repo_root", lambda *a, **k: tmp_path)
    assert _tier("pyproject.toml") is not RiskTier.BLOCKED
    assert _tier("setup.cfg") is RiskTier.BLOCKED
    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\naddopts='-x'\n")
    assert _tier("pyproject.toml") is RiskTier.BLOCKED


def test_guard_directories_widen_by_env_never_narrow(monkeypatch, tmp_path):
    from backend.core.ouroboros.governance import workspace_resolver
    (tmp_path / "tests" / "safety").mkdir(parents=True)
    (tmp_path / "tests" / "safety" / "test_floor.py").write_text("")
    monkeypatch.setattr(workspace_resolver, "resolve_repo_root", lambda *a, **k: tmp_path)
    assert _tier("tests/safety/test_floor.py") is RiskTier.SAFE_AUTO
    monkeypatch.setenv("JARVIS_RISK_CAGE_GUARD_EXTRA_DIRS", "tests/safety/")
    assert _tier("tests/safety/test_floor.py") is RiskTier.BLOCKED


def test_a_guard_check_that_faults_counts_as_touching(monkeypatch):
    from backend.core.ouroboros.governance import workspace_resolver

    def _broken(*_a, **_k):
        raise RuntimeError("boom")
    monkeypatch.setattr(workspace_resolver, "resolve_repo_root", _broken)
    assert _tier("backend/core/ordinary.py") is RiskTier.BLOCKED


# ---------------------------------------------------------------------------
# GATE classifies what was written
# ---------------------------------------------------------------------------

class _Orch:
    def __init__(self, root: Path, change: ChangeType = ChangeType.MODIFY, broken: bool = False):
        self._config = SimpleNamespace(project_root=root)
        self._stack = SimpleNamespace(risk_engine=RiskEngine())
        self._change, self._broken = change, broken

    def _build_profile(self, ctx):
        if self._broken:
            raise RuntimeError("no profile")
        return _profile(*ctx.target_files, change=self._change)


def _ctx(*files: str) -> OperationContext:
    return OperationContext.create(target_files=tuple(files), description="d", op_id="op-cage-1")


def _verdict(orch, ctx, written):
    return GATERunner(orch, None, None, RiskTier.SAFE_AUTO)._write_verdict(ctx, orch, written)


def test_writing_only_what_was_declared_changes_nothing():
    orch = _Orch(_REPO)
    assert _verdict(orch, _ctx("backend/x.py"), ["backend/x.py", str(_REPO / "backend/x.py")]) == (
        None, "", False)


def test_an_undeclared_cage_write_is_blocked():
    """Declared: one ordinary file. Written: that file and the air-gap test."""
    orch = _Orch(_REPO)
    floor, why, _ = _verdict(orch, _ctx("backend/x.py"),
                             ["backend/x.py", "tests/governance/test_remote_push_guard.py"])
    assert floor is RiskTier.BLOCKED
    assert "test_remote_push_guard.py" in why


def test_an_undeclared_ordinary_write_is_classified_not_demanded():
    """Three files trip the size rule: orange, but size is not a mandate."""
    orch = _Orch(_REPO)
    floor, why, asks = _verdict(orch, _ctx("backend/a.py"),
                                ["backend/a.py", "backend/b.py", "backend/c.py"])
    assert floor is RiskTier.APPROVAL_REQUIRED and not asks
    assert why.startswith("undeclared_writes:")


def test_undeclared_writes_that_cannot_be_classified_ask_a_person():
    floor, why, asks = _verdict(_Orch(_REPO, broken=True), _ctx("backend/a.py"),
                                ["backend/a.py", "backend/b.py"])
    assert floor is RiskTier.APPROVAL_REQUIRED and asks and "unclassifiable" in why


def test_settle_honours_a_floor_that_is_not_a_mandate():
    runner = GATERunner(None, None, None, RiskTier.SAFE_AUTO)
    got = runner._settle(RiskTier.SAFE_AUTO, RiskTier.APPROVAL_REQUIRED, "size",
                         asks_human=False, at_least=True)
    assert got is RiskTier.APPROVAL_REQUIRED and runner._review_demands == []
    runner._settle(RiskTier.SAFE_AUTO, RiskTier.APPROVAL_REQUIRED, "cage", at_least=True)
    assert runner._review_demands == ["cage"]


async def test_gate_blocks_a_candidate_that_writes_an_undeclared_cage_test(tmp_path):
    """Through the real GATE: the candidate declares one file and writes two."""
    from tests.governance.phase_runner.test_gate_runner_parity import _gate_ctx, _orch

    orch = _orch(tmp_path)
    ctx = _gate_ctx(tmp_path)
    declared = list(ctx.target_files)[0]
    candidate = {"files": [
        {"file_path": str(declared), "full_content": "x = 1\n"},
        {"file_path": "tests/governance/test_remote_push_guard.py", "full_content": "def test_x():\n    pass\n"},
    ]}
    result = await GATERunner(orch, None, candidate, RiskTier.SAFE_AUTO).run(ctx)
    steps = result.next_ctx.gate_evidence.tier_steps if result.next_ctx and result.next_ctx.gate_evidence else ()
    assert any("undeclared_writes" in why and to == "BLOCKED" for _f, to, why in steps), (result, steps)


# ---------------------------------------------------------------------------
# A red tier GATE settles ends the op at GATE
# ---------------------------------------------------------------------------

async def test_an_undeclared_cage_write_never_reaches_apply(tmp_path):
    """APPROVE asks only about APPROVAL_REQUIRED, so a BLOCKED verdict GATE
    reached used to walk on into APPLY. It ends here now."""
    from backend.core.ouroboros.governance.op_context import OperationPhase
    from tests.governance.phase_runner.test_gate_runner_parity import _gate_ctx, _orch

    orch = _orch(tmp_path)
    ctx = _gate_ctx(tmp_path)
    candidate = {"files": [
        {"file_path": str(list(ctx.target_files)[0]), "full_content": "x = 1\n"},
        {"file_path": "tests/governance/test_remote_push_guard.py", "full_content": "def test_x():\n    pass\n"},
    ]}
    result = await GATERunner(orch, None, candidate, RiskTier.SAFE_AUTO).run(ctx)
    assert result.next_phase is None and result.status == "fail"
    assert result.next_ctx.phase is OperationPhase.CANCELLED
    assert result.next_ctx.terminal_reason_code.startswith("gate_blocked:undeclared_writes")
    assert any(rec[1].name == "BLOCKED" for rec in orch.ledger_records)


async def test_the_order2_floor_ends_the_op_too(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance.meta import order2_classifier
    from tests.governance.phase_runner.test_gate_runner_parity import _gate_ctx, _orch

    monkeypatch.setattr(order2_classifier, "apply_order2_floor_safe",
                        lambda tier, files, op_id="", repo="jarvis": RiskTier.ORDER_2_GOVERNANCE)
    orch = _orch(tmp_path)
    ctx = _gate_ctx(tmp_path)
    result = await GATERunner(orch, None, None, RiskTier.SAFE_AUTO).run(ctx)
    assert result.next_phase is None
    assert result.next_ctx.terminal_reason_code.startswith("gate_order_2_governance:")


async def test_orange_still_goes_to_approve(tmp_path, monkeypatch):
    from backend.core.ouroboros.governance.op_context import OperationPhase
    from tests.governance.phase_runner.test_gate_runner_parity import _gate_ctx, _orch
    monkeypatch.setenv("JARVIS_NOTIFY_APPLY_DELAY_S", "0")
    result = await GATERunner(_orch(tmp_path), None, None, RiskTier.APPROVAL_REQUIRED).run(_gate_ctx(tmp_path))
    assert result.next_phase is OperationPhase.APPROVE
