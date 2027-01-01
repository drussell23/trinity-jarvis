"""O+V starts its own jobs: a signed goal reaches the intake, a goal over documents needs no
declared symbol, background work has a model, and a refusal says why (live run 2026-12-31)."""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from backend.core import autonomy_posture as ap
from backend.core import policy_file, spend_pools
from backend.core.ouroboros.governance import capability_assurance as ca
from backend.core.ouroboros.governance import dw_catalog_classifier as dcc
from backend.core.ouroboros.governance import operator_goal_sanction as ogs
from backend.core.ouroboros.governance import provider_topology as pt

POLICY = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
PRICE_ENVS = [f"JARVIS_DW_CLASSIFIER_{r}_MAX_OUT_PRICE" for r in ("COMPLEX", "STANDARD", "BACKGROUND", "SPECULATIVE")]


@pytest.fixture
def armed(monkeypatch):
    for name in ("JARVIS_SINGLE_FILE_DIFF_SCHEMA_ENABLED", "JARVIS_WAVE3_PARALLEL_DISPATCH_ENABLED"):
        monkeypatch.setenv(name, "true")
    monkeypatch.delenv("JARVIS_REMOTE_PUSH_AIRGAP", raising=False)


@pytest.fixture
def no_price_env(monkeypatch):
    for name in PRICE_ENVS:
        monkeypatch.delenv(name, raising=False)


# -- the posture arms what its own jobs need ---------------------------------------------------------------

@pytest.mark.parametrize("address", ["autonomy_presets.production_soak", "ov_sibling.autonomy"])
def test_both_postures_let_signed_goals_run_and_background_work_use_claude_when_idle(address):
    env = {}
    ap.impose({k: v for k, v in ap.named(address).items() if k != ap.SENTINEL}, env)
    assert env["JARVIS_DELEGATED_PROVENANCE_ENABLED"] == "true"
    assert env["JARVIS_TOPOLOGY_IDLE_CASCADE_ARMED"] == "true"


# -- a goal over documents ------------------------------------------------------------------------------------

@pytest.mark.parametrize("name", ["docs/README.md", "reports/a.txt", "config/x.yaml"])
def test_a_file_that_holds_no_symbols_needs_none_declared(armed, name):
    verdict = ca.preflight_verdict(target_files=(name,), target_symbols=())
    assert verdict.ok, verdict.render()


@pytest.mark.parametrize("name", ["backend/a.py", "backend/a.PY", "stubs/a.pyi"])
def test_code_still_declares_what_it_changes(armed, name):
    verdict = ca.preflight_verdict(target_files=(name,), target_symbols=())
    assert not verdict.ok and verdict.checks["declared_symbols"] is False


def test_a_goal_that_names_no_file_is_not_taken_for_a_document(armed):
    assert ca.preflight_verdict(target_files=(), target_symbols=()).checks["declared_symbols"] is False


# -- a refusal says why -----------------------------------------------------------------------------------------

def test_a_refused_goal_names_the_reason(monkeypatch):
    monkeypatch.setenv("JARVIS_DELEGATED_PROVENANCE_ENABLED", "false")
    assert ogs.refusal_of("goal-1", ("docs/README.md",)) == "master_disabled"
    monkeypatch.setenv("JARVIS_DELEGATED_PROVENANCE_ENABLED", "true")
    monkeypatch.setenv("JARVIS_ROADMAP_PATH", "/nonexistent/roadmap.yaml")
    assert ogs.refusal_of("goal-1", ("docs/README.md",)) == "roadmap_unavailable"
    assert ogs.refusal_of("", ("docs/README.md",)) == "no_goal_or_files"
    assert ogs.refusal_of("goal-1", ()) == "no_goal_or_files"


def test_an_envelope_that_is_not_built_is_said_in_the_log(monkeypatch, caplog):
    monkeypatch.setenv("JARVIS_DELEGATED_PROVENANCE_ENABLED", "false")
    with caplog.at_level("WARNING", logger=ogs.logger.name):
        assert ogs.build_scoped_envelope(goal_id="goal-1", description="d", target_files=("docs/README.md",)) is None
    assert "goal-1" in caplog.text and "master_disabled" in caplog.text


# -- background work has a model ------------------------------------------------------------------------------

def test_the_price_a_route_may_pay_is_the_policys(no_price_env):
    routes = yaml.safe_load(POLICY.read_text())["doubleword_topology"]["routes"]
    assert routes["background"]["max_out_price_per_m"] == 2.50
    for route in ("complex", "standard", "background", "speculative"):
        assert dcc.gate_for_route(route).max_out_price_per_m == routes[route]["max_out_price_per_m"]


def test_the_environment_still_outranks_the_policy(monkeypatch):
    monkeypatch.setenv("JARVIS_DW_CLASSIFIER_BACKGROUND_MAX_OUT_PRICE", "0.75")
    assert dcc.gate_for_route("background").max_out_price_per_m == 0.75


@pytest.mark.parametrize("declared", [{}, {"max_out_price_per_m": "cheap"}, {"max_out_price_per_m": -1},
                                      {"max_out_price_per_m": True}, {"max_out_price_per_m": float("nan")}])
def test_a_price_that_does_not_hold_admits_no_priced_model(no_price_env, monkeypatch, declared):
    monkeypatch.setattr(policy_file, "section", lambda name: {"routes": {"background": declared}})
    assert dcc.gate_for_route("background").max_out_price_per_m == 0.0


def test_the_dw_walk_asks_for_the_fallback_that_holds_now():
    """The walk over DoubleWord's models read the static word, so an armed idle cascade never reached it."""
    import inspect
    from backend.core.ouroboros.governance.candidate_generator import CandidateGenerator
    src = inspect.getsource(CandidateGenerator._dispatch_via_sentinel)
    assert "topology.effective_fallback_for_route(" in src and "fallback_tolerance_for_route(" not in src


def test_background_work_goes_to_claude_when_the_user_is_idle_and_waits_when_not(monkeypatch):
    for name in ("JARVIS_TOPOLOGY_SENTINEL_ENABLED", "JARVIS_JPRIME_HEALTHY", "JARVIS_CLAUDE_DAILY_CAP_USD"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_TOPOLOGY_IDLE_CASCADE_ARMED",
                       ap.environment(ap.named("ov_sibling.autonomy"))["JARVIS_TOPOLOGY_IDLE_CASCADE_ARMED"])
    topology = pt.get_topology()
    monkeypatch.setattr(spend_pools, "live_now", lambda: "")
    assert topology.is_dw_blocked_for_route("background")[2] == "cascade_to_claude"
    monkeypatch.setattr(spend_pools, "live_now", lambda: "speaking")
    assert topology.is_dw_blocked_for_route("background")[2] == "skip_and_queue"


# -- the limits (operator, 2026-12-31) ---------------------------------------------------------------------------

def test_the_limits_agree_with_each_other():
    found = yaml.safe_load(POLICY.read_text())
    pool = found["spend_pools"]["pools"]["ouroboros_autonomous"]["daily_cap_usd"]
    goal = found["task_budget"]["profiles"]["ouroboros_goal"]
    assert next(_values(found, "cost_gate"))["daily_budget_usd"] == pool == 2.00
    assert (goal["task_soft_cap_usd"], goal["task_hard_cap_usd"]) == (0.75, 1.00)
    assert goal["task_hard_cap_usd"] <= found["allowance"]["per_op_usd"]
    assert found["allowance"]["per_day_usd"] == 5.00


def _values(tree, key):
    if isinstance(tree, dict):
        for name, value in tree.items():
            if name == key:
                yield value
            yield from _values(value, key)
