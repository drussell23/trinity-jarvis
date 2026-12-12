"""What the fast brain may do itself is declared on the action, nowhere else.

2026-11-13: "open Safari and search for dogs" cost ~7 planner calls of
~16k tokens. An action declared ``reflex`` -- one step that does a request
whole, safely -- may be run by the fast brain in its one small call; every
other action is planned.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from backend.core import agent_bindings as ab
from backend.core.action_contract import ActionContract, agent_action, declared_actions


def test_reflex_is_part_of_the_declaration_and_survives_the_other_import_root():
    class Agent:
        @agent_action("look_it_up", summary="look it up", reflex=True)
        async def a(self, payload):
            return {}

        @agent_action("change_it", summary="change it")
        async def b(self, payload):
            return {}

    declared = declared_actions(Agent)
    assert declared["look_it_up"].reflex is True and declared["change_it"].reflex is False
    assert ActionContract("x").reflex is False


def test_the_declared_reflexes_are_one_step_actions_that_answer_or_open():
    reflexes = ab.reflex_actions(ab.plannable_actions())
    assert set(reflexes) == {"look_at_screen", "open_for_user", "run_command", "web_research",
                             "remember_fact", "recall_memory", "forget_fact", "switch_to_app"}
    for contract in reflexes.values():
        assert contract.reflex is True and not contract.entry


def test_bringing_an_app_to_the_front_is_a_reflex_that_can_never_need_an_approval():
    """Measured 2026-11-23 (core.brain_benchmark, the recorded turn "bring
    text edit to the front"): offered only ``delegate`` for it, two models
    delegated it four times in four; offered the action itself, both called
    it four times in four. The most it can do never asks, its app's name is
    checked against the user's words, and its result confirms the app."""
    from backend.core.intent_audit import confirm_effects

    contract = ab.reflex_actions(ab.plannable_actions())["switch_to_app"]
    assert ab.ceiling_of("switch_to_app") and ab.ceiling_of("switch_to_app") not in confirm_effects()
    assert contract.names == {"app_name": "app"} and contract.confirms == {"app_name": "app_name"}
    assert "app_name" in contract.requires


def test_a_switch_that_worked_says_so_in_its_own_words_and_one_that_did_not_claims_nothing():
    import asyncio
    import types

    from backend.core import step_speech
    from backend.neural_mesh.agents.spatial_awareness_agent import SpatialAwarenessAgent

    def switched(result):
        async def switch(app_name, narrate=False):
            return dict(result)
        agent = types.SimpleNamespace(_switch_to_app=switch, config=types.SimpleNamespace(narrate_switches=False))
        return asyncio.run(SpatialAwarenessAgent._action_switch_to_app(agent, {"app_name": "text edit"}))
    done = switched({"success": True, "app_name": "TextEdit", "from_space": 1, "to_space": 2})
    assert step_speech.line(done) == "TextEdit is in front." and done["to_space"] == 2
    assert step_speech.of_result(switched({"success": False, "error": "no such app", "app_name": "TextEdit"})) is None
    assert step_speech.of_result(switched({"success": True, "app_name": ""})) is None


def test_the_operator_can_narrow_them_and_never_add_one(monkeypatch):
    monkeypatch.setenv(ab.REFLEX_ENV, "web_research, send_email, interact_with_app")
    assert set(ab.reflex_actions(ab.plannable_actions())) == {"web_research"}
    monkeypatch.setenv(ab.REFLEX_ENV, "none")
    assert ab.reflex_actions(ab.plannable_actions()) == {}


# -- one answer to "is this a credential?" ------------------------------------------------------

@pytest.fixture
def home(monkeypatch, tmp_path):
    root = tmp_path / "home"
    for rel in (".ssh", ".aws", "Library/Keychains", "projects"):
        (root / rel).mkdir(parents=True)
    (root / ".ssh" / "id_ed25519").write_text("key")
    (root / "projects" / ".env.local").write_text("X=1")
    monkeypatch.setenv("HOME", str(root))
    return root


@pytest.mark.parametrize("path, says", [
    ("~/.ssh/id_ed25519", "credential store"), ("~/.ssh", "credential store"),
    ("~/.aws/credentials", "credential store"), ("~/Library/Keychains/login.keychain-db", "credential store"),
    ("projects/.env.local", "dotenv"), ("/anywhere/.env", "dotenv"),
])
def test_credentials_are_recognised_wherever_they_are_named_from(home, path, says):
    from backend.core.ouroboros.governance.process_session import credential_reason
    assert says in credential_reason(path, cwd=home)


@pytest.mark.parametrize("path", ["~/projects", "notes.txt", "~/.sshrc", "/tmp/env.txt", ""])
def test_an_ordinary_path_is_not_a_credential(home, path):
    from backend.core.ouroboros.governance.process_session import credential_reason
    assert credential_reason(path, cwd=home) == ""


def test_the_sealing_code_and_the_command_gate_read_the_same_stores(home):
    from backend.core.ouroboros.governance import process_session as ps
    assert Path(home / "Library" / "Keychains").resolve() in ps.credential_paths()
