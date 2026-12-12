"""Every message JARVIS sends to another person ends with the operator's
signature (JARVIS_MSG_SIGNATURE, from the .env) -- and none leaves unsigned
(2026-11-14: "testing jarvis" reached Zach with nothing saying JARVIS sent it)."""
from __future__ import annotations

import pathlib
import re

import pytest

from backend.core import outbound_message as om

REPO = pathlib.Path(__file__).resolve().parents[2]


@pytest.fixture
def signed(monkeypatch):
    monkeypatch.setenv(om.SIGNATURE_ENV, "~ sent by J")
    return "~ sent by J"


def test_a_message_is_signed_once(signed):
    assert om.sign("testing jarvis") == "testing jarvis ~ sent by J"
    assert om.sign(om.sign("testing jarvis")) == "testing jarvis ~ sent by J"
    assert om.is_signed("hi ~ sent by J") and not om.is_signed("hi")


def test_no_signature_configured_means_no_message_is_sent(monkeypatch):
    for value in (None, "", "   "):
        if value is None:
            monkeypatch.delenv(om.SIGNATURE_ENV, raising=False)
        else:
            monkeypatch.setenv(om.SIGNATURE_ENV, value)
        with pytest.raises(om.UnsignedMessage):
            om.sign("hi")
        assert "will not be sent" in om.Outbound("hi", "Sam", "Messages").preview()


def test_a_planned_send_is_rewritten_to_send_the_signed_text(signed):
    m = om.Outbound("testing jarvis", "Zach", "WhatsApp")
    goal = 'In WhatsApp, open the chat with Zach, then type and send the message "testing jarvis".'
    assert om.signed_goal(goal, m) == ('In WhatsApp, open the chat with Zach, then type and send the message '
                                       '"testing jarvis ~ sent by J".')
    assert om.signed_goal("Text Zach saying Testing Jarvis now", m) == "Text Zach saying testing jarvis ~ sent by J now"
    assert om.signed_goal("Message Zach.", m) == 'Message Zach. The message text, exactly: "testing jarvis ~ sent by J"'
    once = om.signed_goal(goal, m)
    assert om.signed_goal(once, m) == once


def test_text_the_hands_type_goes_out_signed_only_when_it_is_an_allowed_message(signed):
    assert om.as_sent("testing jarvis") == "testing jarvis"                 # nothing may be sent
    with om.allowing([om.Outbound("testing jarvis", "Zach", "WhatsApp")]):
        assert om.as_sent("Testing, Jarvis.") == "testing jarvis ~ sent by J"
        assert om.as_sent("testing jarvis ~ sent by J") == "testing jarvis ~ sent by J"
        assert om.as_sent("Zach") == "Zach"                                 # searching for the recipient
    assert om.allowed() == ()


def test_the_signature_lives_in_configuration_not_in_code():
    """The .env holds it; the only signature string in backend/ is the
    variable's name."""
    offenders = []
    for path in (REPO / "backend").rglob("*.py"):
        if "/venv/" in path.as_posix():
            continue
        text = path.read_text(errors="replace")
        if re.search(r"sent via JARVIS", text, re.IGNORECASE):
            offenders.append(str(path.relative_to(REPO)))
    assert not offenders


def test_an_approved_message_is_typed_once_per_command_even_across_plans(signed):
    """2026-11-14 07:07: "texting" went to Zach three times -- the hands typed
    it and pressed Return in three turns. And a planner that tries again runs
    a new plan under the same command."""
    from backend.core.command_identity import command_scope

    om.reset_for_tests()
    zach = om.Outbound("texting", "Zach", "WhatsApp")
    with command_scope("cmd-1"):
        with om.allowing([zach]):
            text, message = om.claim("Texting.")
            assert text == "texting ~ sent by J" and message == zach
            om.mark_typed(message)
            with pytest.raises(om.AlreadySent, match="already typed and sent to Zach"):
                om.claim("texting")
            assert om.claim("Zach") == ("Zach", None)                     # other text is free
        with om.allowing([om.Outbound("texting", "Zach", "WhatsApp")]):  # the next plan, same command
            with pytest.raises(om.AlreadySent):
                om.claim("texting ~ sent by J")
    with command_scope("cmd-2"):                                         # a new command may send it
        with om.allowing([zach]):
            assert om.claim("texting")[1] == zach


def test_a_type_that_did_not_happen_does_not_use_the_message_up(signed):
    from backend.core.command_identity import command_scope

    om.reset_for_tests()
    with command_scope("cmd-3"), om.allowing([om.Outbound("hi", "Sam", "Messages")]):
        _, message = om.claim("hi")                                       # claimed, never marked typed
        assert om.claim("hi")[1] == message
