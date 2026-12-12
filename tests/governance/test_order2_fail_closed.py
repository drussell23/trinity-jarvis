"""The Order-2 manifest and the governance-boundary floor fail closed.

Paper §114.8 defects 2 and 14:

* #70787 deleted ``.jarvis/order2_manifest.yaml`` (force-added into a
  gitignored runtime folder) and the loader's ``FILE_MISSING`` meant
  "no Order-2 enforcement". The manifest now lives tracked beside its
  loader, and a missing / unreadable / symlinked / empty / invalid
  manifest makes every governance-package path Order-2.
* ``risk_tier_floor._governance_boundary_floor`` returned no floor, in
  silence, when the boundary gate could not be imported or raised. It
  now returns ``approval_required`` and says so once.

Every subject here is a tmp_path file or a path string; nothing is
written to the repo.
"""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from backend.core.ouroboros.governance import risk_tier_floor
from backend.core.ouroboros.governance.meta import order2_classifier
from backend.core.ouroboros.governance.meta.order2_classifier import (
    apply_order2_floor,
    classify_order2_match,
)
from backend.core.ouroboros.governance.meta.order2_manifest import (
    ManifestLoadStatus,
    get_default_manifest,
    load_manifest,
    manifest_path,
    reset_default_manifest,
)
from backend.core.ouroboros.governance.meta.shadow_replay import (
    ReplayLoadStatus,
    corpus_root,
    load_corpus,
)
from backend.core.ouroboros.governance.risk_engine import RiskTier

_REPO = Path(__file__).resolve().parent.parent.parent
_GATE_MODULE = "backend.core.ouroboros.governance.governance_boundary_gate"
_GOV_PATH = "backend/core/ouroboros/governance/orchestrator.py"
_GOV_UNLISTED = "backend/core/ouroboros/governance/some_new_module.py"
_APP_PATH = "backend/voice/wake_word.py"
_ONE_ENTRY = """schema_version: 1
entries:
  - repo: jarvis
    path_glob: backend/x.py
    rationale: test
    added: "2026-04-26"
    added_by: operator
"""


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    for name in (
        "JARVIS_ORDER2_MANIFEST_LOADED",
        "JARVIS_ORDER2_MANIFEST_PATH",
        "JARVIS_ORDER2_RISK_CLASS_ENABLED",
        "JARVIS_GOVERNANCE_BOUNDARY_GATE_ENABLED",
        "JARVIS_SHADOW_PIPELINE_ENABLED",
        "JARVIS_SHADOW_REPLAY_CORPUS_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        risk_tier_floor, "_boundary_fault_logged", False, raising=False,
    )
    monkeypatch.setattr(
        order2_classifier, "_logged_faults", set(), raising=False,
    )
    reset_default_manifest()
    yield
    reset_default_manifest()


def _use_manifest(monkeypatch, path: Path) -> None:
    monkeypatch.setenv("JARVIS_ORDER2_MANIFEST_PATH", str(path))
    reset_default_manifest()


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(_REPO), *args],
        capture_output=True, text=True, timeout=30, check=False,
    )


# ---------------------------------------------------------------------------
# Structural: the manifest cannot silently vanish again
# ---------------------------------------------------------------------------


def test_default_manifest_is_tracked_and_not_ignored():
    """The default manifest and replay corpus are in git and outside
    every ignore rule, so a sweeping stage cannot delete them unseen."""
    rels = [
        manifest_path().resolve().relative_to(_REPO).as_posix(),
        (corpus_root() / "manifest.yaml").resolve()
        .relative_to(_REPO).as_posix(),
    ]
    for rel in rels:
        assert _git("ls-files", "--error-unmatch", rel).returncode == 0, rel
        assert _git("check-ignore", "-q", rel).returncode == 1, rel


def test_default_manifest_loads_from_any_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    m = load_manifest()
    assert m.status is ManifestLoadStatus.LOADED, m.notes
    assert m.notes == ()
    # A loaded manifest is authoritative: listed paths are Order-2,
    # unlisted ones (in or out of the package) are not.
    assert classify_order2_match([_GOV_PATH], manifest=m) is True
    assert classify_order2_match([_GOV_UNLISTED], manifest=m) is False
    assert classify_order2_match(["no/such/path.py"], manifest=m) is False


def test_every_literal_manifest_entry_exists():
    """A literal (non-glob) entry naming a file that is not there is
    a stale entry: the old self-reference pointed into .jarvis/."""
    m = load_manifest()
    assert m.status is ManifestLoadStatus.LOADED
    for entry in m.entries:
        if not any(c in entry.path_glob for c in "*?["):
            assert (_REPO / entry.path_glob).is_file(), entry.path_glob


def test_manifest_lists_itself():
    rel = manifest_path().resolve().relative_to(_REPO).as_posix()
    assert load_manifest().matches("jarvis", rel)


def test_default_replay_corpus_loads_from_any_cwd(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    c = load_corpus()
    assert c.status is ReplayLoadStatus.LOADED, c.notes
    assert len(c.snapshots) >= 1


# ---------------------------------------------------------------------------
# Adversarial manifests: every failed load fails closed
# ---------------------------------------------------------------------------


def _bad_manifests(tmp_path: Path):
    good = tmp_path / "good.yaml"
    good.write_text(_ONE_ENTRY, encoding="utf-8")
    cases = {
        "missing": tmp_path / "absent.yaml",
        "empty_file": tmp_path / "empty.yaml",
        "zero_entries": tmp_path / "zero.yaml",
        "malformed_yaml": tmp_path / "bad.yaml",
        "not_mapping": tmp_path / "list.yaml",
        "one_bad_entry": tmp_path / "mixed.yaml",
        "wrong_version": tmp_path / "v99.yaml",
    }
    cases["empty_file"].write_text("", encoding="utf-8")
    cases["zero_entries"].write_text(
        "schema_version: 1\nentries: []\n", encoding="utf-8",
    )
    cases["malformed_yaml"].write_text("a: b: c: ::", encoding="utf-8")
    cases["not_mapping"].write_text("- 1\n- 2\n", encoding="utf-8")
    cases["one_bad_entry"].write_text(
        _ONE_ENTRY + "  - repo: bogus\n    path_glob: y\n",
        encoding="utf-8",
    )
    cases["wrong_version"].write_text(
        _ONE_ENTRY.replace("schema_version: 1", "schema_version: 99"),
        encoding="utf-8",
    )
    return cases


@pytest.mark.parametrize("case", [
    "missing", "empty_file", "zero_entries", "malformed_yaml",
    "not_mapping", "one_bad_entry", "wrong_version",
])
def test_failed_manifest_makes_governance_paths_order2(
    monkeypatch, tmp_path, case,
):
    _use_manifest(monkeypatch, _bad_manifests(tmp_path)[case])
    m = get_default_manifest()
    assert m.fails_closed
    assert m.entries == ()
    assert classify_order2_match([_GOV_PATH]) is True
    assert classify_order2_match([_GOV_UNLISTED]) is True
    assert classify_order2_match([_APP_PATH, _GOV_PATH]) is True
    assert apply_order2_floor(
        RiskTier.SAFE_AUTO, [_GOV_PATH],
    ) is RiskTier.ORDER_2_GOVERNANCE
    # Bounded by the governance package: ordinary code is not frozen.
    assert classify_order2_match([_APP_PATH]) is False
    # The operator's explicit off switch still turns the class off.
    monkeypatch.setenv("JARVIS_ORDER2_MANIFEST_LOADED", "false")
    reset_default_manifest()
    assert not get_default_manifest().fails_closed
    assert classify_order2_match([_GOV_PATH]) is False


def test_symlinked_manifest_is_refused(monkeypatch, tmp_path):
    """A link at the manifest path could point the governance list at
    any permissive file: it is refused and fails closed."""
    target = tmp_path / "permissive.yaml"
    target.write_text(_ONE_ENTRY, encoding="utf-8")
    link = tmp_path / "order2_manifest.yaml"
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("this platform user cannot create symlinks")
    m = load_manifest(path=link)
    assert m.status is ManifestLoadStatus.FILE_UNREADABLE
    assert m.fails_closed
    _use_manifest(monkeypatch, link)
    assert classify_order2_match([_GOV_PATH]) is True


def test_failed_manifest_is_logged_once(monkeypatch, tmp_path, caplog):
    _use_manifest(monkeypatch, tmp_path / "absent.yaml")
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            classify_order2_match([_GOV_PATH])
    hits = [r for r in caplog.records if "failing closed" in r.getMessage()]
    assert len(hits) == 1
    assert "FILE_MISSING" in hits[0].getMessage()


# ---------------------------------------------------------------------------
# The boundary gate raising: import and evaluate
# ---------------------------------------------------------------------------


def _break_gate_import(monkeypatch):
    monkeypatch.setitem(sys.modules, _GATE_MODULE, None)


def _break_gate_evaluate(monkeypatch):
    import backend.core.ouroboros.governance.governance_boundary_gate as g

    def _boom(*_a, **_kw):
        raise RuntimeError("gate fault (test)")

    monkeypatch.setattr(g, "evaluate_target_files", _boom)
    monkeypatch.setattr(g, "governance_paths", _boom, raising=False)


@pytest.mark.parametrize("breaker", [_break_gate_import, _break_gate_evaluate])
def test_raising_gate_floors_at_approval_required(monkeypatch, breaker):
    assert risk_tier_floor.recommended_floor(target_files=[_APP_PATH]) is None
    breaker(monkeypatch)
    assert (
        risk_tier_floor.recommended_floor(target_files=[_APP_PATH])
        == "approval_required"
    )
    assert "fail closed" in risk_tier_floor.floor_reason(
        target_files=[_APP_PATH],
    )
    # No targets: nothing for the gate to decide, so no floor.
    assert risk_tier_floor.recommended_floor(target_files=[]) is None


@pytest.mark.parametrize("breaker", [_break_gate_import, _break_gate_evaluate])
def test_raising_gate_is_logged_once(monkeypatch, caplog, breaker):
    breaker(monkeypatch)
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            risk_tier_floor.recommended_floor(target_files=[_APP_PATH])
    hits = [
        r for r in caplog.records
        if "boundary gate failed" in r.getMessage()
        and r.levelno >= logging.WARNING
    ]
    assert len(hits) == 1


@pytest.mark.parametrize("breaker", [_break_gate_import, _break_gate_evaluate])
def test_missing_manifest_and_raising_gate_is_order2(
    monkeypatch, tmp_path, caplog, breaker,
):
    _use_manifest(monkeypatch, tmp_path / "absent.yaml")
    breaker(monkeypatch)
    with caplog.at_level(logging.WARNING):
        assert classify_order2_match([_APP_PATH]) is True
        assert classify_order2_match([_APP_PATH]) is True
    hits = [
        r for r in caplog.records
        if "boundary gate failed" in r.getMessage()
    ]
    assert len(hits) == 1


# ---------------------------------------------------------------------------
# The classifier raising behind the GATE seam (apply_order2_floor_safe)
# ---------------------------------------------------------------------------


def _break_classifier(monkeypatch):
    def _boom(*_a, **_kw):
        raise RuntimeError("classifier fault (test)")

    monkeypatch.setattr(order2_classifier, "apply_order2_floor", _boom)


def test_raising_classifier_floors_at_order2(monkeypatch, caplog):
    from backend.core.ouroboros.governance.meta.order2_classifier import (
        apply_order2_floor_safe,
    )
    _break_classifier(monkeypatch)
    with caplog.at_level(logging.WARNING):
        for _ in range(3):
            assert apply_order2_floor_safe(
                RiskTier.SAFE_AUTO, [_APP_PATH], op_id="op-test",
            ) is RiskTier.ORDER_2_GOVERNANCE
    hits = [
        r for r in caplog.records
        if "ORDER_2 classifier failed" in r.getMessage()
        and r.levelno >= logging.WARNING
    ]
    assert len(hits) == 1
    # No targets: nothing to classify, the tier stands.
    assert apply_order2_floor_safe(
        RiskTier.NOTIFY_APPLY, [],
    ) is RiskTier.NOTIFY_APPLY


async def test_raising_classifier_ends_the_op_at_gate(tmp_path, monkeypatch):
    """Through the real GATE runner: a classifier fault is not a pass."""
    from backend.core.ouroboros.governance.phase_runners.gate_runner import (
        GATERunner,
    )
    from tests.governance.phase_runner.test_gate_runner_parity import (
        _gate_ctx,
        _orch,
    )
    _break_classifier(monkeypatch)
    result = await GATERunner(
        _orch(tmp_path), None, None, RiskTier.SAFE_AUTO,
    ).run(_gate_ctx(tmp_path))
    assert result.next_phase is None
    assert result.next_ctx.terminal_reason_code.startswith(
        "gate_order_2_governance:",
    )


async def test_broken_classifier_import_cannot_drop_gate_floor(
    tmp_path, monkeypatch,
):
    """A classifier import that fails at GATE time used to be swallowed
    at DEBUG and the op kept its tier. GATE now holds the module from
    load time, so the floor still applies."""
    from backend.core.ouroboros.governance.phase_runners.gate_runner import (
        GATERunner,
    )
    from tests.governance.phase_runner.test_gate_runner_parity import (
        _gate_ctx,
        _orch,
    )
    monkeypatch.setattr(
        order2_classifier, "apply_order2_floor_safe",
        lambda tier, files, op_id="", repo="jarvis": RiskTier.ORDER_2_GOVERNANCE,
    )
    monkeypatch.setitem(sys.modules, order2_classifier.__name__, None)
    result = await GATERunner(
        _orch(tmp_path), None, None, RiskTier.SAFE_AUTO,
    ).run(_gate_ctx(tmp_path))
    assert result.next_phase is None
    assert result.next_ctx.terminal_reason_code.startswith(
        "gate_order_2_governance:",
    )
