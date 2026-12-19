"""JARVIS says what kind of meeting each event is, and follows a conversation.

2026-10-14: asked whether a meeting was on Zoom, Teams or Meet, JARVIS
guessed from the title -- only ``hangoutLink`` was kept, so a Teams event lost
its link and no event said where it was held. Asked a follow-up ("which one
is on teams?"), it answered by looking at the screen: the conversation history
had no writer, and every layer that decides something about a command saw
only its words. A restating pass in between was lossy (the local 30B dropped
"tomorrow", or wrote today's date into an unrelated email question); the
exchange itself now reaches the classifier through one context channel.
"""
from __future__ import annotations

import asyncio
import time
import types

import pytest

from backend.core import command_identity as ci


# ---------------------------------------------------------- meeting platform
def test_the_calendar_names_the_conference_and_its_video_link():
    from backend.system.google_workspace import event_meeting
    event = {"conferenceData": {
        "conferenceSolution": {"name": "Microsoft Teams Meeting"},
        "entryPoints": [{"entryPointType": "phone", "uri": "tel:+1"},
                        {"entryPointType": "video", "uri": "https://teams.microsoft.com/l/x"}]}}
    assert event_meeting(event) == {"meeting_platform": "Microsoft Teams Meeting",
                                    "meeting_link": "https://teams.microsoft.com/l/x"}


def test_a_pasted_invite_is_named_by_its_link_host():
    from backend.system.google_workspace import event_meeting
    pasted = {"location": "Join: https://us02web.zoom.us/j/123?pwd=abc."}
    assert event_meeting(pasted) == {"meeting_platform": "us02web.zoom.us",
                                     "meeting_link": "https://us02web.zoom.us/j/123?pwd=abc"}
    meet = {"hangoutLink": "https://meet.google.com/abc-defg-hij"}
    assert event_meeting(meet)["meeting_platform"] == "meet.google.com"


def test_an_event_held_nowhere_online_says_nothing_about_where():
    from backend.system.google_workspace import event_meeting
    assert event_meeting({"location": "Conference Room B"}) == {"meeting_platform": "",
                                                                "meeting_link": ""}


# --------------------------------------------------------------- conversation
def _context():
    from backend.api.unified_command_processor import UnifiedContext
    return UnifiedContext(conversation_history=[])


def test_each_exchange_is_kept_for_the_next_command():
    context = _context()
    context.record_turn("user", "do I have any meetings tomorrow?")
    context.record_turn("assistant", "Three: a screening at 8 on Teams, ...")
    context.record_turn("assistant", "   ")                              # nothing said
    turns = context.recent_turns()
    assert [{k: t[k] for k in ("role", "content")} for t in turns] == [
        {"role": "user", "content": "do I have any meetings tomorrow?"},
        {"role": "assistant", "content": "Three: a screening at 8 on Teams, ..."}]
    assert all(isinstance(t["at"], float) for t in turns)       # when each was said


def test_the_history_is_bounded(monkeypatch):
    monkeypatch.setenv("JARVIS_CONVERSATION_TURNS", "3")
    context = _context()
    for n in range(5):
        context.record_turn("user", f"q{n}")
    assert [t["content"] for t in context.recent_turns()] == ["q2", "q3", "q4"]


def test_a_question_after_a_pause_starts_a_new_conversation(monkeypatch):
    monkeypatch.setenv("JARVIS_CONVERSATION_IDLE_S", "600")
    monkeypatch.setenv("JARVIS_CONVERSATION_TURNS", "not a number")   # a typo is the default
    context = _context()
    context.record_turn("user", "an old topic")
    context.conversation_history[-1]["timestamp"] = time.time() - 3600
    context.record_turn("user", "the current one")
    assert [t["content"] for t in context.recent_turns()] == ["the current one"]


def test_the_conversation_reaches_every_layer_through_one_scope():
    assert ci.conversation_text() == "" and ci.conversation_preamble() == ""
    turns = [{"role": "user", "content": "meetings tomorrow?"},
             {"role": "assistant", "content": "Three."}]

    async def inside():
        await asyncio.sleep(0)
        return ci.conversation_text()

    with ci.conversation_scope(turns):
        assert asyncio.run(inside()) == "- User: meetings tomorrow?\n- JARVIS: Three."
        assert "meetings tomorrow?" in ci.conversation_preamble()
    assert ci.conversation_text() == ""


class _Recorder:
    def __init__(self, content):
        self.prompts = []
        self.content = content

    async def generate(self, **kw):
        self.prompts.append(kw["prompt"])
        return types.SimpleNamespace(content=self.content, source="local_prime", latency_ms=1.0)


def test_the_classifier_reads_a_follow_up_with_its_conversation(monkeypatch):
    from backend.core import intent_classifier as icm
    from backend.core import prime_router as pr
    recorder = _Recorder('{"answer_from_own_knowledge": false, "capability": "mail", '
                         '"confidence": 0.9}')

    async def router():
        return recorder
    monkeypatch.setattr(pr, "get_prime_router", router)
    monkeypatch.setattr(pr, "require_generation", lambda r: r.content)
    classifier = icm.IntentClassifier()

    async def budget():
        return 5.0
    monkeypatch.setattr(classifier, "_classify_budget_s", budget)
    with ci.conversation_scope([{"role": "user", "content": "do I have any meetings tomorrow?"}]):
        asyncio.run(classifier.classify_async("which one is on teams?"))
    assert "do I have any meetings tomorrow?" in recorder.prompts[0]
    assert recorder.prompts[0].rstrip().endswith('"which one is on teams?"')


@pytest.mark.parametrize("said", ["", "   "])
def test_an_empty_turn_never_enters_a_prompt(said):
    assert ci.conversation_text([{"role": "user", "content": said}]) == ""
