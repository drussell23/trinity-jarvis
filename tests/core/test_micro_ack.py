"""One anticipated acknowledgement, pre-empted by the answer.

Time here is real but short (a window of 60 to 90 ms): the acknowledgement
is a race between a timer and the model's first token, and what is tested
is who may win it. Whether a line may be said at all is the turn's ladder's
decision (``progress_feedback``, tested in test_progress_feedback.py): here
the ladder is a stand-in that takes the line or refuses it.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.core import micro_ack
from backend.core import turn_kind
from backend.core import turn_trace
from backend.core.adaptive_exemplars import Decision
from backend.core.micro_ack import MicroAck, Policy

FAST = Policy(enabled=True, phrase="On it.", min_delay_s=0.06, max_delay_s=0.09)


@pytest.fixture
def world(monkeypatch):
    """A turn's ladder (a stand-in), a policy with a short window, and what ``turn_kind`` says."""
    state = SimpleNamespace(said=[], kind=Decision(True, "work", "said: margin +0.3 of 0.1 needed"), asked=[],
                            takes=True)
    monkeypatch.setattr(micro_ack, "policy", lambda: FAST)

    async def takes_a_while(text):
        state.asked.append(text)
        return state.kind
    monkeypatch.setattr(turn_kind, "takes_a_while", takes_a_while)

    async def acknowledge(text):
        if state.takes:
            state.said.append(text)
        return state.takes
    state.ack = lambda text="open the report": MicroAck(text, acknowledge)
    return state


def run(coro):
    return asyncio.run(coro)


async def past_the_window():
    await asyncio.sleep(FAST.max_delay_s * 3)


# ------------------------------------------------------------------ when it speaks
def test_a_slow_first_token_is_acknowledged_once(world):
    async def go():
        ack = world.ack()
        ack.arm()
        await asyncio.sleep(FAST.max_delay_s * 0.5)
        early = list(world.said)
        await past_the_window()
        ack.answered()                                        # the first token, long after
        await past_the_window()
        ack.cancel()
        return ack, early
    ack, early = run(go())
    assert early == []                                        # not before the window
    assert world.said == ["On it."] and ack.said == "On it."
    assert "no first token after" in ack.why
    assert world.asked == ["open the report"]


def test_the_first_token_arriving_in_time_means_nothing_is_said(world):
    async def go():
        ack = world.ack()
        ack.arm()
        await asyncio.sleep(FAST.max_delay_s * 0.3)
        ack.answered()                                        # the model began in time
        await past_the_window()
        ack.cancel()
        return ack
    ack = run(go())
    assert world.said == [] and ack.said == "" and ack.why == "the answer came first"


def test_a_turn_that_ends_before_the_window_says_nothing(world):
    """A refusal, a fault, a stop: however the turn ended, it is over."""
    async def go():
        ack = world.ack()
        ack.arm()
        ack.cancel()
        await past_the_window()
        return ack
    ack = run(go())
    assert world.said == [] and ack._task is None


def test_words_that_are_not_clearly_work_are_not_acknowledged(world):
    world.kind = Decision(False, "work", "no margin earned yet: too little evidence to be 95% sure")

    async def go():
        ack = world.ack("what time is it")
        ack.arm()
        await past_the_window()
        ack.cancel()
        return ack
    ack = run(go())
    assert world.said == [] and "no margin earned yet" in ack.why and ack.kind is world.kind


def test_what_the_turns_ladder_refuses_is_not_said(world):
    """Something was already said, a line is sounding, another cue took the
    turn's one acknowledgement: the ladder's decision, and it is final."""
    world.takes = False

    async def go():
        ack = world.ack()
        ack.arm()
        await past_the_window()
        ack.cancel()
        return ack
    ack = run(go())
    assert world.said == [] and ack.said == "" and "ladder did not take it" in ack.why


def test_the_token_and_the_timer_cannot_both_win(world):
    """The acknowledgement claims its turn in the same step that checks it:
    a first token that lands while the line is being said changes nothing,
    and one that landed first leaves nothing to say."""
    async def go():
        order = []

        async def slow_say(text):
            order.append("saying")
            await asyncio.sleep(0.05)
            order.append("said")
            return True
        ack = MicroAck("open the report", slow_say)             # a ladder that takes it, slowly
        ack.arm()
        while "saying" not in order:
            await asyncio.sleep(0.005)
        ack.answered()                                        # mid-line: too late to matter
        await asyncio.sleep(0.1)
        ack.cancel()
        return ack, order
    ack, order = run(go())
    assert order == ["saying", "said"] and ack.said == "On it."


def test_switched_off_it_arms_nothing(world, monkeypatch):
    monkeypatch.setattr(micro_ack, "policy", lambda: Policy(enabled=False))

    async def go():
        ack = world.ack()
        ack.arm()
        await past_the_window()
        return ack
    ack = run(go())
    assert world.said == [] and world.asked == [] and ack.why == "switched off" and ack._task is None


def test_a_failure_in_it_is_never_the_turns(world, monkeypatch):
    async def broken(text):
        raise RuntimeError("no embedder")
    monkeypatch.setattr(turn_kind, "takes_a_while", broken)

    async def go():
        ack = world.ack()
        ack.arm()
        await past_the_window()
        ack.answered()
        ack.cancel()
    run(go())
    assert world.said == []


# ------------------------------------------------------------------ when: the model's own usual start
def _observed(monkeypatch, stats):
    from backend.core.ouroboros.governance import dw_discovery_runner
    monkeypatch.setattr(dw_discovery_runner, "get_ttft_observer",
                        lambda: SimpleNamespace(stats=lambda model: stats))


@pytest.mark.parametrize("mean_ms, expected", [(200.0, 0.45), (520.0, 0.52), (1300.0, 0.6), (10400.0, 0.6)])
def test_the_wait_is_the_models_usual_first_token_within_the_policys_bounds(monkeypatch, mean_ms, expected):
    _observed(monkeypatch, SimpleNamespace(n=40, mean_ms=mean_ms, stddev_ms=300.0))
    seconds, basis = micro_ack.delay_s("some-model", Policy(True, "On it.", 0.45, 0.6))
    assert seconds == pytest.approx(expected) and basis == "typical first token of 40"


def test_with_no_evidence_it_waits_the_longest_it_may(monkeypatch):
    _observed(monkeypatch, None)
    assert micro_ack.delay_s("some-model", Policy(True, "On it.", 0.45, 0.6)) == (0.6, "no evidence yet")
    _observed(monkeypatch, SimpleNamespace(n=1, mean_ms=100.0, stddev_ms=0.0))
    assert micro_ack.delay_s("some-model", Policy(True, "On it.", 0.45, 0.6))[0] == 0.6


# ------------------------------------------------------------------ the policy, and the turn that owns it
def test_with_no_phrase_it_arms_nothing(world, monkeypatch):
    """No stock line is set (operator decision 2026-12-28): nothing is judged, timed or said."""
    monkeypatch.setattr(micro_ack, "policy", lambda: Policy(enabled=True, phrase="", min_delay_s=0.06, max_delay_s=0.09))

    async def go():
        ack = world.ack()
        ack.arm()
        await past_the_window()
        return ack
    ack = run(go())
    assert world.said == [] and world.asked == [] and ack.why == "no phrase is set" and ack._task is None


def test_a_phrase_the_policy_does_not_give_is_not_made_up(monkeypatch):
    """The module holds no line of its own: a section without a phrase says nothing."""
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"enabled": True})
    assert micro_ack.policy().phrase == "" and Policy().phrase == ""


def test_the_policy_file_declares_it_within_the_window_asked_for():
    found = micro_ack.policy()
    assert found.phrase == "" and 0.45 <= found.min_delay_s <= found.max_delay_s <= 0.6
    assert not hasattr(found, "min_score") and not hasattr(found, "min_margin")     # no threshold somebody chose


def test_the_environment_can_switch_it_off(monkeypatch):
    monkeypatch.setenv("JARVIS_MICRO_ACK_ENABLED", "false")
    assert micro_ack.policy().enabled is False
    monkeypatch.setenv("JARVIS_MICRO_ACK_ENABLED", "true")
    assert micro_ack.policy().enabled is True


def test_a_turn_arms_it_when_its_words_arrive_and_ends_it_however_it_ends(monkeypatch):
    from backend.core import voice_two_brain as vtb

    calls = []
    turn = vtb.VoiceTurn("open the report")
    turn.ack = SimpleNamespace(arm=lambda: calls.append("arm"), cancel=lambda: calls.append("cancel"),
                               answered=lambda: calls.append("answered"))

    async def failing():
        calls.append("run")
        raise RuntimeError("the lane fell over")
    monkeypatch.setattr(turn, "run", failing)
    with pytest.raises(RuntimeError):
        run(turn.heard())
    assert calls == ["arm", "run", "cancel"]


def test_a_spoken_command_goes_through_the_acknowledged_turn():
    """The one place a spoken command becomes a turn asks for ``heard()``:
    a turn started any other way would never arm its acknowledgement."""
    import ast
    import inspect
    from backend.core import voice_two_brain as vtb

    tree = ast.parse(inspect.getsource(vtb))
    made = [n for n in ast.walk(tree) if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Call)
            and getattr(n.value.func, "id", "") == "VoiceTurn"]
    assert [n.attr for n in made] == ["heard"]


def test_the_fast_brains_first_event_pre_empts_it(monkeypatch):
    """Whatever the model sends first -- a word, the start of a tool call --
    it has begun: the acknowledgement is not said after that."""
    from backend.core import voice_two_brain as vtb
    from backend.core import voice_brain_lane as lane

    seen = []
    turn = vtb.VoiceTurn("open the report")
    turn.ack = SimpleNamespace(answered=lambda: seen.append("answered"), arm=lambda: None, cancel=lambda: None)

    async def stream(role, messages, **kw):
        seen.append("first event")
        yield SimpleNamespace(final=False, content="", reasoning="", tool_call_fragment=True)
        seen.append("second event")
        yield SimpleNamespace(final=True, content="", reasoning="", finish_reason="tool_calls", tool_calls=())
    monkeypatch.setattr(lane, "stream", stream)

    async def go():
        async for _piece in turn.fast_text([{"role": "user", "content": "open the report"}], "turn"):
            pass
    run(go())
    assert seen[:2] == ["first event", "answered"]


def test_only_an_answer_beginning_pre_empts_it(monkeypatch):
    """A frame that carries no word and no tool call -- a keep-alive, a
    model still thinking -- is not the answer beginning."""
    from backend.core import voice_two_brain as vtb
    from backend.core import voice_brain_lane as lane

    seen = []
    turn = vtb.VoiceTurn("open the report")
    turn.ack = SimpleNamespace(answered=lambda: seen.append("answered"), arm=lambda: None, cancel=lambda: None)

    async def stream(role, messages, **kw):
        yield SimpleNamespace(final=False, content="", reasoning="", tool_call_fragment=False)
        yield SimpleNamespace(final=False, content="", reasoning="let me think", tool_call_fragment=False)
        seen.append("thought")
        yield SimpleNamespace(final=False, content="Sure.", reasoning="", tool_call_fragment=False)
        yield SimpleNamespace(final=True, content="", reasoning="", finish_reason="stop", tool_calls=())
    monkeypatch.setattr(lane, "stream", stream)

    async def go():
        async for _piece in turn.fast_text([{"role": "user", "content": "open the report"}], "turn"):
            pass
    run(go())
    assert seen[:2] == ["thought", "answered"]


def test_the_acknowledgement_is_asked_of_the_turns_one_ladder():
    """As its ``anticipated`` stage: the ladder that also hears of a hedge
    and of a tool call, so only one of the three is ever said."""
    from backend.core import progress_feedback
    from backend.core import voice_two_brain as vtb

    turn = vtb.VoiceTurn("open the report")
    asked = []

    async def acknowledge(stage, text):
        asked.append((stage, text))
        return True
    turn.feedback.acknowledge = acknowledge
    assert run(turn.ack._acknowledge("On it.")) is True
    assert asked == [(progress_feedback.ANTICIPATED, "On it.")]
