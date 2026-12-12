"""The cockpit's answers and commands mean what they say (Item 2, audit 2026-12-01).

* YES MEANS YES. The cockpit read "go ahead", "ok", "/accept" as yes; the gate
  knew only y / yes / approve, read the rest as WAIT -- and rejected the
  change. One table now (``inline_approval._CHOICE_TOKENS``) answers both.
* AN UNCLEAR ANSWER ASKS AGAIN. At the terminal's [Y/n], anything that is
  neither a yes nor a no was taken as a rejection; the gate now stays open.
* A WORD IS NOT A COMMAND. ``stop`` shut O+V down for every cockpit, ``undo``
  reverted a commit, "remember to ..." stored a preference. A command starts
  with "/" (``command_line``), and those that cannot be taken back are typed
  twice (``cockpit_commands``).
"""
from __future__ import annotations

import asyncio
import inspect
import json
from typing import Any, Dict, List

import pytest

from backend.core import policy_file
from backend.core.ouroboros.battle_test import command_line as cl
from backend.core.ouroboros.battle_test import operator_prompt_bridge as opb
from backend.core.ouroboros.battle_test import serpent_flow as sf
from backend.core.ouroboros.governance import approval_narrator as an
from backend.core.ouroboros.governance import inline_approval as ia
from backend.core.ouroboros.governance.inline_approval import InlineApprovalChoice as C


# ------------------------------------------------------------------ yes means yes
@pytest.mark.parametrize("word,choice", sorted(ia._CHOICE_TOKENS.items()))
def test_the_cockpit_and_the_gate_read_every_word_alike(word, choice):
    cockpit = an.interpret_answer(word)
    gate = sf._gate_decision(word).choice
    assert gate is choice
    assert cockpit is {C.APPROVE: True, C.REJECT: False}.get(choice)


@pytest.mark.parametrize("line,choice", [
    ("go ahead", C.APPROVE), ("ok", C.APPROVE), ("ship it", C.APPROVE), ("accept", C.APPROVE),
    ("/accept", C.APPROVE), ("/approve", C.APPROVE), ("/accept 7759-86", C.APPROVE),
    ("/reject", C.REJECT), ("/deny", C.REJECT), ("deny", C.REJECT), ("abort", C.REJECT),
])
def test_what_the_audit_found_rejected_now_reaches_the_gate_as_said(line, choice):
    assert sf._gate_decision(line).choice is choice


def test_an_op_named_after_a_verdict_command_is_never_a_reason():
    decision = sf._gate_decision("/reject 7759-86")
    assert decision.choice is C.REJECT and decision.reason == "" and not decision.is_stated
    stated = sf._gate_decision("n it loosens the permission gate")
    assert stated.choice is C.REJECT and stated.reason == "it loosens the permission gate" and stated.is_stated


@pytest.mark.parametrize("word", ["/cancel", "/stop", "/goal", "/y", "/yes", "/", "/no"])
def test_a_slash_word_that_is_no_verdict_command_answers_nothing(word):
    assert ia._verb_of(word) is None and an.interpret_answer(word) is None


def test_a_verdict_command_answers_only_the_gate_it_names():
    assert an.interpret_answer("/accept 7759", subject="7759-86") is True       # a shown short id counts
    assert an.interpret_answer("/accept 7759-86", subject="7759-86") is True
    assert an.interpret_answer("/accept other-op", subject="7759-86") is None
    assert an.interpret_answer("/accept other-op") is None
    assert an.interpret_answer("/reject 7759", subject="7759-86") is False


def test_the_bridge_keeps_no_vocabulary_of_its_own(monkeypatch):
    source = inspect.getsource(opb.is_bare_verdict)
    assert '"ship"' not in source and '"abort"' not in source
    assert opb.is_bare_verdict("go") is True and opb.is_bare_verdict("go fix the flaky test") is None

    def broken(*a, **k):
        raise RuntimeError("no vocabulary")
    monkeypatch.setattr(an, "interpret_answer", broken)
    assert opb.is_bare_verdict("y") is None                                    # no table: nothing is an answer


# ------------------------------------------------------------------ an unclear answer asks again
class Prompts:
    """A terminal: each prompt asked, answered with the next line."""

    def __init__(self, answers: List[str]) -> None:
        self.answers, self.asked = list(answers), []

    def session(self) -> Any:
        outer = self

        class Session:
            async def prompt_async(self, message):
                outer.asked.append(str(getattr(message, "value", message)))
                await asyncio.sleep(0)
                return outer.answers.pop(0)
        return Session()


@pytest.fixture
def terminal(monkeypatch):
    import contextlib
    import prompt_toolkit
    import prompt_toolkit.patch_stdout as ps

    def install(answers: List[str]) -> Prompts:
        prompts = Prompts(answers)
        monkeypatch.setattr(prompt_toolkit, "PromptSession", prompts.session)
        monkeypatch.setattr(ps, "patch_stdout", lambda raw=True: contextlib.nullcontext())
        return prompts
    monkeypatch.setattr(sf, "_approval_deadline_s", lambda: 5.0)
    return install


def gate_flow() -> Any:
    return object.__new__(sf.SerpentFlow)


@pytest.mark.parametrize("answers,choice,asked", [
    (["go ahead"], C.APPROVE, 1),
    (["show", "n it breaks the gate"], C.REJECT, 2),
    (["w", "maybe", "y"], C.APPROVE, 3),
])
def test_an_unclear_answer_at_the_terminal_asks_again(terminal, answers, choice, asked):
    prompts = terminal(answers)
    decision = asyncio.run(gate_flow()._race_gate_answer(None))
    assert decision.choice is choice and len(prompts.asked) == asked
    if asked > 1:
        assert "is not a yes or a no" in prompts.asked[1] and "[Y/n]" in prompts.asked[1]


def test_what_was_typed_is_shown_back_escaped(terminal):
    prompts = terminal(["<b>bold</b>", "y"])
    asyncio.run(gate_flow()._race_gate_answer(None))
    assert "&lt;b&gt;bold&lt;/b&gt;" in prompts.asked[1]


@pytest.mark.parametrize("decision,decides", [
    (ia.OperatorDecision(choice=C.APPROVE), True), (ia.OperatorDecision(choice=C.REJECT), True),
    (ia.OperatorDecision(choice=C.WAIT), False), (ia.OperatorDecision(choice=C.SHOW_STACK), False),
    (None, False), ("y", False),
])
def test_only_a_yes_or_a_no_decides_a_gate(decision, decides):
    assert sf._decides(decision) is decides


# ------------------------------------------------------------------ a word is not a command
@pytest.mark.parametrize("line,command,verb", [
    ("/stop", True, "/stop"), ("  /undo 2", True, "/undo"), ("stop", False, "/stop"),
    ("remember to rerun the tests", False, "/remember"), ("", False, ""), (None, False, ""),
])
def test_a_command_starts_with_a_slash(line, command, verb):
    assert cl.is_command(line) is command and cl.verb_of(line) == verb


def test_a_plain_line_naming_a_verb_is_told_the_command_form():
    known = {"/stop", "/remember"}.__contains__
    assert cl.said_instead("stop", known) == "'stop' was not run: commands start with /. Type /stop to run it."
    assert cl.said_instead("remember to rerun the tests", known).endswith("Type /remember to run it.")
    assert cl.said_instead("the build is red", known) == ""                     # just text
    assert cl.said_instead("/stop", known) == ""                               # a command already
    assert cl.said_instead("stop", lambda v: (_ for _ in ()).throw(RuntimeError())) == ""


@pytest.fixture
def commands_policy(monkeypatch):
    held: Dict[str, Any] = {"cockpit_commands": {"confirm": ["/stop", "/shutdown", "/undo"], "confirm_within_s": 15}}
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda n, *a, **k: json.loads(json.dumps(held[n]))
                        if n in held else real(n, *a, **k))
    return held


@pytest.mark.parametrize("section", [None, {}, {"confirm": "/stop", "confirm_within_s": 15},
                                     {"confirm": ["stop"], "confirm_within_s": 15},
                                     {"confirm": ["/stop"], "confirm_within_s": 0},
                                     {"confirm": ["/stop"], "confirm_within_s": "soon"}])
def test_a_confirmation_policy_that_does_not_hold_is_none(commands_policy, section):
    commands_policy["cockpit_commands"] = section
    assert cl.policy() is None


def test_the_shipped_policy_asks_twice_for_what_cannot_be_taken_back():
    import yaml
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
    found = yaml.safe_load(path.read_text())["cockpit_commands"]
    assert {"/stop", "/shutdown", "/undo"} <= set(found["confirm"]) and found["confirm_within_s"] > 0


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def test_a_command_runs_on_the_same_line_typed_again_by_the_same_cockpit_in_time(commands_policy):
    found, clock = cl.policy(), Clock()
    asks = cl.Confirmations(clock=clock)
    assert asks.needs("/stop", found) and asks.needs("/undo 3", found) and not asks.needs("/status", found)
    assert asks.confirmed("/stop", "a", found) is False                         # asked
    assert asks.confirmed("/stop", "b", found) is False                         # another cockpit: its own ask
    clock.now += 5
    assert asks.confirmed("/STOP ", "a", found) is True                          # the same line, again: run
    assert asks.confirmed("/stop", "a", found) is False                         # spent: asked anew
    clock.now += 16
    assert asks.confirmed("/stop", "a", found) is False                         # too late: asked anew
    assert asks.confirmed("/undo 3", "a", found) is False and asks.confirmed("/undo 2", "a", found) is False
    assert asks.needs("/anything", None) and asks.confirmed("/stop", "a", None) is False


# ------------------------------------------------------------------ the two entrances
class Console:
    def __init__(self) -> None:
        self.lines: List[str] = []

    def print(self, text="", **kw) -> None:
        self.lines.append(str(text))


def harness(monkeypatch) -> Any:
    from backend.core.ouroboros.battle_test import harness as h
    harness = object.__new__(h.BattleTestHarness)
    harness._serpent_flow = type("Flow", (), {"console": Console()})()
    harness._shutdown_event = asyncio.Event()
    harness.ran: List[str] = []                                                # type: ignore[attr-defined]
    for name in ("_repl_cmd_remember", "_repl_cmd_plan", "_repl_cmd_pause", "_repl_cmd_resume",
                 "_repl_cmd_status", "_repl_cmd_cost", "_repl_cmd_ops"):
        monkeypatch.setattr(harness, name, lambda *a, _n=name: harness.ran.append(_n), raising=False)

    async def undo(command):
        harness.ran.append(f"undo:{command}")
    monkeypatch.setattr(harness, "_repl_cmd_undo", undo, raising=False)
    monkeypatch.setattr(harness, "_try_foreground_session", lambda line: False, raising=False)
    monkeypatch.setattr(harness, "_try_chat_text_bridge", lambda line: False, raising=False)
    monkeypatch.setattr(harness, "_repl_chain", lambda: None, raising=False)
    return harness


@pytest.mark.parametrize("line", ["stop", "shutdown", "undo", "undo 3", "remember to rerun the tests",
                                  "plan out the auth refactor", "pause", "resume", "status", "cost"])
def test_a_plain_line_never_runs_a_verb_in_the_harness(monkeypatch, commands_policy, line):
    h = harness(monkeypatch)
    asyncio.run(h._handle_repl_command(line))
    assert h.ran == [] and not h._shutdown_event.is_set()
    assert h._serpent_flow.console.lines                                       # said, never silent


def test_plain_text_goes_to_the_conversation_first(monkeypatch):
    h = harness(monkeypatch)
    handed: List[str] = []
    monkeypatch.setattr(h, "_try_chat_text_bridge", lambda line: handed.append(line) or True)
    asyncio.run(h._handle_repl_command("the build is red again"))
    assert handed == ["the build is red again"] and h._serpent_flow.console.lines == []


def test_stop_runs_only_when_typed_twice(monkeypatch, commands_policy):
    h = harness(monkeypatch)
    asyncio.run(h._handle_repl_command("/stop"))
    assert not h._shutdown_event.is_set() and "Type it again within 15 s" in h._serpent_flow.console.lines[-1]
    asyncio.run(h._handle_repl_command("/stop"))
    assert h._shutdown_event.is_set()


def test_undo_asks_twice_and_a_preview_does_not(monkeypatch, commands_policy):
    h = harness(monkeypatch)
    asyncio.run(h._handle_repl_command("/undo preview 2"))
    assert h.ran == ["undo:/undo preview 2"]
    asyncio.run(h._handle_repl_command("/undo 2"))
    assert h.ran == ["undo:/undo preview 2"]
    asyncio.run(h._handle_repl_command("/undo 2"))
    assert h.ran[-1] == "undo:/undo 2"


def test_with_no_confirmation_policy_stop_is_not_run_and_says_why(monkeypatch, commands_policy):
    commands_policy["cockpit_commands"] = None
    h = harness(monkeypatch)
    for _ in range(3):
        asyncio.run(h._handle_repl_command("/stop"))
    assert not h._shutdown_event.is_set() and "does not hold" in h._serpent_flow.console.lines[-1]


def test_the_fleet_is_paused_and_resumed_by_its_own_command(monkeypatch):
    h = harness(monkeypatch)
    asyncio.run(h._handle_repl_command("/intake pause"))
    asyncio.run(h._handle_repl_command("/intake resume"))
    assert h.ran == ["_repl_cmd_pause", "_repl_cmd_resume"]


@pytest.mark.parametrize("line", ["stop-all", "quit", "exit", "remember to rerun the tests", "cancel",
                                  "status", "risk safe_auto", "goal fix it"])
def test_a_plain_line_never_runs_a_verb_in_the_repl(line):
    handed: List[str] = []
    recorded: List[str] = []

    async def on_command(text):
        handed.append(text)
    repl = sf.SerpentREPL(flow=type("Flow", (), {"console": Console()})(), on_command=on_command)
    repl._running = True
    repl._record_conversation = recorded.append                                 # type: ignore[assignment]
    assert asyncio.run(repl._dispatch_repl_command(line)) is False
    assert handed == [line] and recorded == [line] and repl._running is True


def test_a_command_is_never_recorded_as_conversation():
    recorded: List[str] = []
    repl = sf.SerpentREPL(flow=type("Flow", (), {"console": Console()})(), on_command=None)
    repl._record_conversation = recorded.append                                 # type: ignore[assignment]
    asyncio.run(repl._dispatch_repl_command("/no-such-verb"))
    assert recorded == []


def test_a_plain_answer_with_its_reason_is_never_read_as_naming_an_op():
    assert an.interpret_answer("n it loosens the gate", subject="7759-86") is False
    assert an.interpret_answer("y looks right", subject="7759-86") is True


def test_a_plain_line_is_told_it_is_no_command_and_offered_to_no_verb(monkeypatch):
    h = harness(monkeypatch)
    offered: List[str] = []

    async def plugin(line):
        offered.append(line)
        return False
    monkeypatch.setattr(h, "_try_dispatch_plugin_command", plugin, raising=False)
    monkeypatch.setattr(h, "_try_registry_verb", plugin, raising=False)
    asyncio.run(h._handle_repl_command("stop"))
    assert offered == [] and "commands start with /" in h._serpent_flow.console.lines[-1]


def test_a_command_the_policy_does_not_list_runs_the_first_time(monkeypatch, commands_policy):
    commands_policy["cockpit_commands"] = {"confirm": ["/stop"], "confirm_within_s": 15}
    h = harness(monkeypatch)
    asyncio.run(h._handle_repl_command("/undo 1"))
    assert h.ran == ["undo:/undo 1"]
