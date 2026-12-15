"""A voice-lane call asked of a Claude model (``backend.core.claude_lane_transport``):
the lane's request translated to Anthropic's Messages API and the answer's
stream translated back into the lane's own events, through the lane's ONE
Anthropic client -- so a Claude model can be a call's second request
(``hedging.secondary``) or be measured beside the lane's own model.

No test here reaches Anthropic: the client is a stand-in that plays back the
SDK's stream events.
"""
from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from backend.core import claude_lane_transport as clt  # noqa: E402
from backend.core import voice_brain_lane as lane  # noqa: E402
from backend.core import paid_prices  # noqa: E402

NS = types.SimpleNamespace


@pytest.fixture(autouse=True)
def _asked_plainly(monkeypatch):
    monkeypatch.setattr(clt, "how_asked", lambda job="": {"effort": "", "thinking": "", "max_tokens": 0})


def text(piece):
    return NS(type="content_block_delta", index=0, delta=NS(type="text_delta", text=piece))


def thinking(piece):
    return NS(type="content_block_delta", index=0, delta=NS(type="thinking_delta", thinking=piece))


def tool_start(index, call_id, name):
    return NS(type="content_block_start", index=index, content_block=NS(type="tool_use", id=call_id, name=name))


def tool_json(index, piece):
    return NS(type="content_block_delta", index=index, delta=NS(type="input_json_delta", partial_json=piece))


def final(stop="end_turn", **usage):
    counted = {"input_tokens": 40, "output_tokens": 9, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0,
               **usage}
    return NS(stop_reason=stop, stop_details=NS(category="cyber"), usage=NS(**counted))


class Client:
    """``client.messages.stream(**request)``: an async context manager whose
    events are *events*, then ``get_final_message()``."""

    def __init__(self, events, ending=None, *, wait=0.0):
        self.requests: List[Dict[str, Any]] = []
        self.entered = self.left = 0
        outer = self

        class Stream:
            async def __aenter__(self):
                outer.entered += 1
                return self

            async def __aexit__(self, *exc):
                outer.left += 1
                return False

            def __aiter__(self):
                async def play():
                    if wait:
                        await asyncio.sleep(wait)
                    for event in events:
                        yield event
                return play()

            async def get_final_message(self):
                return ending or final()

        def stream(**request):
            outer.requests.append(request)
            return Stream()
        self.messages = NS(stream=stream)


def body(**over):
    return {"model": "claude-haiku-5-5", "max_tokens": 300,
            "messages": [{"role": "system", "content": "You are JARVIS."}, {"role": "user", "content": "open notes"}],
            **over}


def asked(client, request=None, **kw):
    async def go():
        transport = clt.ClaudeLaneTransport(client)
        seen = kw.pop("seen", None)
        events = []
        async for event in transport.stream_completion(request or body(), caller_id="fast-turn",
                                                       first_chunk_timeout_s=kw.pop("first", 5.0), **kw):
            if seen is not None:
                seen(event)                                   # as a consumer reads it: when it arrives
            events.append(event)
        return events
    return asyncio.run(go())


TOOL = {"type": "function", "function": {"name": "delegate", "description": "Do it.", "parameters": {
    "type": "object", "properties": {"say": {"type": "string"}, "task": {"type": "string"}}, "required": ["say", "task"]}}}


# ================================================================== the request
def test_the_lanes_request_becomes_a_messages_request():
    request = clt.request_from(body(tools=[TOOL], tool_choice="auto", temperature=0.2, reasoning_effort="none",
                                    service_tier="priority"))
    assert request == {
        "model": "claude-haiku-5-5", "max_tokens": 300,
        "system": [{"type": "text", "text": "You are JARVIS."}],
        "messages": [{"role": "user", "content": [{"type": "text", "text": "open notes"}]}],
        "tools": [{"name": "delegate", "description": "Do it.", "input_schema": TOOL["function"]["parameters"],
                   "eager_input_streaming": True}],
        "tool_choice": {"type": "auto"}}                       # and nothing the other provider's wire takes


def test_the_prompts_cache_points_are_kept_at_the_default_lifetime():
    """``prompt_layout``'s tiers arrive as blocks; each marked one stays a
    cache point. The lifetime is the provider's default: what the ledger
    prices a cache write at."""
    system = [{"type": "text", "text": "core", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
              {"type": "text", "text": "\n\nfacts", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
              {"type": "text", "text": "\n\nIt is now noon."}]
    request = clt.request_from(body(messages=[{"role": "system", "content": system},
                                              {"role": "user", "content": "hello"}]))
    assert request["system"] == [{"type": "text", "text": "core", "cache_control": {"type": "ephemeral"}},
                                 {"type": "text", "text": "\n\nfacts", "cache_control": {"type": "ephemeral"}},
                                 {"type": "text", "text": "\n\nIt is now noon."}]
    assert "".join(b["text"] for b in request["system"]) == "core\n\nfacts\n\nIt is now noon."


def test_an_earlier_turns_calls_and_what_they_returned_are_shown_as_calls_and_results():
    history = [
        {"role": "system", "content": "You are JARVIS."},
        {"role": "user", "content": "open notes and safari"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "turn1-call0", "type": "function", "function": {"name": "open_for_user", "arguments": '{"target_app": "Notes"}'}},
            {"id": "turn1-call1", "type": "function", "function": {"name": "open_for_user", "arguments": "not json"}}]},
        {"role": "tool", "tool_call_id": "turn1-call0", "content": "Notes is open."},
        {"role": "tool", "tool_call_id": "turn1-call1", "content": {"success": True}},
        {"role": "assistant", "content": "Both are open."},
        {"role": "user", "content": "thanks"},
        {"role": "user", "content": "now close them"},
    ]
    messages = clt.request_from(body(messages=history))["messages"]
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant", "user"]
    assert messages[1]["content"] == [
        {"type": "tool_use", "id": "turn1-call0", "name": "open_for_user", "input": {"target_app": "Notes"}},
        {"type": "tool_use", "id": "turn1-call1", "name": "open_for_user", "input": {}}]     # shown, never executed from
    assert messages[2]["content"] == [                        # both results in ONE user turn
        {"type": "tool_result", "tool_use_id": "turn1-call0", "content": "Notes is open."},
        {"type": "tool_result", "tool_use_id": "turn1-call1", "content": '{"success": true}'}]
    assert messages[4]["content"] == [{"type": "text", "text": "thanks"}, {"type": "text", "text": "now close them"}]


def test_an_at_least_one_of_rule_is_said_in_words_where_the_schema_cannot_say_it():
    """Live, 2026-11-23: Anthropic answered 400 "input_schema does not
    support oneOf, allOf, or anyOf at the top level" to a contract's
    ``one_of`` schema. The rule goes into the description, in the schema's
    own names; nested combinators and everything else are left as they are."""
    params = {"type": "object", "additionalProperties": False, "minProperties": 1,
              "properties": {"url": {"type": "string"}, "path": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                             "target_app": {"type": "string"}},
              "anyOf": [{"required": ["url"]}, {"required": ["path"]}, {"required": ["target_app"]}]}
    tool = {"type": "function", "function": {"name": "open_for_user", "description": "Open something.", "parameters": params}}
    [sent] = clt.request_from(body(tools=[tool]))["tools"]
    assert "anyOf" not in sent["input_schema"] and sent["input_schema"]["minProperties"] == 1
    assert sent["input_schema"]["properties"]["path"] == {"anyOf": [{"type": "string"}, {"type": "null"}]}    # nested: kept
    assert sent["description"] == "Open something. Give at least one of: url, path, target_app."
    assert "anyOf" in params                                                    # the lane's own tools are not changed
    plain = {"type": "function", "function": {"name": "t", "description": "Plain."}}
    [sent] = clt.request_from(body(tools=[plain]))["tools"]
    assert sent["input_schema"] == {"type": "object", "properties": {}} and sent["description"] == "Plain."
    exact = {"type": "function", "function": {"name": "t", "description": "", "parameters": {
        "type": "object", "oneOf": [{"required": ["a"]}, {"required": ["b"]}], "allOf": [{"type": "object"}]}}}
    [sent] = clt.request_from(body(tools=[exact]))["tools"]
    assert sent["description"] == "Give exactly one of: a, b." and set(sent["input_schema"]) == {"type"}


def test_a_request_with_no_model_or_nothing_to_answer_is_not_sent():
    with pytest.raises(ValueError):
        clt.request_from(body(model=""))
    with pytest.raises(ValueError):
        clt.request_from(body(messages=[{"role": "system", "content": "only this"}]))
    client = Client([text("x")])
    with pytest.raises(lane.BrainFault) as fault:
        asked(client, body(model=""))
    assert fault.value.kind == "malformed" and client.requests == []


def test_how_the_model_is_asked_is_the_policys_and_what_it_leaves_empty_is_not_sent(monkeypatch):
    plain = clt.request_from(body())
    assert "thinking" not in plain and "extra_body" not in plain and "temperature" not in plain
    monkeypatch.setattr(clt, "how_asked", lambda job="": {"effort": "low", "thinking": "disabled", "max_tokens": 0})
    request = clt.request_from(body())
    assert request["thinking"] == {"type": "disabled"}
    assert request["extra_body"] == {"output_config": {"effort": "low"}}


def test_how_a_job_is_asked_is_its_own_entry_else_its_roles_and_an_unnamed_job_gets_nothing(monkeypatch):
    monkeypatch.undo()
    from backend.core import policy_file
    jobs = {"voice_fast": {"effort": " low ", "thinking": "disabled", "max_tokens": 400},
            "voice_fast:hands": {"effort": "medium", "max_tokens": "1500"}, "broken": "low"}
    monkeypatch.setattr(policy_file, "section", lambda name: {"jobs": jobs} if name == "claude_lane" else {})
    plain = {"model": "", "provider": "", "escalate_to": "", "escalate_after": 0}
    assert clt.how_asked("voice_fast:turn") == {"effort": "low", "thinking": "disabled", "max_tokens": 400, **plain}
    assert clt.how_asked("voice_fast:hands") == {"effort": "medium", "thinking": "", "max_tokens": 1500, **plain}
    nothing = {"effort": "", "thinking": "", "max_tokens": 0, **plain}
    assert clt.how_asked("voice_deep:plan") == nothing and clt.how_asked("") == nothing and clt.how_asked("broken") == nothing

    def unread(name):
        raise OSError("no file")
    monkeypatch.setattr(policy_file, "section", unread)
    assert clt.how_asked("voice_fast:turn") == nothing


def test_the_fast_voice_lane_is_asked_at_low_effort_with_no_thinking_by_the_policy_file(monkeypatch):
    """The operator's decision (2026-11-24), read from the real policy file: a
    model whose default thinks cannot spend that time on a quick turn."""
    monkeypatch.undo()
    asked = clt.how_asked("voice_fast:turn")
    assert asked["effort"] == "low" and asked["thinking"] == "disabled" and asked["max_tokens"] > 0
    request = clt.request_from(body(), "voice_fast:turn")
    assert request["thinking"] == {"type": "disabled"} and request["extra_body"] == {"output_config": {"effort": "low"}}
    assert clt.cache_lifetime_s() == 300.0


def test_how_much_may_be_written_is_the_requests_within_its_jobs_bound_and_never_a_number_written_here(monkeypatch):
    monkeypatch.setattr(clt, "how_asked", lambda job="": {"effort": "", "thinking": "", "max_tokens": 250 if job == "voice_fast:turn" else 0})
    unlimited = {k: v for k, v in body().items() if k != "max_tokens"}
    assert clt.request_from(unlimited, "voice_fast:turn")["max_tokens"] == 250
    assert clt.request_from(body(), "voice_fast:turn")["max_tokens"] == 250        # 300 asked: the job's bound holds
    assert clt.request_from({**body(), "max_tokens": 100}, "voice_fast:turn")["max_tokens"] == 100   # less: its own
    assert clt.request_from(body(), "unbounded:job")["max_tokens"] == 300           # a job with no bound: its own
    with pytest.raises(ValueError):
        clt.request_from(unlimited, "another:job")
    client = Client([text("x")])
    with pytest.raises(lane.BrainFault) as fault:
        asked(client, unlimited)
    assert fault.value.kind == "malformed" and client.requests == []
    assert "1024" not in (REPO / "backend/core/claude_lane_transport.py").read_text(encoding="utf-8")


def test_no_model_is_named_in_the_adapter():
    source = (REPO / "backend/core/claude_lane_transport.py").read_text(encoding="utf-8")
    assert "claude-" not in source.replace("claude-api", "")


# ================================================================== the stream
def test_words_arrive_as_the_lanes_content_events_and_the_end_carries_usage_as_the_lane_prices_it():
    client = Client([NS(type="message_start"), text("Good "), text("morning."), NS(type="text", text="Good morning."),
                     NS(type="message_stop")],
                    final(input_tokens=30, cache_read_input_tokens=3000, cache_creation_input_tokens=640, output_tokens=7))
    events = asked(client)
    assert [e.content for e in events if e.content] == ["Good ", "morning."]          # the SDK's own summary event is not a second copy
    last = events[-1]
    assert last.final and last.finish_reason == "stop" and last.tool_calls == ()
    assert last.usage == {"prompt_tokens": 3670, "completion_tokens": 7, "prompt_tokens_details": {"cached_tokens": 3000},
                          "cache_creation_input_tokens": 640}
    priced = paid_prices.usage_from_openai(last.usage)
    assert (priced.input, priced.cache_read, priced.cache_write, priced.output) == (30, 3000, (("5m", 640),), 7)
    assert client.entered == client.left == 1 and client.requests[0]["model"] == "claude-haiku-5-5"


def test_a_tool_call_is_streamed_as_it_is_written_so_what_the_user_hears_can_be_said_early():
    client = Client([tool_start(1, "toolu_1", "delegate"), tool_json(1, '{"say": "Checking your cal'),
                     tool_json(1, 'endar.", "task": "check my calendar"}'), NS(type="input_json", partial_json="x")],
                    final("tool_use"))
    heard = []
    events = asked(client, body(tools=[TOOL]),
                   seen=lambda e: e.tool_call_fragment and heard.append(e.partial_calls[0].partial_string("say")))
    fragments = [e for e in events if e.tool_call_fragment]
    assert len(fragments) == 3 and all(lane.substantive(e) for e in fragments)
    # The call is the assembler's own object, growing: read when each event arrives.
    assert heard == [("", False), ("Checking your cal", False), ("Checking your calendar.", True)]
    assert fragments[0].partial_calls[0].name == "delegate"
    last = events[-1]
    assert last.final and last.finish_reason == "tool_calls"
    [call] = last.tool_calls
    assert (call.call_id, call.name) == ("toolu_1", "delegate")
    assert call.parsed_arguments() == {"say": "Checking your calendar.", "task": "check my calendar"}


def test_several_calls_keep_their_order_and_a_call_cut_short_is_not_guessed_at():
    client = Client([tool_start(0, "a", "open_for_user"), tool_start(1, "b", "open_for_user"),
                     tool_json(1, '{"target_app": "Safari"}'), tool_json(0, '{"target_app": "No')], final("max_tokens"))
    last = asked(client, body(tools=[TOOL]))[-1]
    assert [c.call_id for c in last.tool_calls] == ["a", "b"] and last.finish_reason == "length"
    assert last.tool_calls[1].parsed_arguments() == {"target_app": "Safari"}
    with pytest.raises(ValueError):
        last.tool_calls[0].parsed_arguments()                 # the consumer's strict parse: never run


def test_thinking_is_its_own_kind_of_event_and_is_not_an_answer_beginning():
    events = asked(Client([thinking("Let me see."), text("Yes.")]))
    assert events[0].reasoning == "Let me see." and not lane.substantive(events[0])
    assert events[1].content == "Yes." and lane.substantive(events[1])


class Timed(Client):
    """Events with a wait before each: ``[(seconds, event), ...]``."""

    def __init__(self, timed, ending=None):
        super().__init__([], ending)
        outer, real = self, self.messages.stream

        def stream(**request):
            made = real(**request)

            def play_all(_self=None):
                async def play():
                    for wait, event in timed:
                        if wait:
                            await asyncio.sleep(wait)
                        yield event
                return play()
            type(made).__aiter__ = play_all
            return made
        self.messages = NS(stream=stream)


START = NS(type="message_start", message=NS(usage=NS(input_tokens=30, output_tokens=1, cache_read_input_tokens=3000,
                                                     cache_creation_input_tokens=640)))


def test_an_opening_frame_is_not_the_answer_beginning():
    """The first-chunk budget runs until words or a tool call arrive -- an
    opening frame that carries neither does not stop it (it did: the stream
    was then waited on with no limit at all)."""
    client = Timed([(0.0, START), (0.6, text("late"))])
    with pytest.raises(lane.BrainFault) as fault:
        asked(client, first=0.1)
    assert fault.value.kind == "stall" and "no answer begun" in fault.value.detail and client.left == 1
    on_time = asked(Timed([(0.0, START), (0.02, text("in time"))]), first=2.0)
    assert [e.content for e in on_time if e.content] == ["in time"]


def test_a_tool_call_starting_is_the_answer_beginning():
    slow_args = [(0.0, START), (0.0, tool_start(0, "toolu_1", "delegate")), (0.3, tool_json(0, '{"say": "On it.", "task": "x"}'))]
    done = asked(Timed(slow_args, final("tool_use")), body(tools=[TOOL]), first=0.1, inter_chunk_timeout_s=2.0)
    assert done[-1].tool_calls[0].parsed_arguments() == {"say": "On it.", "task": "x"}


def test_the_stream_is_asked_the_way_the_policy_asks_its_job(monkeypatch):
    monkeypatch.setattr(clt, "how_asked", lambda job="": {"effort": "low" if job == "voice_fast:turn" else "", "thinking": "",
                                                          "max_tokens": 0})
    client = Client([text("x")])
    asked(client, job="voice_fast:turn")
    asked(client, job="voice_deep:plan")
    asked(client)
    assert [r.get("extra_body") for r in client.requests] == [{"output_config": {"effort": "low"}}, None, None]


def test_a_cache_lifetime_nobody_could_read_is_none_at_all(monkeypatch):
    from backend.core import policy_file

    def unread(name):
        raise OSError("no file")
    monkeypatch.setattr(policy_file, "section", unread)
    assert clt.cache_lifetime_s() == 0.0                       # nothing is then ever marked for that cache
    monkeypatch.setattr(policy_file, "section", lambda name: {"cache_lifetime_s": "not a number"})
    assert clt.cache_lifetime_s() == 0.0


def test_once_the_answer_has_begun_every_event_is_held_to_the_gap_allowed_between_two():
    client = Timed([(0.0, text("a")), (0.6, text("b"))])
    with pytest.raises(lane.BrainFault) as fault:
        asked(client, first=5.0, inter_chunk_timeout_s=0.1)
    assert fault.value.kind == "stall" and "nothing more" in fault.value.detail
    slow_but_alive = asked(Timed([(0.0, text("a")), (0.15, text("b"))]), first=0.05, inter_chunk_timeout_s=1.0)
    assert [e.content for e in slow_but_alive if e.content] == ["a", "b"]         # past the FIRST budget: that one is spent


def test_with_no_gap_given_the_lanes_own_is_used(monkeypatch):
    from backend.core.ouroboros.governance import stream_rupture
    monkeypatch.setattr(stream_rupture, "stream_inter_chunk_timeout_s", lambda: 0.1)
    with pytest.raises(lane.BrainFault) as fault:
        asked(Timed([(0.0, text("a")), (0.6, text("b"))]), first=5.0)
    assert fault.value.kind == "stall"


def test_thinking_is_bounded_by_its_own_budget_and_not_by_the_first_chunks():
    thinks = [(0.0, START), (0.0, thinking("hm")), (0.15, thinking("hmm")), (0.15, text("Yes."))]
    done = asked(Timed(thinks), first=0.1, think_budget_s=2.0, inter_chunk_timeout_s=1.0)
    assert [e.content for e in done if e.content] == ["Yes."]                    # it was thinking: the first-chunk budget does not cut it
    with pytest.raises(lane.BrainFault) as fault:
        asked(Timed(thinks), first=5.0, think_budget_s=0.2, inter_chunk_timeout_s=1.0)
    assert fault.value.kind == "stall" and "thinking with no answer" in fault.value.detail
    unbounded = asked(Timed(thinks), first=0.1, think_budget_s=None, inter_chunk_timeout_s=1.0)
    assert unbounded[-1].final


def test_what_the_request_cost_is_reported_as_soon_as_it_is_known():
    """The prompt's exact counts arrive with the stream's first frame, what
    was written with each count the provider sends: a request cut short is
    settled on them. Neither is an answer beginning."""
    grown = NS(type="message_delta", usage=NS(output_tokens=12))
    events = asked(Timed([(0.0, START), (0.0, text("Good ")), (0.0, grown), (0.0, text("morning."))],
                         final(input_tokens=30, cache_read_input_tokens=3000, cache_creation_input_tokens=640,
                               output_tokens=14)))
    counted = [e for e in events if e.usage and not e.final]
    assert not any(lane.substantive(e) for e in counted)
    assert counted[0].usage == {"prompt_tokens": 3670, "completion_tokens": 1, "prompt_tokens_details": {"cached_tokens": 3000},
                                "cache_creation_input_tokens": 640}
    assert counted[1].usage["completion_tokens"] == 12 and counted[1].usage["prompt_tokens"] == 3670
    assert events[-1].usage["completion_tokens"] == 14 and events[-1].usage["prompt_tokens"] == 3670
    assert events.index(counted[0]) < next(i for i, e in enumerate(events) if e.content)


def test_a_count_that_adds_nothing_is_not_an_event_and_a_stream_with_none_ends_with_none():
    same = NS(type="message_delta", usage=NS(output_tokens=1))
    events = asked(Timed([(0.0, START), (0.0, same), (0.0, text("x"))], NS(stop_reason="end_turn", usage=None)))
    assert len([e for e in events if e.usage and not e.final]) == 1
    assert events[-1].usage["prompt_tokens"] == 3670                               # what was known is still the end's
    assert asked(Timed([(0.0, text("x"))], NS(stop_reason="end_turn", usage=None)))[-1].usage is None


def test_the_credentials_scope_is_entered_for_the_request():
    entered = []

    class Scope:
        def __enter__(self):
            entered.append("in")

        def __exit__(self, *exc):
            entered.append("out")
            return False
    asked(Client([text("x")]), spend_scope=Scope)
    assert entered == ["in", "out"]


# ================================================================== its errors are the lane's faults
def _status_error(status, message="nope", body=None):
    import anthropic
    import httpx

    response = httpx.Response(status, request=httpx.Request("POST", "https://api.anthropic.com/v1/messages"))
    kinds = {429: anthropic.RateLimitError, 401: anthropic.AuthenticationError, 404: anthropic.NotFoundError,
             400: anthropic.BadRequestError}
    return kinds.get(status, anthropic.APIStatusError)(message, response=response, body=body)


@pytest.mark.parametrize("status, kind", [(429, "rate_limited"), (529, "server"), (500, "server"), (503, "server"),
                                          (401, "auth"), (404, "model_missing"), (402, "economic")])
def test_an_answer_with_an_http_status_is_the_same_fault_whichever_provider_gave_it(status, kind):
    from backend.core.ouroboros.governance.doubleword_provider import DoublewordInfraError

    fault = clt.fault_of(_status_error(status), "fast-turn")
    assert fault.kind == kind and fault.status == status and fault.detail.startswith("fast-turn: ")
    theirs = DoublewordInfraError(f"status {status}")
    theirs.status_code = min(status, 503) if status == 529 else status
    assert lane.classify(theirs).kind == kind                                    # the lane's own provider: the same kind


def test_a_refusal_for_funds_is_economic_whatever_its_status():
    low = _status_error(400, "Your credit balance is too low to access the Anthropic API.",
                        {"type": "error", "error": {"type": "invalid_request_error",
                                                    "message": "Your credit balance is too low to access the Anthropic API."}})
    assert clt.fault_of(low).kind == "economic"
    assert clt.fault_of(_status_error(400, "messages: roles must alternate")).kind != "economic"


def test_a_request_never_answered_has_stalled_and_one_never_delivered_is_unreachable():
    import anthropic
    import httpx

    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    assert clt.fault_of(anthropic.APITimeoutError(request=request)).kind == "stall"
    assert clt.fault_of(anthropic.APIConnectionError(request=request)).kind == "unreachable"
    assert clt.fault_of(asyncio.TimeoutError()).kind == "stall"
    assert clt.fault_of(RuntimeError("something else")).kind == "unreachable"
    mine = lane.BrainFault("malformed", "x")
    assert clt.fault_of(mine) is mine


@pytest.mark.parametrize("status, kind", [(429, "rate_limited"), (529, "server")])
def test_an_sdk_error_raised_by_the_stream_reaches_the_lane_as_its_fault(status, kind):
    class Failing(Client):
        def __init__(self, at_open):
            super().__init__([text("partial")])
            real = self.messages.stream

            def stream(**request):
                if at_open:
                    raise _status_error(status)
                made = real(**request)

                def play(_self=None):
                    async def events():
                        yield text("partial")
                        raise _status_error(status)
                    return events()
                type(made).__aiter__ = play
                return made
            self.messages = NS(stream=stream)
    for at_open in (True, False):
        with pytest.raises(lane.BrainFault) as fault:
            asked(Failing(at_open))
        assert fault.value.kind == kind and fault.value.status == status


def test_a_stop_is_never_turned_into_a_fault():
    class Stopped(Client):
        def __init__(self):
            super().__init__([])

            def stream(**request):
                raise asyncio.CancelledError()
            self.messages = NS(stream=stream)
    with pytest.raises(asyncio.CancelledError):
        asked(Stopped())


def test_a_refusal_is_a_fault_of_the_request_not_an_answer():
    with pytest.raises(lane.BrainFault) as fault:
        asked(Client([], final("refusal")))
    assert fault.value.kind == "server" and "declined (cyber)" in fault.value.detail


def test_a_stop_reason_the_lane_has_no_name_for_is_passed_on_as_it_is():
    assert asked(Client([text("x")], final("model_context_window_exceeded")))[-1].finish_reason == "model_context_window_exceeded"
    assert asked(Client([text("x")], final("pause_turn")))[-1].finish_reason == "stop"


# ================================================================== the lane finds it
def test_the_lane_loads_the_adapter_the_first_time_a_call_is_to_be_made_to_the_provider(monkeypatch):
    monkeypatch.setattr(lane, "_TRANSPORTS", {})
    decision = lane.LaneDecision(True, "test")
    found = lane._transport("claude", decision)
    assert isinstance(found, clt.ClaudeLaneTransport) and lane._TRANSPORTS["claude"] is clt.transport
    assert lane.cache_lifetime_s("claude") == clt.cache_lifetime_s() and lane.cache_lifetime_s(lane.LANE) is None
    assert lane.cache_lifetime_s("elsewhere") is None
    assert lane._transport("elsewhere", decision) is None
    mine = object()
    lane.stream_transport("claude", lambda d: mine)                        # a registered one is used as it is
    assert lane._transport("claude", decision) is mine


def test_an_adapter_that_cannot_be_loaded_leaves_the_call_unhedged_to_it(monkeypatch):
    monkeypatch.setattr(lane, "_TRANSPORTS", {})
    monkeypatch.setattr(lane, "_ADAPTERS", {"claude": "backend.core.no_such_adapter"})
    assert lane._transport("claude", lane.LaneDecision(True, "test")) is None
    assert lane._TRANSPORTS == {}


def test_the_adapter_speaks_through_the_lanes_one_client(monkeypatch):
    made = []

    def one_client():
        made.append(Client([text("hello")]))
        return made[-1]
    monkeypatch.setattr(lane, "claude_client", one_client)
    transport = clt.transport(lane.LaneDecision(True, "test"))

    async def twice():
        for _ in range(2):
            [e async for e in transport.stream_completion(body(), caller_id="x", first_chunk_timeout_s=5)]
    asyncio.run(twice())
    assert len(made) == 1 and len(made[0].requests) == 2
    source = (REPO / "backend/core/claude_lane_transport.py").read_text(encoding="utf-8")
    assert "AsyncAnthropic" not in source and "httpx" not in source and "aiohttp" not in source


# -- pictures: sent as Claude image blocks by the policy's rules, never dropped unsaid ---------------

import base64  # noqa: E402

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 64).decode()
JPEG = base64.b64encode(b"\xff\xd8\xff\xe0" + b"\x00" * 64).decode()


def asking_about(*parts):
    return body(messages=[{"role": "system", "content": "You are JARVIS."},
                          {"role": "user", "content": [{"type": "text", "text": "what is on screen?"}, *parts]}])


def image_url(mime, data):
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{data}"}}


def test_a_screenshot_reaches_claude_as_an_image_block_beside_the_question():
    """2026-12-13: every screenshot asked of Claude through this lane was dropped; Claude answered blind."""
    sent = clt.request_from(asking_about(image_url("image/png", PNG)))["messages"][0]["content"]
    assert sent == [{"type": "text", "text": "what is on screen?"},
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": PNG}}]


def test_a_claude_shaped_picture_is_sent_as_it_is():
    block = {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": JPEG}}
    assert clt.request_from(asking_about(block))["messages"][0]["content"][1] == block


@pytest.mark.parametrize("part, why", [
    (image_url("image/png", JPEG), "bytes"),                              # says png, is jpeg
    (image_url("image/gif", PNG), "not sent"),                            # a type the policy does not send claude
    (image_url("image/png", "%%%not-base64%%%"), "base64"),
    ({"type": "image_url", "image_url": {"url": "https://example.invalid/a.png"}}, "not carried"),
    ({"type": "image", "source": {"type": "url", "url": "https://example.invalid/a.png"}}, "not carried"),
    ({"type": "input_audio", "input_audio": {"data": "AAAA"}}, "input_audio"),
])
def test_a_part_that_may_not_go_refuses_the_request_instead_of_vanishing(part, why):
    with pytest.raises(ValueError) as refused:
        clt.request_from(asking_about(part))
    assert why in str(refused.value)


def test_a_picture_in_a_system_or_assistant_turn_is_refused():
    picture = [image_url("image/png", PNG)]
    for turns in ([{"role": "system", "content": picture}, {"role": "user", "content": "hi"}],
                  [{"role": "user", "content": "hi"}, {"role": "assistant", "content": picture},
                   {"role": "user", "content": "and?"}]):
        with pytest.raises(ValueError):
            clt.request_from(body(messages=turns))


def test_the_requests_pictures_together_keep_the_policys_bound(monkeypatch):
    from backend.core.ouroboros.governance import attachment_admission as aa
    real = aa.send_rules("claude")
    monkeypatch.setattr(aa, "send_rules", lambda provider: aa.SendRules(
        real.provider, real.types, len(PNG) + 1, real.max_file_bytes, real.policy))
    clt.request_from(asking_about(image_url("image/png", PNG)))                   # one fits
    with pytest.raises(ValueError, match="bound"):
        clt.request_from(asking_about(image_url("image/png", PNG), image_url("image/png", PNG)))


def test_a_malformed_picture_through_the_stream_is_a_malformed_fault_not_a_blind_answer():
    client = Client([text("x")])
    with pytest.raises(lane.BrainFault) as fault:
        asked(client, asking_about(image_url("image/gif", PNG)))
    assert fault.value.kind == "malformed" and client.requests == []
