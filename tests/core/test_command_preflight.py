"""A command the shell would refuse is refused when it is PLANNED, not one
round later when it runs (live 2026-11-27: osascript was planned six times
and refused six times by input_takeover, each refusal a planning round).

* ``headless_command.preflight`` is the run's own refusal before the gate --
  its structure, the user's input taken over, a credential read, the window
  manager -- read ahead: pure (nothing on disk matched, nothing started).
* ``ActionContract.preflight``: a contract may carry its action's own
  refusal; ``problems()`` reports it, so every reader of a contract (the
  deep brain's plan check) learns it without naming a capability.
* ``run_command`` still refuses by the same rule, in the same words.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from backend.core import action_contract as ac
from backend.core import headless_command as hc
from backend.core.voice_deep_brain import DeepTask

OSASCRIPT = "osascript -e 'tell application \"System Events\" to keystroke \"a\" using command down'"


# -- the preflight is the run's own refusal ------------------------------------------------------------

@pytest.mark.parametrize("command", [OSASCRIPT, "/usr/bin/osascript -e 'beep'", "sudo osascript -e 'beep'"])
def test_a_command_that_takes_the_users_input_is_refused_ahead(command):
    why = hc.preflight(command)
    assert why.startswith("I didn't run that command: it runs osascript, which drives apps or input")


def test_a_command_that_reads_a_credential_or_moves_windows_is_refused_ahead():
    assert "I never read credentials" in hc.preflight("cat ~/.ssh/id_rsa")
    assert "Ghost Workspace" in hc.preflight("yabai -m window --display 2")


def test_a_command_of_unsupported_structure_is_refused_ahead():
    assert hc.preflight("echo $HOME").startswith("I didn't run that command:")
    assert hc.preflight("").startswith("I didn't run that command:")
    assert hc.preflight(None).startswith("I didn't run that command:")


@pytest.mark.parametrize("command", ["system_profiler SPAudioDataType", "ls ~/Documents | head -3", "sw_vers"])
def test_a_command_the_gate_should_judge_is_not_refused_ahead(command):
    assert hc.preflight(command) == ""


def test_the_preflight_reads_nothing_on_disk_and_starts_nothing(monkeypatch):
    import glob
    import subprocess

    def touched(*a, **k):
        raise AssertionError("the preflight touched the disk or started a process")
    monkeypatch.setattr(glob, "glob", touched)
    monkeypatch.setattr(subprocess, "Popen", touched)
    assert hc.preflight("ls *.txt") == ""
    assert hc.preflight(OSASCRIPT).startswith("I didn't run that command")


def test_the_preflight_never_raises(monkeypatch):
    monkeypatch.setattr(hc, "_refused_before_gate", lambda *a: 1 / 0)
    assert "could not be checked (ZeroDivisionError)" in hc.preflight("ls")
    from system_control import shell_structure
    monkeypatch.setattr(shell_structure, "parse", lambda *a, **k: (_ for _ in ()).throw(KeyError("x")))
    assert "could not be read (KeyError)" in hc.preflight("ls")


def test_an_unreadable_policy_refuses_ahead_as_the_run_does(monkeypatch):
    from backend.core import input_takeover

    def unreadable():
        raise input_takeover.PolicyUnreadable("gone")
    monkeypatch.setattr(input_takeover, "policy", unreadable)
    assert "the command policy could not be read" in hc.preflight("ls")


def test_the_run_refuses_by_the_same_rule_in_the_same_words():
    class Gate:
        async def audit_plan(self, *a, **k):
            raise AssertionError("a refused command reached the gate")
    for command in (OSASCRIPT, "cat ~/.ssh/id_rsa", "yabai -m window --display 2"):
        outcome = asyncio.run(hc.run_command(command, gate=Gate()))
        assert outcome.ended == hc.REFUSED and outcome.reason == hc.preflight(command), command


# -- the contract carries it; problems() reports it -----------------------------------------------------

def contract(preflight):
    @ac.agent_action("probe", requires={"command": "a command"}, preflight=preflight)
    def handler():
        return None
    return ac.declared_actions(type("Holder", (), {"handler": staticmethod(handler)}))["probe"]


def test_a_contract_reports_its_actions_own_refusal():
    c = contract(lambda values: "refused: " + values["command"])
    assert c.problems({"command": "x"}) == ["refused: x"]
    assert contract(lambda values: "").problems({"command": "x"}) == []
    assert contract(None).problems({"command": "x"}) == []


def test_the_preflight_is_asked_only_of_a_payload_that_fits():
    asked = []
    c = contract(lambda values: asked.append(values) or "refused")
    assert c.problems({}) == ["'command' is required and was not given"] and asked == []


def test_a_preflight_that_faults_is_a_problem_never_a_pass():
    c = contract(lambda values: 1 / 0)
    assert c.problems({"command": "x"}) == ["probe could not be checked (ZeroDivisionError)"]


def test_the_preflight_is_not_part_of_the_planners_schema_or_equality():
    c = contract(lambda values: "")
    assert "preflight" not in json.dumps(c.schema()) and "preflight" not in json.dumps(c.describe())
    assert c == contract(lambda values: "refused")


def test_run_command_declares_its_preflight():
    from backend.core import agent_bindings as ab
    c = ab.resolve_action("run_command").contract
    assert c.preflight is not None
    assert c.problems({"command": OSASCRIPT}) == [hc.preflight(OSASCRIPT)]
    assert c.problems({"command": "sw_vers"}) == []


# -- the plan check refuses it before any round is spent -------------------------------------------------

def plan(command):
    return [{"id": "s1", "capability": "run_command", "goal": "check the microphone", "args": {"command": command}}]


def test_the_planner_is_told_at_once_and_nothing_runs():
    ok, why = DeepTask("check my mic", decision=None)._fits_contracts(plan(OSASCRIPT))
    assert not ok
    told = json.loads(why)
    assert "no step ran" in told["not_run"]
    (step,) = told["steps"]
    assert step["capability"] == "run_command" and "drives apps or input" in step["problems"][0]
    assert "operate_app" in step["problems"][0]                     # the way it should be done instead


def test_a_command_the_gate_should_judge_is_planned_as_ever():
    assert DeepTask("check my mic", decision=None)._fits_contracts(plan("system_profiler SPAudioDataType")) == (
        True, "")


def test_the_same_refused_command_planned_again_is_named_as_already_tried():
    task = DeepTask("check my mic", decision=None)
    for _ in range(3):
        ok, why = task._fits_contracts(plan(OSASCRIPT))
    assert not ok and "already failed" in why
