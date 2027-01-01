"""A message is for a person the user named -- settled before they are asked.

2026-11-17 08:25: the user said "messages Brenden, saying thank you"; speech
recognition heard "messages branded". The plan said "Brandon", the approval
asked about "Brandon", the user approved, and the hands sent it to Brandon
Chavira. Now: PREPARE (resolve the recipient against Contacts from the words
the user said) -> APPROVE (the prompt names the person in full) -> COMMIT
(the hands write it only into that person's conversation).
"""
from __future__ import annotations

import asyncio
import types
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.core import outbound_message as om
from backend.core import recipient_resolution as rr
# The hands' tests open no app: their stand-in for desktop_open.open_app,
# autouse, applies here too (it opened the operator's Messages before,
# tests/desktop_guard.py).
from tests.core.test_app_hands import _opened  # noqa: F401
from tests.support.words_may_leave import words_may_leave  # noqa: F401 -- a fixture


@pytest.fixture(autouse=True)
def _no_conversation_opens(monkeypatch):
    """The hands open a person's conversation by its address (``open -g``):
    here it opens nothing, so the window check alone decides -- and nothing
    reaches the desktop."""
    import subprocess

    from backend.core import bounded_subprocess

    async def run_bounded_async(cmd, **_: Any):
        return subprocess.CompletedProcess(cmd, 1, "", "refused in tests")

    monkeypatch.setattr(bounded_subprocess, "run_bounded_async", run_bounded_async)


def person(id: str, name: str, *handles: str) -> types.SimpleNamespace:
    """A person as resolution reads one (``contact_resolver.Person``'s
    fields). Not that class: importing ``backend.system`` brings in its
    whole package, transformers among it, for every test after this one."""
    return types.SimpleNamespace(id=id, name=name, handles=tuple(handles))


BRANDON = person("id-brandon", "Brandon Chavira", "+1 (555) 000-0001")
BRENDEN = person("id-brenden", "Brenden Sprague", "+1 (555) 000-0002", "b@ex.com")
SAM_LEE = person("id-sam-lee", "Sam Lee")
SAM_PARK = person("id-sam-park", "Sam Park")
THANH = person("id-thanh", "Thanh Nguyen")
PEOPLE = (BRANDON, BRENDEN, SAM_LEE, SAM_PARK, THANH)
SAID = "open messages and then messages branded saying thank you"


@pytest.fixture
def directory(monkeypatch):
    """The Contacts directory the resolver reads (the conftest's is empty)."""
    holder: Dict[str, Any] = {"people": PEOPLE}

    async def people():
        return holder["people"]
    monkeypatch.setattr(rr, "_directory", people)
    return holder


# -- who it is for ---------------------------------------------------------------------

def test_a_misheard_word_is_never_taken_for_a_name_the_user_did_not_say():
    found = rr.resolve_in(PEOPLE, "Brandon", SAID)
    assert found.state == rr.AMBIGUOUS and found.person is None
    assert [p.name for p in found.candidates] == ["Brandon Chavira", "Brenden Sprague"]   # sounds alike, both offered
    assert 'heard "branded"' in found.question and "Brandon Chavira or Brenden Sprague" in found.question
    assert "Thanh" not in found.question                       # "thank" is not a name the plan read


def test_a_name_the_user_said_is_that_person_and_nobody_else():
    assert rr.resolve_in(PEOPLE, "Brenden", "send thank you to brenden").person is BRENDEN
    assert rr.resolve_in(PEOPLE, "Brandon", "send thank you to brandon").person is BRANDON
    # Their name as a single word, or split as speech splits it.
    assert rr.resolve_in((person("x", "Maryann Ortiz"),), "Maryann", "text mary ann hi").state == rr.RESOLVED


def test_a_name_more_than_one_person_has_is_asked_unless_the_whole_name_was_said():
    sam = rr.resolve_in(PEOPLE, "Sam", "text sam that i'm late")
    assert sam.state == rr.AMBIGUOUS and {p.name for p in sam.candidates} == {"Sam Lee", "Sam Park"}
    assert "more than one person" in sam.question
    assert rr.resolve_in(PEOPLE, "Sam", "text sam lee that i'm late").person is SAM_LEE   # not the plan's reading


def test_a_name_that_sounds_the_same_is_offered_however_it_is_spelled():
    kathryn = person("id-k", "Kathryn Moss")
    found = rr.resolve_in((kathryn, BRANDON), "Catherine", "text catherine i'm here")   # 62% alike in spelling
    assert found.state == rr.AMBIGUOUS and found.candidates == (kathryn,)


def test_a_single_near_name_the_user_did_not_say_is_still_asked():
    found = rr.resolve_in((BRANDON, THANH), "Brandon", SAID)
    assert found.state == rr.AMBIGUOUS and [p.name for p in found.candidates] == ["Brandon Chavira"]
    assert "Did you mean Brandon Chavira?" in found.question


def test_nobody_near_and_contacts_unreadable_are_said_and_nothing_is_sent():
    unknown = rr.resolve_in(PEOPLE, "Zed", "send hi to zed")
    assert unknown.state == rr.UNKNOWN and "couldn't find zed" in unknown.question
    unread = rr.resolve_in(None, "Brenden", "text brenden")
    assert unread.state == rr.UNAVAILABLE and "didn't send it" in unread.question


def test_a_handle_is_its_owner():
    assert rr.resolve_in(PEOPLE, "+15550000002", "text +1 555 000 0002 hi").person is BRENDEN
    assert rr.resolve_in(PEOPLE, "b@ex.com", "email b@ex.com").person is BRENDEN


def test_one_address_however_it_is_written():
    assert rr.same_handle("+1 (555) 000-0002", "5550000002") and rr.same_handle("B@Ex.com", "b@ex.com")
    assert not rr.same_handle("+1 (555) 000-0002", "+1 (555) 000-0003")
    assert not rr.same_handle("00-0002", "+1 (555) 000-0002")             # too few digits to be one number
    assert not rr.same_handle("Brenden Sprague", "brendensprague@ex.com")
    assert not rr.same_handle("b@ex.com", "b@ex.co")


def test_the_question_names_at_most_the_configured_few(monkeypatch):
    many = tuple(person(f"b{i}", f"Brandon {chr(65 + i)}") for i in range(6))
    monkeypatch.setenv("JARVIS_RECIPIENT_SUGGESTIONS", "2")
    found = rr.resolve_in(many, "Brandon", SAID)
    assert len(found.candidates) == 2 and "(and 4 more)" in found.question


def test_only_apps_that_address_contacts_are_resolved(monkeypatch):
    assert rr.addresses_contacts("Messages") and not rr.addresses_contacts("Slack")
    monkeypatch.setenv("JARVIS_CONTACT_ADDRESSED_APPS", "Messages, WhatsApp")
    assert rr.addresses_contacts("WhatsApp")


# -- the directory: one read, shared, never an empty one for an unread one -------------

def test_the_directory_is_one_read_shared_and_kept(monkeypatch):
    from backend.system import contact_resolver as cr, jxa

    calls: List[str] = []

    async def run_jxa(script, *args, timeout=None, key=None):
        calls.append(script)
        await asyncio.sleep(0.01)
        return jxa.JxaResult("ok", value=[
            {"id": "1", "name": "Brenden Sprague", "phones": ["+1 555"], "emails": ["b@ex.com"]},
            {"id": "", "name": "no id"}, {"id": "3", "name": "  "}, "junk"])
    monkeypatch.setattr(jxa, "run_jxa", run_jxa)
    resolver = _fresh_resolver(cr)

    async def twice():
        return await asyncio.gather(resolver.people(), resolver.people())
    first, second = asyncio.run(twice())
    assert len(calls) == 1 and first == second == (cr.Person("1", "Brenden Sprague", ("+1 555",), ("b@ex.com",)),)
    assert first[0].handles == ("+1 555", "b@ex.com")
    asyncio.run(resolver.people())
    assert len(calls) == 1                                       # kept
    asyncio.run(resolver.people(refresh=True))
    assert len(calls) == 2


def _fresh_resolver(cr):
    resolver = object.__new__(cr.ContactResolver)
    resolver._initialized = False
    cr.ContactResolver.__init__(resolver)
    return resolver


def test_an_unread_directory_is_none_and_not_kept(monkeypatch):
    from backend.system import contact_resolver as cr, jxa

    answers = [jxa.JxaResult("error", error="not allowed"), jxa.JxaResult("ok", value=[{"id": "1", "name": "A B"}])]

    async def run_jxa(script, *args, timeout=None, key=None):
        return answers.pop(0)
    monkeypatch.setattr(jxa, "run_jxa", run_jxa)
    resolver = _fresh_resolver(cr)
    assert asyncio.run(resolver.people()) is None                # unread is not "nobody"
    assert asyncio.run(resolver.people()) == (cr.Person("1", "A B"),)   # and is read again


# -- PREPARE in the gate, then APPROVE ----------------------------------------------------

class _Provider:
    def __init__(self, approve: bool = True) -> None:
        self.approve, self.asked = approve, []

    async def request(self, context):
        self.asked.append(context.description)
        return "r1"

    async def await_decision(self, request_id, timeout):
        from backend.core.ouroboros.governance.approval_provider import ApprovalStatus
        return types.SimpleNamespace(status=ApprovalStatus.APPROVED if self.approve else ApprovalStatus.REJECTED,
                                     approver="operator")


class _Switch:
    def is_kill_switch_active(self):
        return False


def _gate(message: om.Outbound, words: str, approve: bool = True):
    from backend.core import intent_audit as ia
    from backend.core.agentic_safety_gate import AgenticSafetyGate

    async def auditor(texts, *, goal=""):
        return [ia.Verdict(0, ia.COMMUNICATES, "sends", message, ia.grounded(message, words))]
    return AgenticSafetyGate(confirmation_timeout_s=1, safety_manager=_Switch(), provider=_Provider(approve),
                             auditor=auditor)


def _audit(gate, words: str):
    from backend.core.command_identity import command_words

    async def go():
        token = command_words.set(words)
        try:
            return await gate.audit_plan([{"description": "send it"}], words)
        finally:
            command_words.reset(token)
    return asyncio.run(go())


def test_the_gate_binds_the_named_person_and_the_approval_names_them_in_full(directory, monkeypatch):
    monkeypatch.setenv(om.SIGNATURE_ENV, "~ sig")
    words = "message brenden"                                   # the person named, the text not: it asks
    gate = _gate(om.Outbound("see you at six", "Brenden", "Messages"), words)
    audit = _audit(gate, words)
    assert audit.unresolved == {}
    step = audit.risky_steps[0]
    assert step.message.contact_id == "id-brenden" and step.message.recipient == "Brenden Sprague"
    assert step.message.handles == BRENDEN.handles
    assert step.text == 'Send "see you at six ~ sig" to Brenden Sprague in Messages'


def test_a_recipient_not_settled_is_never_put_up_for_approval(directory, monkeypatch):
    monkeypatch.setenv(om.SIGNATURE_ENV, "~ sig")
    gate = _gate(om.Outbound("thank you", "Brandon", "Messages"), SAID)
    audit = _audit(gate, SAID)
    assert list(audit.unresolved) == [0] and "Brandon Chavira or Brenden Sprague" in audit.unresolved[0]
    assert audit.risky_steps == [] and audit.messages == []     # neither asked nor allowed


def test_another_app_keeps_the_name_as_written(directory, monkeypatch):
    monkeypatch.setenv(om.SIGNATURE_ENV, "~ sig")
    gate = _gate(om.Outbound("hi", "design-team", "Slack"), "post hi")
    audit = _audit(gate, "post hi")
    assert audit.unresolved == {} and audit.risky_steps[0].message.contact_id == ""


def test_the_plan_declines_the_unsettled_send_with_the_question_and_asks_nothing(directory, monkeypatch):
    from backend.core import headless_command, runtime_task_orchestrator as rto

    monkeypatch.setenv(om.SIGNATURE_ENV, "~ sig")
    gate = _gate(om.Outbound("thank you", "Brandon", "Messages"), SAID)
    monkeypatch.setattr(headless_command, "action_gate", lambda: gate)
    orchestrator = rto.RuntimeTaskOrchestrator.__new__(rto.RuntimeTaskOrchestrator)
    from backend.core.command_identity import command_words
    token = command_words.set(SAID)
    try:
        out = asyncio.run(orchestrator._authorize(
            [{"goal": 'In Messages, send "thank you" to Brandon.', "capability": "operate_app"}], SAID))
    finally:
        command_words.reset(token)
    assert gate._provider.asked == [] and out.messages == []
    assert "Did you mean Brandon Chavira or Brenden Sprague?" in out.declined[0]


# -- COMMIT: only into that person's conversation --------------------------------------------

def _hands(window: str, message: om.Outbound):
    from backend.core import app_hands as h
    from tests.core.test_app_hands import Actuator, Gate, brain_says, turn

    view = {"window": window, "elements": [{"id": "e2", "kind": "text entry area", "label": "", "can": ["set"],
                                             "focused": True}]}
    act = Actuator([view], reflect=True)

    async def scenario():
        with om.allowing([message]):
            return await h.operate("Messages", "x", actuator=act, gate=Gate(), brain=brain_says(
                turn({"op": "type", "id": "e2", "text": message.text, "mode": "replace_all"}), {"op": "done", "summary": "x"}))
    return asyncio.run(scenario()), act


def test_the_approved_message_is_written_only_into_that_persons_conversation(monkeypatch):
    monkeypatch.setenv(om.SIGNATURE_ENV, "~ sig")
    bound = om.Outbound("thank you", "Brenden", "Messages").bound_to(BRENDEN)
    out, act = _hands("Brandon Chavira", bound)
    assert [c for c in act.acts() if c.get("op") == "set"] == []           # never typed
    assert any("not Brenden Sprague's" in s for s in out.steps)
    out, act = _hands("Brenden Sprague", bound)
    assert [c.get("text") for c in act.acts() if c.get("op") == "set"] == ["thank you ~ sig"]
    out, act = _hands("(555) 000-0002", bound)                             # not saved there: titled by number
    assert [c.get("text") for c in act.acts() if c.get("op") == "set"] == ["thank you ~ sig"]
    out, act = _hands("Brenden", bound)                                    # a conversation titled by half a name
    assert [c for c in act.acts() if c.get("op") == "set"] == []


def test_the_same_words_approved_for_two_people_go_to_whoever_is_open(monkeypatch):
    from backend.core import app_hands as h
    from backend.core.command_identity import command_scope
    from tests.core.test_app_hands import Actuator, Gate, brain_says, turn

    monkeypatch.setenv(om.SIGNATURE_ENV, "~ sig")
    om.reset_for_tests()
    both = [om.Outbound("thank you", "Brenden", "Messages").bound_to(BRENDEN),
            om.Outbound("thank you", "Brandon", "Messages").bound_to(BRANDON)]
    field = [{"id": "e2", "kind": "text entry area", "label": "", "can": ["set"], "focused": True}]

    def typed_in(window):
        act = Actuator([{"window": window, "elements": field}], reflect=True)

        async def scenario():
            return await h.operate("Messages", "x", actuator=act, gate=Gate(), brain=brain_says(
                turn({"op": "type", "id": "e2", "text": "thank you", "mode": "replace_all"}), {"op": "done", "summary": "x"}))
        asyncio.run(scenario())
        return [c.get("text") for c in act.acts() if c.get("op") == "set"]

    with command_scope("cmd-two"), om.allowing(both):
        assert typed_in("Brandon Chavira") == ["thank you ~ sig"]       # Brandon's, though Brenden's is first
        assert typed_in("Brenden Sprague") == ["thank you ~ sig"]


def test_an_unbound_message_is_typed_as_before(monkeypatch):
    monkeypatch.setenv(om.SIGNATURE_ENV, "~ sig")
    out, act = _hands("Someone", om.Outbound("hi", "design-team", "Slack"))
    assert [c.get("text") for c in act.acts() if c.get("op") == "set"] == ["hi ~ sig"]


def test_the_same_text_to_another_person_is_another_message(monkeypatch):
    once = om.Outbound("thank you", "Brenden", "Messages").bound_to(BRENDEN)
    other = om.Outbound("thank you", "Brandon", "Messages").bound_to(BRANDON)
    assert om._identity(once) != om._identity(other)
    assert om._identity(once) == om._identity(om.Outbound("thank you", "B. Sprague", "Messages").bound_to(BRENDEN))
