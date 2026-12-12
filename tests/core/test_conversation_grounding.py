"""JARVIS never hands the user's own words back to them as an answer.

The operator's conversational spec (2026-11-17, rule 3), from graded
voice-to-voice transcripts: asked for "an example" after explaining
something, an assistant answered with the user's own sentence from a turn
before. The user's earlier statements are now tagged as theirs in the turn's
notes, and a sentence that only repeats one is not said.
"""
from __future__ import annotations

import asyncio
from typing import List

import pytest

from backend.core import command_identity as ci
from backend.core import conversation_grounding as cg
from backend.core.speech_segments import voice_while_writing
from tests.core.test_voice_two_brain import _pinned_marks, world  # noqa: F401 -- fixtures for the whole turns

SAID_BEFORE = "we use autonomous systems in our AI infrastructure for real-time debugging of the agents"
CONVERSATION = [
    {"role": "user", "content": SAID_BEFORE},
    {"role": "assistant", "content": "That sounds like a solid setup."},
    {"role": "user", "content": "yes"},
    {"role": "user", "content": "can you give me an example of where that helps"},
]


# -- tagged ---------------------------------------------------------------------------------------

def test_the_users_earlier_statements_are_the_claims_newest_first_and_not_the_request():
    claims = cg.user_claims(CONVERSATION, current="can you give me an example of where that helps")
    assert claims == [SAID_BEFORE]                 # "yes" too short; the request being answered is not a claim
    more = [{"role": "user", "content": f"statement number {i} about the build system here"} for i in range(9)]
    assert cg.user_claims(more)[0].endswith("8 about the build system here") and len(cg.user_claims(more)) == 6


def test_the_number_kept_and_the_shortest_claim_are_settings(monkeypatch):
    monkeypatch.setenv("JARVIS_GROUNDING_CLAIMS", "1")
    monkeypatch.setenv("JARVIS_GROUNDING_MIN_WORDS", "1")
    assert cg.user_claims(CONVERSATION) == ["can you give me an example of where that helps"]


def test_the_note_marks_them_as_the_users_and_states_the_rule():
    note = cg.grounding_note([SAID_BEFORE])
    assert SAID_BEFORE in note and "THEIR words" in note and "have NOT already said" in note
    assert cg.grounding_note([]) == ""


# -- an echo --------------------------------------------------------------------------------------

def test_a_sentence_that_only_repeats_the_user_is_an_echo():
    echo = "You use autonomous systems in your AI infrastructure for real-time debugging of the agents."
    assert cg.echo_of(echo, [SAID_BEFORE]) == SAID_BEFORE


@pytest.mark.parametrize("sentence", [
    "For example, a canary agent can roll back a bad deploy before anyone is paged.",   # new
    "Sure, here is one.",                                                                 # too short to judge
    "For real-time debugging.",                                       # all theirs, but too short to call an echo
    "It is the kind of thing that helps a lot of teams in the end.",                    # shares only small words
    "Autonomous systems help when a regression slips past review.",                     # one pair in common
])
def test_new_content_is_not_an_echo(sentence):
    assert cg.echo_of(sentence, [SAID_BEFORE]) is None


def test_the_echo_bar_is_a_setting(monkeypatch):
    partial = "Autonomous systems in our AI infrastructure help, and so do canaries and rollbacks."
    assert cg.echo_of(partial, [SAID_BEFORE]) is None
    monkeypatch.setenv("JARVIS_GROUNDING_ECHO_SHARE", "0.3")
    assert cg.echo_of(partial, [SAID_BEFORE]) == SAID_BEFORE


# -- enforced where it is spoken --------------------------------------------------------------------

async def _stream(*chunks):
    for chunk in chunks:
        await asyncio.sleep(0)
        yield chunk


@pytest.fixture
def quiet(monkeypatch):
    from backend.core.supervisor import unified_voice_orchestrator as uvo
    monkeypatch.setattr(uvo, "_voice_muted", lambda: False)
    uvo._global_speech_fingerprints.clear()


def test_the_echo_is_not_said_nor_recorded_and_the_new_sentence_is(quiet):
    said: List[str] = []
    guard = cg.EchoGuard([SAID_BEFORE])

    async def client(text, source):
        said.append(text)
        return True

    async def run():
        with ci.voice_scope(client), ci.voiced_scope():
            return await voice_while_writing(_stream(
                "You use autonomous systems in your AI infrastructure for real-time debugging of the agents. ",
                "For example, a canary agent can roll back a bad deploy before anyone is paged."),
                source="command_reply", revise=guard.revise)
    text = asyncio.run(run())
    assert said == ["For example, a canary agent can roll back a bad deploy before anyone is paged."]
    assert text == said[0] and "autonomous systems in your" not in text
    assert [why for _, why in guard.withheld] == [f"only repeats the user: {SAID_BEFORE}"]


def test_without_a_client_voice_the_echo_is_dropped_from_the_text_too():
    guard = cg.EchoGuard([SAID_BEFORE])

    async def run():
        return await voice_while_writing(_stream(
            "You use autonomous systems in your AI infrastructure for real-time debugging of the agents. ",
            "For example, a canary agent can roll back a bad deploy before anyone is paged."),
            source="command_reply", revise=guard.revise)
    assert asyncio.run(run()) == "For example, a canary agent can roll back a bad deploy before anyone is paged."


def test_with_no_guard_everything_written_is_said_as_before(quiet):
    said: List[str] = []

    async def client(text, source):
        said.append(text)
        return True

    async def run():
        with ci.voice_scope(client), ci.voiced_scope():
            return await voice_while_writing(_stream("One thing here. ", "Another thing there."), source="x")
    assert asyncio.run(run()) == "One thing here. Another thing there." and len(said) == 2


def test_a_guard_that_cannot_judge_lets_the_sentence_be_said(monkeypatch):
    guard = cg.EchoGuard([SAID_BEFORE])
    monkeypatch.setattr(cg, "echo_of", lambda *a: (_ for _ in ()).throw(RuntimeError("broken")))
    said = "anything at all here to say"
    assert asyncio.run(guard.revise(said)) == said and guard.withheld == []


# -- the user asked for their own words -------------------------------------------------------------

class _Judge:
    """The audit's brain, scripted: answers ``asks_for_own_words``; counts calls."""

    def __init__(self, asks: bool, quote: str = "") -> None:
        self.asks, self.quote, self.calls = asks, quote, 0

    async def __call__(self, messages, tools):
        import types
        self.calls += 1
        args = {"asks": self.asks, "quote": self.quote}
        call = types.SimpleNamespace(name=tools[0]["function"]["name"], parsed_arguments=lambda: args)
        return types.SimpleNamespace(tool_calls=[call])


PROJECT = "my test project is called ghost five and it runs every night"


def test_a_question_about_what_they_told_jarvis_gets_their_words_back_without_a_judge():
    judge = _Judge(asks=False)
    guard = cg.EchoGuard([PROJECT], "what is my test project called", judge=judge)
    answer = "Your test project is called Ghost Five and it runs every night."
    assert asyncio.run(guard.revise(answer)) == answer and judge.calls == 0     # the request points at it


def test_what_did_i_just_say_is_judged_once_and_answered_with_their_words():
    judge = _Judge(asks=True, quote="what did I just say")
    guard = cg.EchoGuard([SAID_BEFORE], "what did I just say", judge=judge)
    first = "You said you use autonomous systems in your AI infrastructure for real-time debugging of the agents."
    second = "You use autonomous systems in your AI infrastructure for real-time debugging of the agents."

    async def go():
        return [await guard.revise(first), await guard.revise(second)]
    assert asyncio.run(go()) == [first, second] and judge.calls == 1 and guard.withheld == []


def test_a_request_sharing_one_word_pair_does_not_point_at_a_claim():
    guard = cg.EchoGuard([SAID_BEFORE], "give me an example for the agents", judge=_Judge(asks=False))
    assert guard.claims == [SAID_BEFORE]                          # "the agents" alone is not a reference
    assert asyncio.run(guard.revise(ECHO)) is None


def test_a_recall_claimed_without_the_users_own_quote_is_not_a_recall():
    judge = _Judge(asks=True, quote="tell me what I said")                     # not in the request
    guard = cg.EchoGuard([SAID_BEFORE], "give me an example", judge=judge)
    echo = "You use autonomous systems in your AI infrastructure for real-time debugging of the agents."
    assert asyncio.run(guard.revise(echo)) is None


# -- a sentence that leaned on the one not said ------------------------------------------------------

ECHO = "You use autonomous systems in your AI infrastructure for real-time debugging of the agents."


@pytest.mark.parametrize("after,said", [
    ("So, a canary agent can roll back a bad deploy.", "A canary agent can roll back a bad deploy."),
    ("And also a canary agent can roll back a bad deploy.", "A canary agent can roll back a bad deploy."),
    ("That's why rollbacks are fast.", None),                      # refers to what was not said
    ("And also it keeps rollbacks fast.", None),                    # a reference after a connective
    ("A canary agent can roll back a bad deploy.", "A canary agent can roll back a bad deploy."),
])
def test_the_next_sentence_is_said_cleanly_or_not_at_all(after, said):
    guard = cg.EchoGuard([SAID_BEFORE], "give me an example", judge=_Judge(asks=False))

    async def go():
        return [await guard.revise(ECHO), await guard.revise(after)]
    assert asyncio.run(go()) == [None, said]


def test_once_a_sentence_is_said_the_next_is_not_read_for_an_opener():
    guard = cg.EchoGuard([SAID_BEFORE], "give me an example", judge=_Judge(asks=False))
    new = "A canary agent can roll back a bad deploy."

    async def go():
        return [await guard.revise(ECHO), await guard.revise(new), await guard.revise("So that is one way.")]
    assert asyncio.run(go()) == [None, new, "So that is one way."]


def test_only_the_sentence_right_after_a_withheld_one_is_read_for_its_opener():
    guard = cg.EchoGuard([SAID_BEFORE], "give me an example", judge=_Judge(asks=False))
    plain = "Canaries help a lot here."

    async def go():
        return [await guard.revise(plain), await guard.revise("So that is one way to do it.")]
    assert asyncio.run(go()) == [plain, "So that is one way to do it."]       # nothing was withheld before it


def test_without_the_openers_file_a_sentence_after_an_echo_is_judged_on_its_own(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_DISCOURSE_OPENERS_PATH", str(tmp_path / "absent.json"))
    guard = cg.EchoGuard([SAID_BEFORE], "give me an example", judge=_Judge(asks=False))

    async def go():
        return [await guard.revise(ECHO), await guard.revise("So, a canary agent helps.")]
    assert asyncio.run(go()) == [None, "So, a canary agent helps."]


# -- a whole turn through the two brains -----------------------------------------------------------

def test_a_turn_shows_the_fast_brain_the_users_words_as_theirs_and_withholds_an_echo(world):
    from tests.core.dw_stub import StubDW, say
    from tests.core.test_voice_two_brain import go, turn

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("You use autonomous systems in your AI infrastructure for real-time debugging of "
                                  "the agents. For example, a canary agent can roll back a bad deploy before "
                                  "anyone is paged."))
            with ci.conversation_scope(CONVERSATION[:3]):
                result, voiced = await turn(world, dw, "can you give me an example of where that helps")
            return result, voiced, dw.of("turn")
    result, voiced, turns = go(scenario)
    system = turns[0].body["messages"][0]["content"]
    # A string, or -- once an earlier turn has sent the same prompt and it is
    # marked stable for DoubleWord's cache -- a list of text blocks.
    if isinstance(system, list):
        system = "".join(block.get("text", "") for block in system)
    assert "THEIR words" in system and SAID_BEFORE in system
    assert world.said == ["For example, a canary agent can roll back a bad deploy before anyone is paged."]
    assert "autonomous systems in your" not in result["response"]


def test_a_reply_that_is_all_echo_says_plainly_there_is_nothing_new(world):
    from backend.core import voice_two_brain as tb
    from tests.core.dw_stub import StubDW, say
    from tests.core.test_voice_two_brain import go, turn

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("You use autonomous systems in your AI infrastructure for real-time debugging of "
                                  "the agents."))
            with ci.conversation_scope(CONVERSATION[:3]):
                return await turn(world, dw, "can you give me an example of where that helps")
    result, voiced = go(scenario)
    assert world.said == [tb._NOTHING_NEW] and result["response"] == tb._NOTHING_NEW
