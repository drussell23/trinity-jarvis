"""A look at the screen is one moment: it never promises a watch.

2026-11-30 00:00, live: "can you see my current screen, I want you to watch for
this word to finish". The fast brain ran its own one-look action
(look_at_screen): nothing in its contract said it was one moment, so "look"
seemed to cover "watch". The vision model, handed "watch for this word" as the
question to answer, wrote "I am watching for that word. Once the 30-second
timer finishes..." -- spoken as it was. Nothing was watching; "finished"
appeared and JARVIS said nothing.

Both ends now say what a look is: the action's contract (what the fast brain
chooses from, and the planner too) declares it one look that keeps nothing
watching, so a request to be told later is not its to answer; and the vision
model is told the same, so a look that does run never promises what nothing
will do.
"""
from __future__ import annotations

import asyncio
import base64
from typing import Any, Dict

import pytest

from backend.core.action_contract import declared_actions
from backend.core.runtime_task_orchestrator import RuntimeTaskOrchestrator


def test_the_look_offered_to_the_brains_says_it_is_one_moment_that_keeps_nothing_watching():
    from backend.core.voice_two_brain import reflex_tool

    contract = declared_actions(RuntimeTaskOrchestrator)["look_at_screen"]
    assert contract.reflex                                   # the fast brain's own: chosen by this text alone
    offered = reflex_tool("look_at_screen", contract)["function"]["description"]
    assert offered == contract.summary                       # one text: the tool, the planner's catalogue
    said = offered.lower()
    assert "once" in said and "keeps nothing watching" in said and "later" in said


@pytest.fixture
def look(monkeypatch) -> Dict[str, Any]:
    from backend.vision import lean_loop, local_vision_client, screen_question as sq

    seen: Dict[str, Any] = {"prompts": []}

    class Answer:
        ok, text, error, latency_ms, model = True, "A Terminal running sleep 30.", "", 1.0, "m"

    class Client:
        enabled = True

        async def describe(self, image: bytes, prompt: str, **kw: Any) -> Answer:
            seen["prompts"].append(prompt)
            seen["image"] = image
            return Answer()

    class Loop:
        async def capture_screen(self) -> str:
            return base64.b64encode(b"png").decode()

    async def nothing() -> str:
        return ""
    monkeypatch.setattr(local_vision_client, "get_local_vision_client", lambda: Client())
    monkeypatch.setattr(lean_loop.LeanVisionLoop, "get_instance", classmethod(lambda cls: Loop()))
    monkeypatch.setattr(sq, "_what_it_shows", nothing)
    monkeypatch.setattr(sq, "_desktop_notes", nothing)
    return seen


def test_the_vision_model_is_told_the_look_keeps_no_watch(look):
    from backend.vision.screen_question import answer_about_screen

    reply = asyncio.run(answer_about_screen("can you see my screen, watch for this word to finish"))
    assert reply["success"] is True and look["image"] == b"png"
    [prompt] = look["prompts"]
    assert "watch for this word to finish" in prompt          # the question, as asked
    rule = prompt[prompt.index("This is ONE look"):]
    assert "nothing keeps looking" in rule and "Never say you are watching" in rule
    assert "keeps no watch" in rule                            # what to say instead of the promise


def test_the_rule_stands_with_the_desktop_notes_after_it(look, monkeypatch):
    from backend.vision import screen_question as sq

    async def notes() -> str:
        return "Desktop: Terminal is front."
    monkeypatch.setattr(sq, "_desktop_notes", notes)
    asyncio.run(sq.answer_about_screen("what is on my screen"))
    [prompt] = look["prompts"]
    assert prompt.index("This is ONE look") < prompt.index("Desktop: Terminal is front.")
