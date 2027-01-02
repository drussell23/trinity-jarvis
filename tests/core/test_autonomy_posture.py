"""backend.core.autonomy_posture -- each setting of an O+V's run declared once, resolved by one function.

``production_soak`` is a preset of the same keys ``ov_sibling.autonomy``
declares; both go through the same validation and the same table, so they
cannot drift -- and the soak's numbers live in the policy, not in a script.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict

import pytest

from backend.core import autonomy_posture as ap
from backend.core import policy_file

SOAK = "autonomy_presets.production_soak"
SENTINEL_FLAGS = ("JARVIS_SENTINEL_MODE_ENABLED", "JARVIS_GOAL_DISCOVERY_ENABLED")
#: Autonomy stage 1 (operator, 2026-12-07): declared in both postures.
STAGE_1 = {"proactive_mode": True, "resting_floor": "approval_required", "first_contact_rung": "approval_required",
           "opportunity_miner": True, "runtime_health": True, "signed_goals": True, "idle_cascade": True}
STAGE_1_ENV = {"JARVIS_PROACTIVE_MODE_ENABLED": "true", "JARVIS_MIN_RISK_TIER": "approval_required",
               "JARVIS_PROACTIVE_MODE_FIRST_CONTACT": "approval_required",
               "JARVIS_OPPORTUNITY_MINER_SENSOR_ENABLED": "true", "JARVIS_RUNTIME_HEALTH_SENSOR_ENABLED": "true",
               "JARVIS_DELEGATED_PROVENANCE_ENABLED": "true", "JARVIS_TOPOLOGY_IDLE_CASCADE_ARMED": "true"}


def args() -> SimpleNamespace:
    return SimpleNamespace(cost_cap=0.71, idle_timeout=600.0, max_wall_seconds=7.0)


# -- one validation ---------------------------------------------------------------------------------------

def test_a_declaration_keeps_only_what_it_declares_in_the_kind_each_key_holds():
    assert ap.resolve({}) == {}
    assert ap.resolve({"sentinel": False, "idle_stop_s": 0, "session_cost_cap_usd": 25, "oracle_lifecycle": "eager",
                       "quarantine_max_per_window": 3.0}) == {
        "sentinel": False, "idle_stop_s": 0.0, "session_cost_cap_usd": 25.0, "oracle_lifecycle": "eager",
        "quarantine_max_per_window": 3}
    assert isinstance(ap.resolve({"quarantine_max_per_window": 3.0})["quarantine_max_per_window"], int)


@pytest.mark.parametrize("declared, why", [
    ("soak", "a posture is a mapping"),
    ({"production_soak": True}, "'production_soak' is not a setting"),
    ({"sentinel": 1}, "sentinel is true or false"),
    ({"oracle_isolation": "yes"}, "oracle_isolation is true or false"),
    ({"idle_stop_s": "0"}, "idle_stop_s is a number"),
    ({"idle_stop_s": True}, "idle_stop_s is a number"),
    ({"idle_stop_s": -0.1}, "idle_stop_s is zero or more"),
    ({"wall_clock_cap_s": -1}, "wall_clock_cap_s is zero or more"),
    ({"session_cost_cap_usd": 0}, "session_cost_cap_usd is above zero"),
    ({"session_cost_cap_usd": -5}, "session_cost_cap_usd is above zero"),
    ({"oracle_lifecycle": "lazy"}, "oracle_lifecycle is one of eager, on_demand"),
    ({"quarantine_max_per_window": 0}, "a whole number of at least 1"),
    ({"quarantine_max_per_window": 2.5}, "a whole number of at least 1"),
])
def test_a_declaration_that_does_not_hold_is_refused_whole(declared, why):
    with pytest.raises(ValueError, match=why):
        ap.resolve(declared)


def test_every_key_has_one_switch_and_no_two_share_one():
    switches = [f.env for f in ap.FIELDS if f.env]
    assert len(switches) == len(set(switches)) == len(ap.FIELDS) - 1      # the Sentinel goes through its own arming
    assert [f.key for f in ap.FIELDS if not f.env] == [ap.SENTINEL]
    assert {f.key: (f.arg, f.flag) for f in ap.FIELDS if f.arg} == {
        "idle_stop_s": ("idle_timeout", "--idle-timeout"),
        "wall_clock_cap_s": ("max_wall_seconds", "--max-wall-seconds"),
        "session_cost_cap_usd": ("cost_cap", "--cost-cap")}


# -- the policy's postures ------------------------------------------------------------------------------------

def test_the_soak_preset_and_the_siblings_posture_are_the_same_keys_from_the_same_resolver():
    soak, sibling = ap.named(SOAK), ap.named("ov_sibling.autonomy")
    known = {f.key for f in ap.FIELDS}
    assert set(soak) <= known and set(sibling) <= known
    assert soak == {"idle_stop_s": 0.0, "wall_clock_cap_s": 0.0, "session_cost_cap_usd": 25.0,
                    "oracle_isolation": True, "boot_recovery_quarantine": True, **STAGE_1}
    # What the sibling takes of it, what it refuses, and what it leaves to others:
    assert (sibling["idle_stop_s"], sibling["boot_recovery_quarantine"]) == (0.0, True)
    assert sibling["oracle_isolation"] is False and sibling["oracle_lifecycle"] == "on_demand"
    assert "session_cost_cap_usd" not in sibling and "wall_clock_cap_s" not in sibling


@pytest.mark.parametrize("address, why", [("autonomy_presets.night_shift", "no posture is declared at"),
                                          ("autonomy_presets", "no posture is declared at"),
                                          ("nowhere.at_all", "no posture is declared at")])
def test_a_posture_that_is_not_declared_is_an_error_not_a_default(address, why):
    with pytest.raises(ValueError, match=why):
        ap.named(address)


def test_a_declared_posture_that_does_not_hold_is_an_error(monkeypatch):
    monkeypatch.setattr(policy_file, "section", lambda name: {"p": {"idle_stop_s": "soon"}})
    with pytest.raises(ValueError, match="idle_stop_s is a number"):
        ap.named("autonomy_presets.p")


def test_no_number_of_the_soak_is_typed_into_the_daemons_script():
    script = (Path(__file__).resolve().parents[2] / "scripts" / "ouroboros_battle_test.py").read_text()
    body = script[script.index("def apply_production_soak_limits"):script.index("def main(")]
    assert "args.cost_cap" not in body and "args.idle_timeout" not in body and "args.max_wall_seconds" not in body
    assert "autonomy_posture.offer(" in body and "autonomy_posture.named(PRODUCTION_SOAK)" in body
    assert 'setdefault("JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED"' not in script
    assert 'setdefault("JARVIS_BOOT_RECOVERY_QUARANTINE_ENABLED"' not in script


# -- one table: what the daemon reads ---------------------------------------------------------------------------

def test_the_table_says_each_declared_key_the_way_its_switch_is_read():
    said = ap.environment({"sentinel": True, "idle_stop_s": 0.0, "wall_clock_cap_s": 3600.0,
                           "session_cost_cap_usd": 25.0, "oracle_isolation": False,
                           "boot_recovery_quarantine": True, "oracle_lifecycle": "on_demand",
                           "oracle_idle_evict_s": 900.0, "quarantine_max_per_window": 10,
                           "quarantine_window_s": 86400.0, "oracle_evict_at_pressure": "warn",
                           "oracle_refuse_at_pressure": "critical"})
    assert said == {"JARVIS_ORACLE_EVICT_AT_PRESSURE": "warn", "JARVIS_ORACLE_REFUSE_AT_PRESSURE": "critical", **{"OUROBOROS_BATTLE_IDLE_TIMEOUT": "0", "OUROBOROS_BATTLE_MAX_WALL_SECONDS": "3600",
                    "OUROBOROS_BATTLE_COST_CAP": "25", "JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED": "false",
                    "JARVIS_BOOT_RECOVERY_QUARANTINE_ENABLED": "true", "JARVIS_ORACLE_LIFECYCLE": "on_demand",
                    "JARVIS_ORACLE_IDLE_EVICT_S": "900", "JARVIS_QUARANTINE_MAX_PER_WINDOW": "10",
                    "JARVIS_QUARANTINE_WINDOW_S": "86400"}}
    assert ap.environment({}) == {} and ap.environment({"sentinel": True}) == {}


def test_what_was_said_is_read_back_the_same_and_the_daemons_own_readers_agree():
    posture = ap.resolve({"idle_stop_s": 0, "oracle_isolation": False, "boot_recovery_quarantine": True,
                          "oracle_lifecycle": "on_demand", "oracle_idle_evict_s": 900.5,
                          "quarantine_max_per_window": 10, "quarantine_window_s": 86400,
                          "session_cost_cap_usd": 25, "wall_clock_cap_s": 0})
    env = ap.environment(posture)
    assert ap.current(env) == posture
    from backend.core.ouroboros.governance import boot_recovery_quarantine
    from backend.core.ouroboros import oracle_ipc
    import os
    before = dict(os.environ)
    try:
        os.environ.update(env)
        assert boot_recovery_quarantine.quarantine_enabled() is True and oracle_ipc.process_isolation_enabled() is False
        os.environ.update(ap.environment({"oracle_isolation": True, "boot_recovery_quarantine": False}))
        assert boot_recovery_quarantine.quarantine_enabled() is False and oracle_ipc.process_isolation_enabled() is True
    finally:
        os.environ.clear()
        os.environ.update(before)


@pytest.mark.parametrize("env, read", [
    ({}, {}),
    ({"JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED": "1"}, {"oracle_isolation": True}),
    ({"JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED": "OFF"}, {"oracle_isolation": False}),
    ({"JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED": "maybe"}, {}),
    ({"JARVIS_ORACLE_LIFECYCLE": "lazy"}, {}),
    ({"OUROBOROS_BATTLE_IDLE_TIMEOUT": "soon"}, {}),
    ({"OUROBOROS_BATTLE_IDLE_TIMEOUT": "-1"}, {}),
    ({"OUROBOROS_BATTLE_IDLE_TIMEOUT": " 600 "}, {"idle_stop_s": 600.0}),
    ({"JARVIS_QUARANTINE_MAX_PER_WINDOW": "2.5"}, {}),
    ({"JARVIS_QUARANTINE_MAX_PER_WINDOW": "4"}, {"quarantine_max_per_window": 4}),
    ({"OUROBOROS_BATTLE_COST_CAP": "0"}, {}),
])
def test_a_switch_that_is_unset_or_holds_nonsense_is_absent_never_assumed(env, read):
    assert ap.current(env) == read


# -- imposed: the kernel's own O+V ---------------------------------------------------------------------------------

def test_imposing_sets_every_declared_key_over_whatever_was_there_and_leaves_the_rest():
    env = {"OUROBOROS_BATTLE_IDLE_TIMEOUT": "86400", "JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED": "1",
           "OUROBOROS_BATTLE_COST_CAP": "0.71", "PATH": "/bin"}
    stands = ap.impose({"sentinel": True, "idle_stop_s": 0.0, "oracle_isolation": False}, env)
    assert env["OUROBOROS_BATTLE_IDLE_TIMEOUT"] == "0" and env["JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED"] == "false"
    assert env["OUROBOROS_BATTLE_COST_CAP"] == "0.71" and env["PATH"] == "/bin"
    assert [env[n] for n in SENTINEL_FLAGS] == ["true", "true"]
    assert stands == {"sentinel": True, "idle_stop_s": 0.0, "oracle_isolation": False}


def test_the_sentinel_is_armed_or_refused_outright_and_an_exported_refusal_wins():
    env: Dict[str, str] = {SENTINEL_FLAGS[0]: "true", SENTINEL_FLAGS[1]: "true"}
    assert ap.impose({"sentinel": False}, env) == {"sentinel": False}
    assert [env[n] for n in SENTINEL_FLAGS] == ["false", "false"]
    refused = {SENTINEL_FLAGS[1]: "off"}
    assert ap.impose({"sentinel": True}, refused) == {"sentinel": False}       # said as it stands, not as asked
    untouched: Dict[str, str] = {}
    assert ap.impose({"idle_stop_s": 5.0}, untouched) == {"idle_stop_s": 5.0}
    assert not any(n in untouched for n in SENTINEL_FLAGS)                      # not declared: not touched


# -- offered: a preset on the daemon's command line ----------------------------------------------------------------

def test_silence_takes_the_whole_preset():
    a, env = args(), {}
    taken = ap.offer(ap.named(SOAK), a, [], env)
    assert (a.cost_cap, a.idle_timeout, a.max_wall_seconds) == (25.0, 0.0, 0.0)
    assert env == {"JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED": "true", "JARVIS_BOOT_RECOVERY_QUARANTINE_ENABLED": "true",
                   **STAGE_1_ENV}
    assert taken == [*STAGE_1, "idle_stop_s", "wall_clock_cap_s", "session_cost_cap_usd", "oracle_isolation",
                     "boot_recovery_quarantine"]


@pytest.mark.parametrize("argv, env, kept", [
    (["--cost-cap", "3"], {}, {"cost_cap": 0.71}),
    ([], {"OUROBOROS_BATTLE_COST_CAP": "0.71"}, {"cost_cap": 0.71}),
    (["--idle-timeout", "60"], {}, {"idle_timeout": 600.0}),
    ([], {"OUROBOROS_BATTLE_IDLE_TIMEOUT": "86400"}, {"idle_timeout": 600.0}),
    (["--max-wall-seconds", "9"], {}, {"max_wall_seconds": 7.0}),
    ([], {"OUROBOROS_BATTLE_MAX_WALL_SECONDS": "9"}, {"max_wall_seconds": 7.0}),
])
def test_a_limit_the_operator_set_by_flag_or_environment_is_kept(argv, env, kept):
    a = args()
    ap.offer(ap.named(SOAK), a, argv, dict(env))
    for name, value in kept.items():
        assert getattr(a, name) == value
    untouched = {"cost_cap": 25.0, "idle_timeout": 0.0, "max_wall_seconds": 0.0}
    assert all(getattr(a, name) == value for name, value in untouched.items() if name not in kept)


def test_a_topology_the_operator_set_is_kept_and_the_cockpits_cap_counts_only_for_a_cockpit_boot():
    env = {"JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED": "0"}
    taken = ap.offer(ap.named(SOAK), args(), [], env)
    assert env["JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED"] == "0" and "oracle_isolation" not in taken
    assert env["JARVIS_BOOT_RECOVERY_QUARANTINE_ENABLED"] == "true"
    plain, cockpit = args(), args()
    ap.offer(ap.named(SOAK), plain, [], {"JARVIS_COCKPIT_COST_CAP": "2.5"})
    ap.offer(ap.named(SOAK), cockpit, [], {"JARVIS_COCKPIT_COST_CAP": "2.5"}, cockpit_boot=True)
    assert (plain.cost_cap, cockpit.cost_cap) == (25.0, 0.71)


def test_the_scripts_entry_is_the_same_offer_of_the_policys_preset():
    from scripts.ouroboros_battle_test import PRODUCTION_SOAK, apply_production_soak_limits
    assert PRODUCTION_SOAK == SOAK
    a, env = args(), {"OUROBOROS_BATTLE_COST_CAP": "0.71"}
    taken = apply_production_soak_limits(a, [], env)
    assert (a.cost_cap, a.idle_timeout, a.max_wall_seconds) == (0.71, 0.0, 0.0)
    assert env["JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED"] == "true" and "session_cost_cap_usd" not in taken


# -- what mutation testing showed was unpinned -----------------------------------------------------------------

def test_a_count_of_exactly_one_holds_and_is_read_back_as_a_whole_number():
    assert ap.resolve({"quarantine_max_per_window": 1}) == {"quarantine_max_per_window": 1}
    read = ap.current({"JARVIS_QUARANTINE_MAX_PER_WINDOW": "1"})
    assert read == {"quarantine_max_per_window": 1} and isinstance(read["quarantine_max_per_window"], int)
    assert ap.current({"JARVIS_QUARANTINE_MAX_PER_WINDOW": "3.0"}) == {"quarantine_max_per_window": 3}
    assert ap.current({"JARVIS_QUARANTINE_MAX_PER_WINDOW": "0"}) == {}


def test_an_offered_sentinel_is_named_among_what_was_taken_only_when_it_was_declared():
    env: Dict[str, str] = {}
    assert ap.offer({"sentinel": True, "idle_stop_s": 0.0}, args(), [], env) == ["sentinel", "idle_stop_s"]
    assert [env[n] for n in SENTINEL_FLAGS] == ["true", "true"]
    quiet: Dict[str, str] = {}
    assert ap.offer({"idle_stop_s": 0.0}, args(), [], quiet) == ["idle_stop_s"]
    assert not any(n in quiet for n in SENTINEL_FLAGS)


def test_a_field_is_not_edited_after_it_is_declared():
    with pytest.raises(Exception):
        ap.FIELDS[0].key = "other"


# -- autonomy stage 1: the ladder, the floor and the two sensors, declared ----------------------------------

def test_the_words_a_posture_may_use_are_the_ladders_and_the_floors_own():
    from backend.core.ouroboros.governance import proactive_mode
    assert set(ap.RUNGS) == {p.name for p in proactive_mode.LADDER} - {"promote"}
    assert set(ap.FLOORS) <= set(ap.RUNGS)


def test_stage_1_is_declared_in_both_postures():
    assert {k: ap.named(SOAK)[k] for k in STAGE_1} == STAGE_1
    assert {k: ap.named("ov_sibling.autonomy")[k] for k in STAGE_1} == STAGE_1
    assert ap.environment(STAGE_1) == STAGE_1_ENV


def test_the_daemons_own_readers_take_stage_1_as_declared(monkeypatch):
    from backend.core.ouroboros.governance import proactive_mode, proactive_mode_store, risk_tier_floor
    from backend.core.ouroboros.governance.intake import intake_layer_service as intake
    for name, value in STAGE_1_ENV.items():
        monkeypatch.setenv(name, value)
    assert proactive_mode.is_enabled() is True
    assert proactive_mode._env_position() == "approval_required"
    assert risk_tier_floor._env_floor() == "approval_required"
    assert proactive_mode_store.first_contact_default() == "approval_required"
    assert not intake._sensor_disabled("OPPORTUNITY_MINER_SENSOR") and not intake._sensor_disabled("RUNTIME_HEALTH_SENSOR")


def test_a_default_the_envelope_filled_yields_to_the_posture_and_an_operators_value_does_not():
    env = {"JARVIS_OPPORTUNITY_MINER_SENSOR_ENABLED": "False", "JARVIS_RUNTIME_HEALTH_SENSOR_ENABLED": "0"}
    filled = {"JARVIS_OPPORTUNITY_MINER_SENSOR_ENABLED": "False", "JARVIS_RUNTIME_HEALTH_SENSOR_ENABLED": "False"}
    taken = ap.offer(ap.named(SOAK), args(), [], env, filled=filled)
    assert env["JARVIS_OPPORTUNITY_MINER_SENSOR_ENABLED"] == "true" and "opportunity_miner" in taken
    assert env["JARVIS_RUNTIME_HEALTH_SENSOR_ENABLED"] == "0" and "runtime_health" not in taken


def test_without_what_was_filled_every_set_switch_is_the_operators():
    env = {"JARVIS_OPPORTUNITY_MINER_SENSOR_ENABLED": "False"}
    assert "opportunity_miner" not in ap.offer(ap.named(SOAK), args(), [], env)
    assert env["JARVIS_OPPORTUNITY_MINER_SENSOR_ENABLED"] == "False"


def test_the_envelope_records_only_what_it_filled_in_this_process(monkeypatch):
    from backend.core.ouroboros.governance import production_envelope as pe
    monkeypatch.setattr(pe, "_FILLED", {})
    pe.hydrate("soak", environ={})
    assert pe.filled() == {}
    monkeypatch.setenv("JARVIS_OPPORTUNITY_MINER_SENSOR_ENABLED", "true")
    for name in list(pe.build("soak").as_env()):
        if name != "JARVIS_OPPORTUNITY_MINER_SENSOR_ENABLED":
            monkeypatch.delenv(name, raising=False)
    applied, overridden = pe.hydrate("soak")
    assert pe.filled() == applied and "JARVIS_OPPORTUNITY_MINER_SENSOR_ENABLED" in overridden
    assert pe.filled()["JARVIS_RUNTIME_HEALTH_SENSOR_ENABLED"].lower() == "false"


def test_the_scripts_offer_passes_what_the_envelope_filled(monkeypatch):
    from backend.core.ouroboros.governance import production_envelope as pe
    from scripts.ouroboros_battle_test import apply_production_soak_limits
    monkeypatch.setattr(pe, "_FILLED", {"JARVIS_RUNTIME_HEALTH_SENSOR_ENABLED": "False"})
    env = {"JARVIS_RUNTIME_HEALTH_SENSOR_ENABLED": "False"}
    assert "runtime_health" in apply_production_soak_limits(args(), [], env)
    assert env["JARVIS_RUNTIME_HEALTH_SENSOR_ENABLED"] == "true"


def test_both_postures_inherit_the_one_shared_base():
    base = policy_file.section(ap.DEFAULTS)
    assert ap.resolve(base) == STAGE_1
    for address in (SOAK, "ov_sibling.autonomy"):
        assert {k: ap.named(address)[k] for k in base} == STAGE_1
    text = (Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/brain_selection_policy.yaml").read_text()
    lines = [line.strip() for line in text.splitlines()]
    assert lines.count("<<: *autonomy_defaults") == 2 and lines.count("proactive_mode: true") == 1


def test_a_switch_set_outside_the_policy_is_said_once_as_deprecated(monkeypatch, caplog):
    monkeypatch.setattr(ap, "_warned", set())
    env = {"JARVIS_MIN_RISK_TIER": "notify_apply"}
    ap.offer(ap.named(SOAK), args(), [], env)
    ap.offer(ap.named(SOAK), args(), [], env)
    lines = [r.getMessage() for r in caplog.records if "JARVIS_MIN_RISK_TIER" in r.getMessage()]
    assert len(lines) == 1 and "deprecated" in lines[0] and "autonomy_defaults.resting_floor" in lines[0]
    assert env["JARVIS_MIN_RISK_TIER"] == "notify_apply"


def test_imposing_over_a_stray_switch_says_so_and_the_policy_wins(monkeypatch, caplog):
    monkeypatch.setattr(ap, "_warned", set())
    env = {"JARVIS_PROACTIVE_MODE_ENABLED": "false", "JARVIS_MIN_RISK_TIER": "APPROVAL_REQUIRED"}
    ap.impose({k: STAGE_1[k] for k in ("proactive_mode", "resting_floor")}, env)
    said = [r.getMessage() for r in caplog.records if "deprecated" in r.getMessage()]
    assert len(said) == 1 and "JARVIS_PROACTIVE_MODE_ENABLED=false" in said[0]
    assert env["JARVIS_PROACTIVE_MODE_ENABLED"] == "true"


def test_a_switch_that_is_not_the_policys_alone_is_never_called_deprecated(monkeypatch, caplog):
    monkeypatch.setattr(ap, "_warned", set())
    ap.offer(ap.named(SOAK), args(), [], {"OUROBOROS_BATTLE_COST_CAP": "3"})
    assert "deprecated" not in caplog.text
    assert {f.key for f in ap.FIELDS if f.policy_only} == set(STAGE_1)


def test_a_resting_floor_is_a_risk_floor_never_a_ladder_rung():
    """``explore`` in JARVIS_MIN_RISK_TIER would parse as no floor at all."""
    assert ap.resolve({"resting_floor": "approval_required"}) == {"resting_floor": "approval_required"}
    for rung in ("explore", "watch", "blocked"):
        with pytest.raises(ValueError):
            ap.resolve({"resting_floor": rung})


def test_imposing_over_a_switch_that_is_not_the_policys_alone_is_not_called_deprecated(monkeypatch, caplog):
    monkeypatch.setattr(ap, "_warned", set())
    env = {"JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED": "false"}
    ap.impose({"oracle_isolation": True}, env)
    assert "deprecated" not in caplog.text
    assert env["JARVIS_ORACLE_PROCESS_ISOLATION_ENABLED"] == "true"
