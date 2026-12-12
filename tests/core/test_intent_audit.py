"""What a planned action DOES, judged before it runs -- by meaning, not by
keywords; a message checked against the user's own words (2026-11-14 00:57:
a send to "the most recent conversation", which nobody named, went out
unasked: the keyword analyzer called every step "unknown", and unknown ran)."""
from __future__ import annotations

import asyncio
import types
from typing import Optional

import pytest

from backend.core import intent_audit as ia
from backend.core.outbound_message import Outbound


def brain_says(*steps, delay: float = 0.0, raises: Optional[Exception] = None):
    """A brain that judges with *steps* (the tool's items); records what it was shown."""
    shown = []

    async def brain(messages, tools):
        shown.append(messages[1]["content"])
        assert tools[0]["function"]["name"] == ia.TOOL
        if delay:
            await asyncio.sleep(delay)
        if raises is not None:
            raise raises
        call = types.SimpleNamespace(name=ia.TOOL, parsed_arguments=lambda: {"steps": list(steps)})
        return types.SimpleNamespace(tool_calls=[call])
    brain.shown = shown
    return brain


def judge(steps, brain, words=None, goal="g"):
    return asyncio.run(ia.audit(steps, goal=goal, words=words, brain=brain))


ZACH = {"index": 0, "effect": "communicates", "data_impact": "none", "message_text": "testing jarvis",
        "recipient": "Zach", "app": "WhatsApp"}
MOST_RECENT = {"index": 1, "effect": "communicates", "message_text": "testing jarvis",
               "recipient": "the most recent conversation", "app": "Messages"}


def test_tonights_two_sends_one_named_by_the_user_one_invented():
    heard = "okay jarvis and whatsapp message zach saying testing jarvis"
    v = judge(["send testing jarvis to Zach in WhatsApp", "send it to the most recent conversation"],
              brain_says(ZACH, MOST_RECENT), words=heard)
    assert v[0].effect == ia.COMMUNICATES and v[0].grounded and not v[0].needs_confirmation
    assert v[1].effect == ia.COMMUNICATES and not v[1].grounded and v[1].needs_confirmation
    assert v[1].preview("x").startswith('Send "testing jarvis') and "most recent conversation" in v[1].preview("x")


def test_a_misheard_message_is_not_the_users_words():
    # "text trec saying testing job is messages" -> the planner sent "testing jarvis"
    item = dict(ZACH, recipient="Trec", app="Messages")
    v = judge(["text Trec testing jarvis"], brain_says(item), words="jarvis text trec saying testing job is messages")
    assert not v[0].grounded and v[0].needs_confirmation


def test_every_word_of_the_text_in_order_and_of_the_recipient():
    m = Outbound("testing jarvis", "Zach", "WhatsApp")
    assert ia.grounded(m, "Message ZACH saying: Testing, Jarvis!")             # case and punctuation
    assert not ia.grounded(m, "message zach saying jarvis testing")              # not in order
    assert not ia.grounded(m, "message saying testing jarvis")                   # no recipient
    assert not ia.grounded(m, "")
    assert not ia.grounded(Outbound("testing jarvis", "", "WhatsApp"), "testing jarvis")   # recipient unknown


@pytest.mark.parametrize("effect, asks", [("reads", False), ("changes_local", False), ("deletes", True),
                                          ("spends", True), ("account_security", True), ("unknown", True)])
def test_what_asks_is_the_effect(effect, asks):
    v = judge(["do it"], brain_says({"index": 0, "effect": effect, "data_impact": "none"}))
    assert v[0].effect == effect and v[0].needs_confirmation is asks


def test_what_asks_is_configured_but_unknown_always_asks(monkeypatch):
    monkeypatch.setenv("JARVIS_CONFIRM_EFFECTS", "spends")
    assert ia.confirm_effects() == {"spends", "unknown"}
    v = judge(["a", "b"], brain_says({"index": 0, "effect": "deletes", "data_impact": "none"},
                                     {"index": 1, "effect": "spends", "data_impact": "none"}))
    assert [x.needs_confirmation for x in v] == [False, True]


def test_nothing_unjudged_runs_unasked():
    cases = [
        brain_says(raises=RuntimeError("lane off")),                         # the brain is down
        brain_says(),                                                        # it judged nothing
        brain_says({"index": 0, "effect": "harmless"}),                      # an effect outside the set
        brain_says({"index": 0, "effect": "communicates"}),                 # a message with no text
        brain_says({"index": 7, "effect": "reads"}),                         # another step's number
    ]
    for brain in cases:
        v = judge(["press Send"], brain)
        assert v[0].effect == ia.UNKNOWN and v[0].needs_confirmation, brain


def test_a_brain_that_does_not_answer_in_time_asks(monkeypatch):
    monkeypatch.setenv("JARVIS_INTENT_AUDIT_TIMEOUT_S", "0.05")
    v = judge(["press Send"], brain_says({"index": 0, "effect": "reads"}, delay=1))
    assert v[0].effect == ia.UNKNOWN and v[0].needs_confirmation


def test_every_step_in_one_judgement_with_the_goal():
    brain = brain_says({"index": 0, "effect": "reads"}, {"index": 1, "effect": "changes_local"})
    judge(["open Notes", "write milk"], brain, goal="make a note saying milk")
    assert len(brain.shown) == 1
    assert "Goal: make a note saying milk" in brain.shown[0] and "0. open Notes" in brain.shown[0]


def test_the_users_words_are_the_commands_own_by_default():
    from backend.core.command_identity import words_scope

    async def scenario():
        with words_scope("message   Zach saying testing jarvis"):
            return await ia.audit(["send"], brain=brain_says(ZACH))
    assert asyncio.run(scenario())[0].grounded
    assert not asyncio.run(ia.audit(["send"], brain=brain_says(ZACH)))[0].grounded   # outside a command
