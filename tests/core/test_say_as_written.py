"""What the user hears first, and when.

2026-11-14 the fast brain's hand-over line ("say") was voiced from the call's
arguments as they arrived (most turns put no text first). 2026-11-16 (Part 5
PR 4) it is not: it says what JARVIS is about to do before the plan's gates
decide it -- "Moving TextEdit to my display", then "Shall I move it?" -- so
it waits for them (``backend.core.action_speech``; tests/core/test_part5_pr4.py).
A reply with text of its own is still voiced as it streams."""
from __future__ import annotations

import asyncio
import json

import pytest

from backend.core import progress_feedback
from backend.core.ouroboros.governance.reasoning_stream import partial_string_argument
from backend.core.speech_segments import BREAK, SentenceSplitter
from tests.core.dw_stub import USAGE, StubDW, chunk, done, say, sleep
from tests.core.test_voice_two_brain import go, on_it, turn, world  # noqa: F401 -- the world fixture

CAL = "what's on my calendar tomorrow"
_FILE_POLICY = progress_feedback.policy                # the policy file's, before any fixture sets a cue


def _slow_delegate(say_text: str, task: str, *, stall: float) -> list:
    """A delegate call whose "say" arrives first and whose task then stalls."""
    head = json.dumps({"say": say_text})[:-1]                     # '{"say": "..."'
    return [chunk({"tool_calls": [{"index": 0, "id": "c1", "type": "function",
                                   "function": {"name": "delegate", "arguments": ""}}]}),
            chunk({"tool_calls": [{"index": 0, "function": {"arguments": head[:9]}}]}),
            chunk({"tool_calls": [{"index": 0, "function": {"arguments": head[9:]}}]}),
            chunk({"tool_calls": [{"index": 0, "function": {"arguments": ', "task": "'}}]}),
            sleep(stall),
            chunk({"tool_calls": [{"index": 0, "function": {"arguments": json.dumps(task)[1:] + "}"}}]}),
            chunk({}, finish="tool_calls", usage=USAGE), done()]


def _written_slowly(world, line):
    """A turn whose hand-over call stalls for 4 s after its "say": what was heard (and what the
    turn's own voice said) well inside the stall, whether the call was still being written, and
    the turn's result."""
    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", _slow_delegate(line, CAL, stall=4.0))
            dw.script("plan", say("You're free all day."))
            task = asyncio.ensure_future(turn(world, dw, CAL))
            loop = asyncio.get_running_loop()

            async def until(condition, within):
                end = loop.time() + within
                while not condition() and loop.time() < end:
                    await asyncio.sleep(0.01)
            await until(lambda: dw.of("turn"), 20.0)           # the fast brain is asked
            await until(lambda: world.said, 2.0)               # well inside the call's 4 s stall
            heard_while_writing = list(world.said), list(world.heard_now)
            still_writing = bool(dw.of("turn")) and not dw.of("turn")[0].finished
            result, voiced = await task
            return heard_while_writing, still_writing, result
    return go(scenario)


@pytest.mark.parametrize("line", ["Checking your calendar.", "On it"])     # with and without punctuation
def test_the_hand_over_line_is_not_said_before_any_gate_has_cleared_it(world, line):
    (heard, cues), still_writing, result = _written_slowly(world, line)
    # Nothing of the MODEL's line while the call is written. A work cue that is
    # set is: a tool call has begun, so there is work (``progress_feedback``).
    assert heard == [on_it()] and cues == [on_it()] and still_writing
    # The planner answered without a step: nothing cleared the line, so it is
    # never said after the fact; the answer is.
    assert line not in world.said
    assert world.said == [on_it(), "You're free all day."] and result["success"] is True


def test_as_the_policy_file_is_no_stock_line_is_said_while_the_call_is_written(world, monkeypatch):
    """The file sets no cue (operator decision 2026-12-28): the first words heard are the answer."""
    monkeypatch.setattr(progress_feedback, "policy", _FILE_POLICY)
    (heard, cues), still_writing, result = _written_slowly(world, "Checking your calendar.")
    assert heard == [] and cues == [] and still_writing
    assert world.said == ["You're free all day."] and result["success"] is True


def test_a_reply_with_text_of_its_own_says_that_not_the_call_line(world):
    from tests.core.dw_stub import call

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"say": "Checking.", "task": CAL}, content="Let me look at that. "))
            dw.script("plan", say("You're free all day."))
            return await turn(world, dw, CAL)
    go(scenario)
    assert world.said[0] == "Let me look at that." and "Checking." not in world.said


def test_the_delegate_schema_asks_for_the_line_first():
    from backend.core.voice_two_brain import delegate_tool

    params = delegate_tool()["function"]["parameters"]
    assert list(params["properties"])[0] == "say" and params["required"][0] == "say"


# -- the pieces -------------------------------------------------------------------------

def test_a_string_argument_decodes_as_it_arrives():
    raw = '{"say": "Opening \\"Notes\\" \\u00e9 now.", "task": "write \\"say\\": x"}'
    seen = [partial_string_argument(raw[:k], "say") for k in range(len(raw) + 1)]
    assert ("Opening \"Notes\" é now.", True) in seen
    assert all(not complete for text, complete in seen[:raw.index('now."') + 4])
    assert partial_string_argument('{"say": "a\\', "say") == ("a", False)          # an escape not yet whole
    assert partial_string_argument('{"say": "a\\u00', "say") == ("a", False)
    assert partial_string_argument('{"task": "x \\"say\\": \\"no\\"", "say": "Yes."}', "say") == ("Yes.", True)
    assert partial_string_argument('{"inner": {"say": "no"}, "say": "top"}', "say") == ("top", True)
    assert partial_string_argument('{"say": 5}', "say") == ("", False)
    assert partial_string_argument("", "say") == ("", False)


def test_a_break_ends_the_sentence_whatever_its_punctuation():
    async def stream():
        for piece in ("On ", "it", BREAK, "Checking the ", "calendar now. ", "Done"):
            yield piece

    async def collect():
        return [s async for s in SentenceSplitter(min_sentence_len=1).split(stream())]
    assert asyncio.run(collect()) == ["On it", "Checking the calendar now.", "Done"]
