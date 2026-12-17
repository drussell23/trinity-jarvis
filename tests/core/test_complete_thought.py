"""A spoken reply ends on a complete thought (backend/core/speech_segments.py).

A model stopped by its token cap, or by the reply's time budget, leaves the
sentence it was writing unfinished -- "And you can also" -- and the end of the
stream used to say it, and record it as said. The stream's last piece now
says why it ended (``Ended``, the model's finish reason); after a cut the
reply closes on its last complete sentence.
"""

from __future__ import annotations

import asyncio
import json
import time
import types

import pytest

from backend.core import command_identity as ci
from backend.core.speech_segments import (
    DEADLINE, Ended, SentenceSplitter, UnfinishedReply, closed, closes, cut_short, voice_while_writing,
)
from tests.core.test_streaming_speech import _collect, _stream, quiet  # noqa: F401 -- fixture

CUT = Ended("length")
DONE = Ended("stop")


# ------------------------------------------------------------ why a stream ended
@pytest.mark.parametrize("reason", ["length", "max_tokens", "content_filter", "pause_turn", "refusal",
                                    "MAX_TOKENS", DEADLINE])
def test_a_cap_a_filter_or_the_time_budget_is_a_cut(reason):
    assert cut_short(reason) and Ended(reason).cut


@pytest.mark.parametrize("reason", ["stop", "end_turn", "stop_sequence", "tool_calls", "tool_use", "", None])
def test_a_model_that_ended_its_answer_was_not_cut(reason):
    assert not cut_short(reason) and not Ended(reason).cut


def test_the_end_is_text_free():
    assert Ended("length") == "" and "".join(["a", Ended("length"), "b"]) == "ab"


@pytest.mark.parametrize("text, ends", [("Done.", True), ("Really?", True), ('He said "yes."', True),
                                        ("(see above.)", True), ("And you can also", False),
                                        ("Here are three ways:", False), ("", False)])
def test_what_closes_a_sentence(text, ends):
    assert closes(text) is ends


# ------------------------------------------------------------ the splitter
def _split(*chunks):
    splitter = SentenceSplitter(10)
    got = asyncio.run(_collect(splitter.split(_stream(*chunks))))
    return got, splitter


def test_a_cut_stream_closes_on_its_last_complete_sentence():
    got, splitter = _split("Restart the router first. ", "And you can also", CUT)
    assert got == ["Restart the router first."]
    assert splitter.withheld == "And you can also" and splitter.ended.reason == "length"


def test_a_stream_that_finished_says_its_last_words_whatever_their_punctuation():
    got, splitter = _split("Restart the router first. ", "That usually fixes it", DONE)
    assert got == ["Restart the router first.", "That usually fixes it"] and splitter.withheld == ""


def test_a_stream_that_says_nothing_of_its_end_is_taken_as_written():
    assert _split("Restart the router first. ", "That usually fixes it")[0] == [
        "Restart the router first.", "That usually fixes it"]


def test_a_cut_on_a_sentence_end_loses_nothing():
    got, splitter = _split("Restart the router first. ", "Then wait a minute.", CUT)
    assert got == ["Restart the router first.", "Then wait a minute."] and splitter.withheld == ""


def test_a_short_complete_sentence_before_the_cut_is_still_said():
    """Shorter than a sentence said on its own, so still in the buffer when the cut came."""
    got, splitter = _split("Ok. And you", CUT)
    assert got == ["Ok."] and splitter.withheld == "And you"


def test_whole_text_closes_at_the_same_place():
    text = "Restart the router first. Then wait. And you can also"
    assert closed(text, CUT) == ("Restart the router first. Then wait.", "And you can also")
    assert closed(text, DONE) == (text, "") and closed(text, None) == (text, "")
    assert closed("And you can also", CUT) == ("", "And you can also")


# ------------------------------------------------------------ voiced while written
def _client(said):
    async def client(text, source):
        said.append(text)
        return True
    return client


def test_the_unfinished_sentence_is_neither_said_nor_recorded(quiet):
    said = []

    async def run():
        with ci.voice_scope(_client(said)), ci.voiced_scope():
            text = await voice_while_writing(_stream("Restart the router first. ", "And you can also", CUT),
                                             source="t")
            return text, ci.voiced_covers(text)
    text, covered = asyncio.run(run())
    assert said == ["Restart the router first."] and text == "Restart the router first." and covered


def test_without_a_client_voice_the_collected_reply_closes_too(quiet):
    async def run():
        with ci.voiced_scope():
            return await voice_while_writing(_stream("One sentence. ", "And you can also", CUT), source="t")
    assert asyncio.run(run()) == "One sentence."


def test_a_revised_reply_closes_too(quiet):
    said = []

    async def run():
        with ci.voice_scope(_client(said)), ci.voiced_scope():
            return await voice_while_writing(_stream("Restart the router first. ", "And you can also", CUT),
                                             source="t", revise=lambda s: s.upper())
    assert asyncio.run(run()) == "RESTART THE ROUTER FIRST." and said == ["RESTART THE ROUTER FIRST."]


@pytest.mark.parametrize("voice", [True, False])
def test_a_reply_cut_before_any_sentence_is_complete_is_unfinished(quiet, voice):
    said = []

    async def run():
        with (ci.voice_scope(_client(said)) if voice else ci.voiced_scope()), ci.voiced_scope():
            await voice_while_writing(_stream("So the first thing you can", CUT), source="t")
    with pytest.raises(UnfinishedReply) as raised:
        asyncio.run(run())
    assert raised.value.reason == "length" and raised.value.withheld == "So the first thing you can"
    assert said == []


def test_a_cut_with_nothing_written_is_not_unfinished(quiet):
    """A turn whose answer is a tool call writes no text; its call is the answer."""
    async def run():
        with ci.voiced_scope():
            return await voice_while_writing(_stream(CUT), source="t")
    assert asyncio.run(run()) == ""


# ------------------------------------------------------------ the time budget
class SlowModel:
    """A model that writes *first*, then nothing for a long time; closed when its reader stops."""

    def __init__(self, first: str) -> None:
        self.first = first
        self.closed = False

    def __aiter__(self):
        return self._pieces()

    async def _pieces(self):
        try:
            yield self.first
            await asyncio.sleep(30)
            yield "And then a lot more"
        finally:
            self.closed = True


def test_past_its_deadline_a_reply_closes_on_what_was_said_and_the_stream_is_closed(quiet):
    said = []
    model = SlowModel("Three meetings tomorrow. The first is")

    async def run():
        with ci.voice_scope(_client(said)), ci.voiced_scope():
            began = time.monotonic()
            text = await voice_while_writing(model.__aiter__(), source="t", deadline=time.monotonic() + 0.3)
            return text, time.monotonic() - began
    text, took = asyncio.run(run())
    assert text == "Three meetings tomorrow." and said == ["Three meetings tomorrow."]
    assert took < 5 and model.closed


def test_a_deadline_that_passes_before_anything_was_written_is_unfinished(quiet):
    async def nothing_yet():
        await asyncio.sleep(30)
        yield "late"

    async def run():
        with ci.voiced_scope():
            await voice_while_writing(nothing_yet(), source="t", deadline=time.monotonic() + 0.2)
    with pytest.raises(UnfinishedReply) as raised:
        asyncio.run(run())
    assert raised.value.reason == DEADLINE


def test_a_reply_written_within_its_deadline_is_untouched(quiet):
    async def run():
        with ci.voiced_scope():
            return await voice_while_writing(_stream("All done.", DONE), source="t",
                                             deadline=time.monotonic() + 30)
    assert asyncio.run(run()) == "All done."


# ------------------------------------------------------------ the turn's record
def test_a_closed_reply_is_on_the_turns_record(monkeypatch, tmp_path, quiet):
    from backend.core import turn_trace as tt
    from tests.core.test_turn_trace import written

    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0.2")
    tt.reset_for_tests()

    async def run():
        async with tt.turn("cmd-cut", text="my wifi keeps dropping"):
            with ci.voiced_scope():
                await voice_while_writing(_stream("Restart the router first. ", "And you can also", CUT),
                                          source="voice_fast_brain")
        return await written(tmp_path / "turn-traces.jsonl")
    (record,) = asyncio.run(run())
    (closure,) = record["closed"]
    assert closure["reason"] == "length" and closure["source"] == "voice_fast_brain"
    assert closure["unsaid_chars"] == len("And you can also") and closure["unsaid_head"] == "And you can also"
    assert "closed short (length), 16 chars unsaid" in tt.summary(record)
    tt.reset_for_tests()


# ------------------------------------------------------------ the streams say why they ended
def _sse(*events, done=True):
    async def lines():
        for event in events:
            yield f"data: {json.dumps(event)}\n".encode()
        if done:
            yield b"data: [DONE]\n"
    return lines()


def test_j_prime_says_its_reply_was_cut():
    from backend.core.prime_client import PrimeClient

    client = PrimeClient.__new__(PrimeClient)
    pieces = asyncio.run(_collect(client._stream_pieces(_sse(
        {"choices": [{"delta": {"content": "And you can"}}]},
        {"choices": [{"delta": {}, "finish_reason": "length"}]}))))
    assert pieces == ["And you can", ""] and pieces[-1].cut


def test_j_prime_closing_without_done_still_says_how_it_ended():
    from backend.core.prime_client import PrimeClient

    client = PrimeClient.__new__(PrimeClient)
    pieces = asyncio.run(_collect(client._stream_pieces(_sse(
        {"choices": [{"delta": {"content": "Done."}, "finish_reason": "stop"}]}, done=False))))
    assert pieces[-1].reason == "stop"


def test_the_cloud_fallback_says_its_reply_was_cut(monkeypatch):
    """The Claude lane's stream (voice_brain_lane.claude_stream, the held
    seam) ends with why it stopped; the router relays it untouched."""
    from backend.core import prime_router as pr, voice_brain_lane

    seen = {}

    async def held_stream(job, messages, *, max_tokens, system=None, **params):
        seen.update(job=job, messages=messages, system=system, params=params)
        for piece in ("Restart the router first. ", "And you can"):
            yield piece
        yield Ended("max_tokens")

    monkeypatch.setattr(voice_brain_lane, "claude_stream", held_stream)
    router = pr.PrimeRouter.__new__(pr.PrimeRouter)
    router._initialized, router._prime_client = True, None
    router._config = pr.PrimeRouterConfig()
    monkeypatch.setattr(pr, "_cloud_lane_allowed", lambda: True)

    async def no_probe(deadline):
        return None
    router._resolve_unknown_prime_status = no_probe
    pieces = asyncio.run(_collect(router.generate_stream(prompt="hi", context=[{"role": "user", "content": "a"}],
                                                         stop=["\n\n"])))
    assert pieces[:-1] == ["Restart the router first. ", "And you can"]
    assert isinstance(pieces[-1], Ended) and pieces[-1].reason == "max_tokens" and pieces[-1].cut
    assert seen["job"] == pr._cloud_job() and seen["params"] == {"stop_sequences": ["\n\n"]}
    assert seen["messages"][-1] == {"role": "user", "content": "hi"} and len(seen["messages"]) == 2


def _router_writing(stream_of, monkeypatch, seen=None):
    """``get_prime_router`` answering with a router whose stream is
    ``stream_of(**kwargs)`` -- under BOTH names the module is imported by
    (``backend.core.prime_router``, and ``core.prime_router``, which the query
    handler tries first and which is a module object of its own): a stand-in
    on one name only lets the other reach a real model."""
    import importlib

    def generate_stream(**kwargs):
        if seen is not None:
            seen.update(kwargs)
        return stream_of(**kwargs)

    async def get_router():
        return types.SimpleNamespace(generate_stream=generate_stream)
    for name in ("backend.core.prime_router", "core.prime_router"):
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        monkeypatch.setattr(module, "get_prime_router", get_router)


def test_the_query_stream_relays_text_and_not_the_streams_end(monkeypatch):
    from backend.api import query_handler as qh

    _router_writing(lambda **_kw: _stream("Mars is cold. ", "Very cold.", DONE), monkeypatch)
    pieces = asyncio.run(_collect(qh.handle_query_stream("how cold is mars")))
    assert pieces == ["Mars is cold. ", "Very cold."]


# ------------------------------------------------------------ the composed reply's budget
def _composer(monkeypatch):
    from backend.api import unified_command_processor as ucp

    composer = ucp.UnifiedCommandProcessor.__new__(ucp.UnifiedCommandProcessor)
    composer._v242_metrics = {"compose_attempts": 0, "compose_successes": 0, "compose_fallback_reason": {}}
    composer._build_compose_payload = lambda **_kw: types.SimpleNamespace(artifacts={"emails": 3},
                                                                          workspace_action="check_email")
    composer._build_compose_system_prompt = lambda: "Compose."
    return composer


def _compose(composer):
    return composer._compose_workspace_response(
        command_text="check my email", artifacts={"emails": 3}, deterministic_fallback="You have 3 emails.",
        ordered_outcomes=[], deadline=None, workspace_action="check_email")


def test_a_composed_reply_past_its_budget_closes_on_what_was_said_not_on_the_plain_summary(monkeypatch, quiet):
    """Cancelled whole, it fell back to the plain summary -- said AFTER the
    composed sentences the user had already heard."""
    monkeypatch.setenv("JARVIS_COMPOSE_MAX_TIMEOUT_SECONDS", "0.4")
    monkeypatch.setenv("JARVIS_COMPOSE_MAX_TOKENS", "321")
    model, seen, said = SlowModel("You have three emails. The first is"), {}, []
    _router_writing(lambda **_kw: model.__aiter__(), monkeypatch, seen)
    composer = _composer(monkeypatch)

    async def run():
        with ci.voice_scope(_client(said)), ci.voiced_scope():
            return await _compose(composer)
    assert asyncio.run(run()) == "You have three emails."
    assert said == ["You have three emails."] and model.closed
    assert seen["max_tokens"] == 321 and composer._v242_metrics["compose_successes"] == 1


def test_a_composed_reply_with_nothing_whole_in_its_budget_falls_back_as_a_timeout(monkeypatch, quiet):
    monkeypatch.setenv("JARVIS_COMPOSE_MAX_TIMEOUT_SECONDS", "0.3")

    async def nothing_yet(**_kw):
        await asyncio.sleep(30)
        yield "late"
    _router_writing(nothing_yet, monkeypatch)
    composer = _composer(monkeypatch)

    async def run():
        with ci.voiced_scope():
            return await _compose(composer)
    assert asyncio.run(run()) is None
    assert composer._v242_metrics["compose_fallback_reason"] == {"timeout": 1}


def test_a_composed_reply_cut_by_its_cap_closes_on_its_last_sentence(monkeypatch, quiet):
    _router_writing(lambda **_kw: _stream("You have three emails. ", "The first one is from", CUT), monkeypatch)
    composer = _composer(monkeypatch)

    async def run():
        with ci.voiced_scope():
            return await _compose(composer)
    assert asyncio.run(run()) == "You have three emails."
