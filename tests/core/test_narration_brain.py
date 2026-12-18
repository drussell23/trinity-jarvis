"""Optional narration comes from the least-cost brain
(voice_brain_lane.background_text), with the fallback line said when it
cannot serve. It used to go through jarvis_prime_client (retired 2026-12-17)."""
from __future__ import annotations

import asyncio

import pytest

from backend.context_intelligence.executors import intelligent_narrator as inar
from backend.core import voice_brain_lane
from backend.core.supervisor import unified_voice_orchestrator as uvo


@pytest.fixture
def spoken(monkeypatch):
    said = []

    async def speak(message, priority, source, wait, topic=None):
        said.append(message)
        return True

    monkeypatch.setattr(uvo, "speak", speak)
    return said


def _brain(monkeypatch, outcome):
    calls = []

    async def background_text(messages, *, caller_id, max_tokens=None):
        calls.append((messages, caller_id, max_tokens))
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome, "doubleword"

    monkeypatch.setattr(voice_brain_lane, "background_text", background_text)
    return calls


def test_the_generated_sentence_is_said(monkeypatch, spoken):
    calls = _brain(monkeypatch, '  "Training finished, Sir."  ')
    assert asyncio.run(uvo.speak_intelligent("ctx", "training", "Training done.")) is True
    assert spoken == ["Training finished, Sir."]
    (messages, caller_id, max_tokens), = calls
    assert caller_id == "speak_intelligent" and max_tokens == 50
    assert messages[0]["role"] == "user" and "Event: training" in messages[0]["content"]


@pytest.mark.parametrize("outcome", [voice_brain_lane.BrainFault("lane_off", "off"), RuntimeError("x")])
def test_the_fallback_is_said_when_no_brain_serves(monkeypatch, spoken, outcome):
    _brain(monkeypatch, outcome)
    asyncio.run(uvo.speak_intelligent("ctx", "training", "Training done."))
    assert spoken == ["Training done."]


@pytest.mark.parametrize("text", ["", "Ok.", "Done!"])
def test_a_sentence_of_five_characters_or_fewer_is_not_said(monkeypatch, spoken, text):
    _brain(monkeypatch, text)
    asyncio.run(uvo.speak_intelligent("ctx", "training", "Training done."))
    assert spoken == ["Training done."]


def test_a_six_character_sentence_is_said(monkeypatch, spoken):
    _brain(monkeypatch, "Ready.")
    asyncio.run(uvo.speak_intelligent("ctx", "training", "Training done."))
    assert spoken == ["Ready."]


# -- the document narrator ----------------------------------------------------------

def test_the_narrator_finds_the_least_cost_brain(monkeypatch):
    _brain(monkeypatch, "x")
    narrator = inar.IntelligentNarrator()
    asyncio.run(narrator._detect_available_backends())
    assert narrator._jarvis_prime is voice_brain_lane.background_text
    assert narrator._backend_available[inar.NarratorBackend.JARVIS_PRIME] is True
    assert narrator._preferred_backend is inar.NarratorBackend.JARVIS_PRIME


def test_an_injected_brain_is_kept(monkeypatch):
    async def mine(messages, *, caller_id, max_tokens=None):
        return "mine", "test"

    narrator = inar.IntelligentNarrator(narration_brain=mine)
    asyncio.run(narrator._detect_available_backends())
    assert narrator._jarvis_prime is mine


def test_the_narration_is_the_brains_words_unquoted(monkeypatch):
    calls = []

    async def brain(messages, *, caller_id, max_tokens=None):
        calls.append((messages, caller_id, max_tokens))
        return ' "Drafting the introduction now." ', "local"

    narrator = inar.IntelligentNarrator(narration_brain=brain)
    assert asyncio.run(narrator._generate_with_jarvis_prime("say it")) == "Drafting the introduction now."
    assert calls == [([{"role": "user", "content": "say it"}], "intelligent_narrator", 80)]


def test_an_empty_narration_is_a_failure(monkeypatch):
    async def brain(messages, *, caller_id, max_tokens=None):
        return ' "" ', "local"

    narrator = inar.IntelligentNarrator(narration_brain=brain)
    with pytest.raises(RuntimeError, match="empty"):
        asyncio.run(narrator._generate_with_jarvis_prime("say it"))
