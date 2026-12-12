"""The paid-lane authority belongs to neither the engine nor O+V; what only O+V knows registers into it.

Ferrari PR2-2b (reports/ferrari-pr2-audit-2026-11-25.md §4; operator's
decision 2026-11-26: "neutral core, O+V registers"). ``paid_lanes`` moved to
``backend.core.paid_lanes`` and imports nothing from O+V. O+V's economic
ledger (a lane observed unfunded) and Aegis (which can hold every key)
register into it as a veto and a credential source, from O+V's half -- the
old name, the same module -- which the kernel loads at boot before anything
dispatches. A process with no O+V (a consumer build) answers from the
configuration alone.
"""
from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from backend.core import paid_lanes as pl

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def clean(monkeypatch):
    """No registrations but the test's own; the verdict cache emptied; restored after."""
    saved_vetoes, saved_sources = dict(pl._VETOES), dict(pl._CREDENTIAL_SOURCES)
    pl._VETOES.clear()
    pl._CREDENTIAL_SOURCES.clear()
    pl.reset_for_tests()
    monkeypatch.setenv(pl.MASTER_ENV, "true")
    for lane in pl.PAID_LANES:
        monkeypatch.delenv(lane.credential_env, raising=False)
        monkeypatch.delenv(lane.enabled_env, raising=False)
        monkeypatch.delenv(f"JARVIS_PROVIDER_{lane.name.upper()}_DISABLED", raising=False)
    yield
    pl._VETOES.clear()
    pl._VETOES.update(saved_vetoes)
    pl._CREDENTIAL_SOURCES.clear()
    pl._CREDENTIAL_SOURCES.update(saved_sources)
    pl.reset_for_tests()


LANE = pl.PAID_LANES[0]


# ------------------------------------------------------------------ neutral
def test_the_authority_imports_nothing_from_o_v():
    tree = ast.parse((REPO / "backend/core/paid_lanes.py").read_text(encoding="utf-8"))
    found = [ast.unparse(n) for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))
             and "ouroboros" in ast.unparse(n)]
    assert found == []


@pytest.mark.parametrize("rel", ["backend/core/ghost_watch.py", "backend/core/ghost_task.py",
                                 "backend/vision/lean_loop.py"])
def test_the_engine_asks_the_neutral_authority(rel):
    tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
    imports = [ast.unparse(n) for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert not [i for i in imports if "governance.paid_lanes" in i or "governance import paid_lanes" in i]
    assert [i for i in imports if i.startswith("from backend.core.paid_lanes import")]


def test_the_old_name_is_the_same_module_and_a_patch_through_it_reaches_the_code(monkeypatch):
    from backend.core.ouroboros.governance import paid_lanes as old
    assert old is pl
    monkeypatch.setattr("backend.core.ouroboros.governance.paid_lanes.paid_lane_allowed", lambda provider: "patched")
    assert pl.paid_lane_allowed("claude") == "patched"


def test_the_authority_and_its_o_v_half_are_protected():
    from backend.core.ouroboros.governance import protected_zones as pz
    for rel in ("backend/core/paid_lanes.py", "backend/core/ouroboros/governance/paid_lanes.py"):
        found = pz.zone_of(rel, REPO)
        assert found is not None and found.zone == "spend_and_routing", rel


def test_the_flag_registry_names_the_authority_where_it_lives():
    from backend.core.ouroboros.governance import flag_registry_seed as seed
    text = Path(seed.__file__).read_text(encoding="utf-8")
    assert "governance/paid_lanes.py" not in text and "backend/core/paid_lanes.py" in text
    assert (REPO / "backend/core/paid_lanes.py").is_file()


# ------------------------------------------------------------------ vetoes
def test_a_registered_veto_refuses_the_lane_with_its_reason_under_any_alias(clean):
    asked = []
    pl.register_veto("ledger", lambda names: asked.append(names) or "observed 402")
    verdict = pl.allowed_verdict(LANE.name)
    assert not verdict.allowed and "observed 402" in verdict.reason
    assert asked == [(LANE.name, *LANE.aliases)]
    assert pl.paid_lane_switched_on(LANE.name)                      # a veto never touches the switches


def test_a_veto_that_raises_or_says_nothing_never_blocks_and_the_first_reason_wins(clean):
    def broken(names):
        raise RuntimeError("ledger unreadable")
    pl.register_veto("a_broken", broken)
    pl.register_veto("b_quiet", lambda names: None)
    assert pl.allowed_verdict(LANE.name).allowed
    pl.register_veto("c_dead", lambda names: "x" * 500)
    pl.register_veto("d_also", lambda names: "second")
    verdict = pl.allowed_verdict(LANE.name)
    assert not verdict.allowed and verdict.reason.count("x") == 160   # bounded, the first that answered


def test_registering_or_removing_a_veto_is_seen_at_once(clean):
    assert pl.allowed_verdict(LANE.name).allowed                     # cached as allowed
    pl.register_veto("ledger", lambda names: "unfunded")
    assert not pl.allowed_verdict(LANE.name).allowed                 # the cache did not hide it
    pl.register_veto("ledger", None)
    assert pl.allowed_verdict(LANE.name).allowed and pl.registered()["vetoes"] == ()


def test_a_lane_switched_off_is_off_whatever_the_vetoes_say(clean, monkeypatch):
    pl.register_veto("ledger", lambda names: None)
    monkeypatch.setenv(pl.MASTER_ENV, "false")
    assert not pl.allowed_verdict(LANE.name).allowed


# ------------------------------------------------------------------ credential sources
def test_a_credential_source_configures_every_lane_and_one_that_fails_holds_nothing(clean):
    assert not pl.paid_lane_configured(LANE.name)                    # no key, nothing registered
    pl.register_credential_source("holder", lambda: True)
    assert pl.paid_lane_configured(LANE.name) and pl.any_paid_lane_configured()

    def broken():
        raise RuntimeError("daemon gone")
    pl.register_credential_source("holder", broken)
    assert not pl.paid_lane_configured(LANE.name)
    pl.register_credential_source("holder", None)
    assert pl.registered()["credential_sources"] == ()


def test_a_key_in_the_environment_configures_the_lane_with_nothing_registered(clean, monkeypatch):
    monkeypatch.setenv(LANE.credential_env, "k")
    assert pl.paid_lane_configured(LANE.name)


# ------------------------------------------------------------------ O+V registers, lazily
_PROBE = r"""
import json, os, sys
os.environ["JARVIS_PAID_LANES_ENABLED"] = "true"
{setup}
from backend.core import paid_lanes as pl
lane = pl.PAID_LANES[0]
out = {{"registered": {{k: list(v) for k, v in pl.registered().items()}},
       "economic_loaded": "backend.core.ouroboros.governance.economic_state" in sys.modules,
       "aegis_loaded": "backend.core.ouroboros.aegis.client" in sys.modules,
       "configured": pl.paid_lane_configured(lane.name)}}
{after}
print(json.dumps(out))
"""


def probe(setup="", after=""):
    env = {k: v for k, v in __import__("os").environ.items()
           if not k.startswith(("JARVIS_AEGIS", "ANTHROPIC_API_KEY", "DOUBLEWORD_API_KEY"))}
    done = subprocess.run([sys.executable, "-c", _PROBE.format(setup=setup, after=after)], cwd=str(REPO),
                          env={**env, "PYTHONPATH": str(REPO)}, capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr[-1500:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_a_process_with_no_o_v_answers_from_the_configuration_alone():
    found = probe()
    assert found["registered"] == {"vetoes": [], "credential_sources": []}
    assert not found["economic_loaded"] and not found["aegis_loaded"] and not found["configured"]


def test_o_v_s_half_registers_both_without_importing_either_until_asked():
    found = probe(setup="import backend.core.ouroboros.governance.paid_lanes",
                  after="out['aegis_after'] = 'backend.core.ouroboros.aegis.client' in sys.modules\n"
                        "out['economic_after'] = 'backend.core.ouroboros.governance.economic_state' in sys.modules")
    assert found["registered"] == {"vetoes": ["economic_state"], "credential_sources": ["aegis"]}
    assert not found["economic_loaded"] and not found["aegis_loaded"]   # registering imported neither
    assert found["aegis_after"] and not found["configured"]           # asked by "configured": imported then
    assert not found["economic_after"]                                # no verdict asked: still not imported


def test_aegis_holding_the_keys_configures_the_lanes_through_o_v_s_half():
    found = probe(setup='os.environ["JARVIS_AEGIS_URL"] = "http://127.0.0.1:1"\n'
                        'os.environ["JARVIS_AEGIS_BOOTSTRAP_PSK"] = "p"\n'
                        "import backend.core.ouroboros.governance.paid_lanes")
    assert found["configured"]


def test_the_economic_ledger_refuses_a_lane_it_saw_unfunded_through_o_v_s_half():
    found = probe(setup="import backend.core.ouroboros.governance.paid_lanes\n"
                        "from backend.core.ouroboros.governance import economic_state as es\n"
                        "es.economic_view = lambda name: {'state': es.ECONOMIC, 'reason': 'credit balance too low'}",
                  after="v = pl.allowed_verdict(lane.name); out['allowed'] = v.allowed; out['reason'] = v.reason")
    assert found["allowed"] is False and "credit balance too low" in found["reason"]


def test_the_kernel_registers_o_v_s_half_before_anything_dispatches():
    """``_startup_impl``'s first statements: the policy file read, then O+V's
    half of the paid-lane authority -- before any component starts."""
    source = (REPO / "unified_supervisor.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    impl = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == "_startup_impl")
    body = [n for n in impl.body if not (isinstance(n, ast.Expr) and isinstance(n.value, ast.Constant))]
    first = [ast.unparse(n) for n in body[:3]]
    assert first[0] == "from backend.core import policy_file as _policy_file"
    assert first[1] == "await _policy_file.prewarm()"
    assert first[2] == "from backend.core.ouroboros.governance import paid_lanes as _ov_paid_lanes"


def test_with_no_source_holding_credentials_the_answer_is_a_plain_no(clean):
    assert pl._credentials_held_elsewhere() is False
    pl.register_credential_source("quiet", lambda: False)
    assert pl._credentials_held_elsewhere() is False
    pl.register_credential_source("holder", lambda: True)
    assert pl._credentials_held_elsewhere() is True


def test_o_v_s_economic_veto_says_why_or_that_the_lane_was_observed_unfunded(monkeypatch):
    import backend.core.ouroboros.governance.paid_lanes  # noqa: F401 -- O+V's half registers its veto
    from backend.core.ouroboros.governance import economic_state as es
    veto = pl._VETOES["economic_state"]
    views = {"claude": {"state": es.ECONOMIC, "reason": "credit balance too low"}, "anthropic": {"state": es.ECONOMIC}}
    monkeypatch.setattr(es, "economic_view", lambda name: views.get(name))
    assert veto(("claude",)) == "credit balance too low"
    assert veto(("dw", "anthropic")) == "observed out of funds"           # no reason recorded: still unfunded
    monkeypatch.setattr(es, "economic_view", lambda name: {"state": "healthy"})
    assert veto(("claude", "anthropic")) is None
