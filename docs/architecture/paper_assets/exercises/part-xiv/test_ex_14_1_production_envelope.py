"""Tests for Exercise 14.1. Run: pytest docs/architecture/paper_assets/exercises/part-xiv -k ex_14_1"""
from __future__ import annotations

import random

import pytest

from _exlib import load

m = load("ex_14_1_production_envelope")

PE_MOD = "backend.core.ouroboros.governance.production_envelope"


def test_soak26_figures_are_one_number_and_two_ratios():
    # The module docstring's worked example: --max-wall-seconds 9000 gave 4968 / 3726 / 4968.
    b = m.derive_budgets(9000)
    assert b == {"pipeline": 4968, "generation": 3726, "bg_worker": 4968, "approval": 2484,
                 "stale_threshold": 5589, "force_cancel": 6986}


def test_cockpit_truncates_rather_than_rounds():
    # 3600 * 0.552 = 1987.2...; int() truncates. 1987 * 0.75 = 1490.25 -> 1490.
    b = m.derive_budgets(3600)
    assert (b["pipeline"], b["generation"], b["approval"]) == (1987, 1490, 993)
    assert (b["stale_threshold"], b["force_cancel"]) == (2235, 2793)


@pytest.mark.parametrize("wall, pipeline, stale", [
    (0, 60, 1200), (108, 60, 1200), (109, 60, 1200), (1000, 552, 1200),
    (1932, 1066, 1200), (1933, 1067, 1200), (1935, 1068, 1201),
])
def test_floors_bind_for_small_walls(wall, pipeline, stale):
    b = m.derive_budgets(wall)
    assert b["pipeline"] == pipeline and b["stale_threshold"] == stale
    assert b["force_cancel"] == int(stale * 1.25)


def test_budget_env_profiles_and_fallback():
    soak = m.budget_env("soak")
    assert soak["JARVIS_PIPELINE_TIMEOUT_S"] == "4968"
    assert soak["JARVIS_GEN_TIMEOUT_STANDARD_S"] == soak["JARVIS_GENERATION_TIMEOUT_S"] == "3726"
    assert soak["JARVIS_APPROVAL_DEADLINE_S"] == "2484"
    assert set(soak) == set(m.BUDGET_KEYS)
    assert m.budget_env(" Cockpit ")["JARVIS_PIPELINE_TIMEOUT_S"] == "1987"
    assert m.budget_env("sock") == soak and m.budget_env("") == soak       # typo -> soak
    assert m.budget_env("cockpit", wall_s=9000) == soak                    # wall overrides profile


def test_hydrate_operator_wins_and_blank_does_not_count():
    env = {"JARVIS_PIPELINE_TIMEOUT_S": "1800", "JARVIS_GENERATION_TIMEOUT_S": "   ",
           "UNRELATED": "x"}
    values = m.budget_env("soak")
    applied, overridden = m.hydrate(env, values)
    assert overridden == ("JARVIS_PIPELINE_TIMEOUT_S",)
    assert env["JARVIS_PIPELINE_TIMEOUT_S"] == "1800"                      # left exactly as it was
    assert env["JARVIS_GENERATION_TIMEOUT_S"] == "3726"                    # blank was filled
    assert "JARVIS_GENERATION_TIMEOUT_S" in applied and "JARVIS_PIPELINE_TIMEOUT_S" not in applied
    assert env["UNRELATED"] == "x"
    assert m.hydrate(env, values) == ({}, tuple(sorted(values)))           # second call: all spoken for


def test_environ_for_tests_strips_by_name_and_repins():
    environ = {"JARVIS_PIPELINE_TIMEOUT_S": "999", "JARVIS_REMOTE_PUSH_AIRGAP": "false",
               "PATH": "/bin", "JARVIS_ORANGE_PR_ENABLED": "true"}
    declared = {"JARVIS_PIPELINE_TIMEOUT_S", "JARVIS_REMOTE_PUSH_AIRGAP", "JARVIS_ORANGE_PR_ENABLED"}
    pins = {"JARVIS_REMOTE_PUSH_AIRGAP": "true", "JARVIS_ORANGE_PR_ENABLED": "false"}
    out = m.environ_for_tests(environ, declared, pins)
    assert out == {"PATH": "/bin", "JARVIS_REMOTE_PUSH_AIRGAP": "true", "JARVIS_ORANGE_PR_ENABLED": "false"}
    assert environ["JARVIS_PIPELINE_TIMEOUT_S"] == "999"                    # input untouched
    # A pin is written even when the parent never set it: unset ORANGE_PR self-arms the push lane.
    assert m.environ_for_tests({}, declared, pins) == pins


def test_relations_hold_for_every_derived_envelope():
    rng = random.Random(1414)
    for wall in [0, 1, 59, 108, 109, 1932, 1933, 3600, 9000, 86400] + [rng.randint(0, 200000) for _ in range(400)]:
        assert m.relation_violations(m.budget_env("soak", wall_s=wall)) == [], wall


def test_partial_override_breaks_relations():
    env = {"JARVIS_PIPELINE_TIMEOUT_S": "1800"}
    m.hydrate(env, m.budget_env("soak"))
    # 3726 s of generation inside an 1800 s pipeline, and a 2484 s approval wait: two deadlines
    # the op can never meet. The worker budget (4968) still covers the pipeline.
    assert m.relation_violations(env) == ["generation_within_pipeline", "approval_below_pipeline"]
    env2 = dict(m.budget_env("soak"), OUROBOROS_OP_STALE_THRESHOLD_S="1200")   # the harness default
    assert m.relation_violations(env2) == ["stale_above_generation"]
    env5 = dict(m.budget_env("soak"), JARVIS_GEN_TIMEOUT_STANDARD_S="6000")      # only ONE generation key
    assert m.relation_violations(env5) == ["generation_within_pipeline", "stale_above_generation"]
    env4 = dict(m.budget_env("soak"), OUROBOROS_OP_FORCE_CANCEL_S="900", JARVIS_BG_WORKER_OP_TIMEOUT_S="600")
    assert m.relation_violations(env4) == ["worker_covers_pipeline", "force_cancel_above_stale"]
    env3 = dict(m.budget_env("soak"), OUROBOROS_OP_FORCE_CANCEL_S="0", JARVIS_APPROVAL_DEADLINE_S="0")
    assert m.relation_violations(env3) == ["approval_below_pipeline"]      # force 0 = never cancel


def test_unreadable_values_are_reported_not_guessed():
    env = dict(m.budget_env("soak"))
    del env["JARVIS_APPROVAL_DEADLINE_S"]
    env["OUROBOROS_OP_FORCE_CANCEL_S"] = "soon"
    assert m.relation_violations(env) == ["approval_below_pipeline:unreadable",
                                          "force_cancel_above_stale:unreadable"]


@pytest.mark.oracle
def test_budgets_agree_with_the_real_build():
    pe = pytest.importorskip(PE_MOD)
    assert (m.PIPELINE_WALL_FRACTION, m.GEN_PIPELINE_FRACTION) == (pe._PIPELINE_WALL_FRACTION, pe._GEN_PIPELINE_FRACTION)
    assert m.PROFILES == pe.PROFILES and m.SAFETY_PINS == pe.SAFETY_PINS
    rng = random.Random(77)
    for profile in ("soak", "cockpit", "bogus"):
        for wall in [None, 0, 108, 109, 1932, 1933, 3600, 9000] + [rng.randint(0, 100000) for _ in range(60)]:
            env = pe.build(profile, wall_s=wall)
            b = m.derive_budgets(env.wall_s)
            assert (b["pipeline"], b["generation"], b["bg_worker"], b["approval"]) == (
                env.pipeline_timeout_s, env.generation_timeout_s, env.bg_worker_op_timeout_s,
                env.approval_deadline_s)
            assert m.budget_env(profile, wall_s=wall) == {k: env.values[k] for k in m.BUDGET_KEYS}
            assert m.relation_violations(env.as_env()) == []


@pytest.mark.oracle
def test_hydrate_and_test_environment_agree_with_the_real_ones():
    pe = pytest.importorskip(PE_MOD)
    rng = random.Random(5)
    values = pe.build("cockpit").as_env()
    names = sorted(values)
    for _ in range(50):
        start = {}
        for n in rng.sample(names, rng.randint(0, 12)):
            start[n] = rng.choice(["", "  ", "1", "0", "operator"])
        mine, real = dict(start), dict(start)
        assert m.hydrate(mine, values) == pe.hydrate("cockpit", environ=real)
        assert mine == real
    declared = set()
    for p in pe.PROFILES:
        declared |= set(pe.build(p).values)
    pins = {k: pe.build("soak").values[k] for k in pe.SAFETY_PINS}
    environ = {"PATH": "/usr/bin", "JARVIS_SWARM_ROUTING_ENABLED": "false",
               "JARVIS_REMOTE_PUSH_AIRGAP": "false", "JARVIS_OV_PRESENTATION": "cockpit"}
    assert m.environ_for_tests(environ, declared, pins) == pe.environ_for_tests(environ)
