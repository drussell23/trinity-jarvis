"""command_answer: the words a command is answered with, lane by lane from the
policy, never an action.

Situational context reaches the model as grounding in the system turn, never
as the user's words: merged into the user turn ("[Context: User focus:
deep_work]\\n<query>"), the model answered the label itself ("since you
mentioned deep_work...").
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from backend.core import command_answer as ca
from backend.core import policy_file
from backend.core.prime_router import DEFAULT_SYSTEM


@pytest.fixture
def section(monkeypatch):
    """The policy's command_answer section, as the test sets it."""
    holder = {"value": {"lanes": ["prime_router", "doubleword"], "max_tokens": 512}}

    def read(name):
        assert name == "command_answer"
        if isinstance(holder["value"], Exception):
            raise holder["value"]
        return holder["value"]

    monkeypatch.setattr(policy_file, "section", read)
    return holder


@pytest.fixture
def lanes(monkeypatch):
    """Each lane replaced by a double that records its call and returns or
    raises what the test says."""
    calls = []
    outcome = {}

    def make(name):
        async def lane(text, system, max_tokens, deadline):
            calls.append((name, text, system, max_tokens, deadline))
            result = outcome.get(name, ca.Answer(f"{name} says", name))
            if isinstance(result, BaseException):
                raise result
            return result
        return lane

    monkeypatch.setattr(ca, "LANES", {"prime_router": make("prime_router"), "doubleword": make("doubleword")})
    return SimpleNamespace(calls=calls, outcome=outcome)


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# policy
# ---------------------------------------------------------------------------

def test_the_policy_names_the_lanes_in_order_and_the_ceiling(section):
    section["value"] = {"lanes": ["doubleword", "prime_router"], "max_tokens": 7}
    assert ca.policy() == (("doubleword", "prime_router"), 7)


def test_the_shipped_policy_asks_jprime_or_claude_first_then_doubleword():
    policy_file.refresh()
    assert ca.policy() == (("prime_router", "doubleword"), 512)


@pytest.mark.parametrize("value", [
    {"max_tokens": 5},
    {"lanes": [], "max_tokens": 5},
    {"lanes": "prime_router", "max_tokens": 5},
    {"lanes": ["prime_router", "claude"], "max_tokens": 5},
    {"lanes": ["prime_router"]},
    {"lanes": ["prime_router"], "max_tokens": 0},
    {"lanes": ["prime_router"], "max_tokens": True},
    {"lanes": ["prime_router"], "max_tokens": "512"},
    ["prime_router"],
])
def test_a_malformed_section_is_refused(section, value):
    section["value"] = value
    with pytest.raises(ca.PolicyUnreadable):
        ca.policy()


def test_the_smallest_ceiling_is_one(section):
    section["value"] = {"lanes": ["doubleword"], "max_tokens": 1}
    assert ca.policy() == (("doubleword",), 1)


def test_an_unreadable_file_is_refused_with_its_reason(section):
    section["value"] = OSError("gone")
    with pytest.raises(ca.PolicyUnreadable, match="gone"):
        ca.policy()


# ---------------------------------------------------------------------------
# grounding
# ---------------------------------------------------------------------------

def test_no_context_is_no_grounding():
    assert ca.grounding_note(None) == ""
    assert ca.grounding_note({}) == ""
    assert ca.grounding_note({"source": "voice", "has_audio": True, "capability_index": "x"}) == ""


def test_every_known_fact_is_a_line_in_order():
    note = ca.grounding_note({
        "active_app": "Code", "speaker": "Derek",
        "recent_history": [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "hello"}],
        "screen_state": {"focused_app": "Code", "focused_window": "main.py", "active_space": 2},
        "user_focus": "deep_work", "proactive_space": "coding",
    })
    assert note == (
        "Background about the user's situation. Use it when the request depends on it; "
        "never comment on it otherwise.\n"
        "- Active app: Code\n"
        "- Speaker: Derek\n"
        "- Recent conversation: user: hi; assistant: hello\n"
        "- Screen: focused: Code, window: main.py, space: 2\n"
        "- User focus: deep_work\n"
        "- Workspace: coding"
    )


def test_only_the_last_three_turns_are_carried():
    history = [{"role": "user", "content": str(i)} for i in range(5)]
    assert ca.grounding_note({"recent_history": history}).endswith("Recent conversation: user: 2; user: 3; user: 4")


def test_a_turn_without_a_role_is_the_users_and_a_malformed_turn_is_skipped():
    note = ca.grounding_note({"recent_history": ["junk", {"content": "x"}, {"role": "assistant"}]})
    assert note.endswith("Recent conversation: user: x; assistant: ")


def test_history_that_is_not_a_list_or_has_no_turns_says_nothing():
    assert ca.grounding_note({"recent_history": "user: hi"}) == ""
    assert ca.grounding_note({"recent_history": {"role": "user", "content": "hi"}}) == ""
    assert ca.grounding_note({"recent_history": ({"role": "user", "content": "hi"},)}) == ""
    assert ca.grounding_note({"recent_history": ["junk"]}) == ""


def test_a_locked_screen_is_said_only_when_locked_is_true():
    assert ca.grounding_note({"screen_state": {"locked": True}}).endswith("- Screen: locked")
    assert ca.grounding_note({"screen_state": {"locked": "yes"}}) == ""
    assert ca.grounding_note({"screen_state": {"focused_app": "Mail", "locked": True}}).endswith(
        "- Screen: focused: Mail, locked")


def test_a_screen_that_is_not_a_mapping_or_empty_says_nothing():
    assert ca.grounding_note({"screen_state": "Mail"}) == ""
    assert ca.grounding_note({"screen_state": {}}) == ""


def test_the_system_turn_is_who_jarvis_is_then_the_grounding():
    assert ca.system_prompt(None) == DEFAULT_SYSTEM
    assert ca.system_prompt({"user_focus": "deep_work"}) == (
        DEFAULT_SYSTEM + "\n\n" + ca.grounding_note({"user_focus": "deep_work"}))


# ---------------------------------------------------------------------------
# answer: lanes in order
# ---------------------------------------------------------------------------

def test_the_first_lane_that_answers_is_the_answer_and_no_other_is_asked(section, lanes):
    said = run(ca.answer("what is the capital of Japan", context={"user_focus": "deep_work"}, deadline=None))
    assert said == ca.Answer("prime_router says", "prime_router")
    assert said.answered is True
    assert lanes.calls == [("prime_router", "what is the capital of Japan",
                            ca.system_prompt({"user_focus": "deep_work"}), 512, None)]


def test_a_lane_that_fails_hands_on_to_the_next(section, lanes):
    lanes.outcome["prime_router"] = RuntimeError("no model")
    said = run(ca.answer("q"))
    assert said == ca.Answer("doubleword says", "doubleword")
    assert [c[0] for c in lanes.calls] == ["prime_router", "doubleword"]


def test_an_empty_answer_is_no_answer(section, lanes):
    lanes.outcome["prime_router"] = ca.Answer("", "cloud_claude")
    assert run(ca.answer("q")).source == "doubleword"


def test_when_no_lane_answers_the_user_is_told_each_reason(section, lanes):
    lanes.outcome["prime_router"] = RuntimeError("no model")
    lanes.outcome["doubleword"] = ca.Answer("", "doubleword")
    said = run(ca.answer("q"))
    assert said.answered is False and said.source == "unanswered"
    assert said.text == ("I couldn't get an answer from my language model just now "
                         "(prime_router: RuntimeError: no model; doubleword: an empty answer).")


def test_a_long_failure_reason_is_cut(section, lanes):
    section["value"] = {"lanes": ["prime_router"], "max_tokens": 5}
    lanes.outcome["prime_router"] = RuntimeError("x" * 500)
    said = run(ca.answer("q"))
    assert "x" * 200 + ")" in said.text and "x" * 201 not in said.text


def test_an_unreadable_policy_asks_no_lane_and_says_so(section, lanes):
    section["value"] = {"lanes": []}
    said = run(ca.answer("q"))
    assert lanes.calls == [] and said.answered is False
    assert "command_answer.lanes" in said.text


def test_a_spent_deadline_asks_no_lane(section, lanes):
    said = run(ca.answer("q", deadline=time.monotonic() - 0.001))
    assert lanes.calls == [] and said.answered is False
    assert "prime_router: the command's time was spent" in said.text


def test_a_deadline_with_time_left_is_passed_to_the_lane(section, lanes):
    deadline = time.monotonic() + 60
    run(ca.answer("q", deadline=deadline))
    assert lanes.calls[0][4] == deadline


def test_a_cancellation_is_not_a_failed_lane(section, lanes):
    lanes.outcome["prime_router"] = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        run(ca.answer("q"))
    assert [c[0] for c in lanes.calls] == ["prime_router"]


# ---------------------------------------------------------------------------
# the lanes themselves
# ---------------------------------------------------------------------------

class Router:
    def __init__(self, response):
        self.response, self.calls = response, []

    async def generate(self, **kw):
        self.calls.append(kw)
        return self.response


def _router(monkeypatch, response):
    from backend.core import prime_router

    router = Router(response)

    async def get():
        return router

    monkeypatch.setattr(prime_router, "get_prime_router", get)
    return router


def test_the_router_lane_sends_the_users_words_verbatim_with_the_system_turn(monkeypatch):
    router = _router(monkeypatch, SimpleNamespace(content="  Tokyo.\n", source="cloud_claude"))
    said = run(ca.LANES["prime_router"]("what is the capital of Japan", "SYS", 9, 123.0))
    assert said == ca.Answer("Tokyo.", "cloud_claude")
    assert router.calls == [{"prompt": "what is the capital of Japan", "system_prompt": "SYS",
                             "max_tokens": 9, "deadline": 123.0}]


def test_the_router_lane_names_itself_when_the_response_does_not(monkeypatch):
    _router(monkeypatch, SimpleNamespace(content="Tokyo.", source=""))
    assert run(ca.LANES["prime_router"]("q", "SYS", 9, None)).source == "prime_router"


def test_a_degraded_router_answer_is_a_failure_with_its_reason(monkeypatch):
    from backend.core.prime_router import GenerationUnavailable

    _router(monkeypatch, SimpleNamespace(content="", source="degraded", metadata={"error_message": "J-Prime down"}))
    with pytest.raises(GenerationUnavailable, match="J-Prime down"):
        run(ca.LANES["prime_router"]("q", "SYS", 9, None))


def _doubleword(monkeypatch, words="Tokyo.", delay=0.0):
    from backend.core import voice_brain_lane as lane

    calls = []

    async def complete(role, messages, *, caller_id, max_tokens=None):
        calls.append((role, messages, caller_id, max_tokens))
        await asyncio.sleep(delay)
        return words

    monkeypatch.setattr(lane, "complete", complete)
    return calls


def test_the_doubleword_lane_asks_the_fast_brain_with_a_system_and_a_user_turn(monkeypatch):
    calls = _doubleword(monkeypatch)
    said = run(ca.LANES["doubleword"]("what is the capital of Japan", "SYS", 9, None))
    assert said == ca.Answer("Tokyo.", "doubleword")
    assert calls == [("voice_fast", [{"role": "system", "content": "SYS"},
                                     {"role": "user", "content": "what is the capital of Japan"}],
                      "command_answer", 9)]


def test_the_doubleword_lane_stops_at_the_deadline(monkeypatch):
    _doubleword(monkeypatch, delay=5.0)
    with pytest.raises(asyncio.TimeoutError):
        run(ca.LANES["doubleword"]("q", "SYS", 9, time.monotonic() + 0.05))
