"""The brain is told how the user's words reached it.

2026-11-25 13:19: "jarvis can you hear me" -- spoken, heard through the
MacBook Pro Microphone by jarvis-audiod -- was answered "I don't have a way
to check your microphone or audio input -- I can only see your screen".
Nothing in the turn said how the words had come; the brain answered from
what it was given, and said the opposite of what had happened. The turn now
carries the channel as a fact (``Utterance.channel_note``), from the record
of the utterance itself: spoken and heard through the named microphone, or
typed. Where the channel is not on record, nothing is claimed.
"""

from __future__ import annotations

import json

import pytest

from backend.core import command_identity as ci
from tests.core.test_voice_two_brain import _pinned_marks, world  # noqa: F401 -- fixtures for the whole turn

MAC = ci.CaptureDevice(name="MacBook Pro Microphone", uid="BuiltInMicrophoneDevice", transport="built_in")


# -- the note, from the record ---------------------------------------------------------------------

def test_a_spoken_turn_through_the_daemon_names_the_microphone_and_says_it_was_heard():
    note = ci.Utterance(client="mac_voice_loop", spoken=True, device=MAC).channel_note()
    assert "said it aloud" in note and "you heard it" in note and "you can hear the user" in note
    assert '"MacBook Pro Microphone" (built_in)' in note
    assert "typed" not in note


def test_a_device_without_a_transport_is_named_without_one():
    note = ci.Utterance(client="x", spoken=True, device=ci.CaptureDevice(name="AirPods Pro")).channel_note()
    assert '"AirPods Pro"' in note and "()" not in note


@pytest.mark.parametrize("device", [None, ci.CaptureDevice(name="", uid="U1")])
def test_audio_from_a_client_that_names_no_microphone_is_heard_and_no_connection_id_is_said(device):
    note = ci.Utterance(client="ws-7f3a9c", spoken=True, device=device).channel_note()
    assert "you heard it through the microphone of the device they spoke into" in note
    assert "ws-7f3a9c" not in note and "U1" not in note


def test_a_typed_turn_says_it_was_typed_and_not_heard():
    note = ci.Utterance(client="ws-7f3a9c", spoken=False).channel_note()
    assert "typed it" in note and "did not hear it" in note
    assert "ws-7f3a9c" not in note and "heard it through" not in note


def test_own_voice_coming_back_is_said_only_when_it_crossed_the_microphones_cutoff():
    mixed = ci.Utterance(client="m", spoken=True, device=MAC, contamination=0.7, contamination_cutoff=0.5)
    clean = ci.Utterance(client="m", spoken=True, device=MAC, contamination=0.2, contamination_cutoff=0.5)
    unmeasured = ci.Utterance(client="m", spoken=True, device=MAC)
    assert "your own voice coming back" in mixed.channel_note()
    assert "your own voice" not in clean.channel_note()
    assert "your own voice" not in unmeasured.channel_note()


def test_the_note_of_the_command_in_context_and_nothing_claimed_without_one():
    assert ci.channel_note() == ""
    with ci.utterance_scope(ci.Utterance(client="m", spoken=True, device=MAC)):
        assert "MacBook Pro Microphone" in ci.channel_note()
    with ci.utterance_scope(ci.Utterance(client="m", spoken=False)):
        assert "typed it" in ci.channel_note()
    assert ci.channel_note() == ""


def test_the_note_never_raises():
    class Broken:
        def channel_note(self):
            raise RuntimeError("no record")
    token = ci.command_utterance.set(Broken())  # type: ignore[arg-type]
    try:
        assert ci.channel_note() == ""
    finally:
        ci.command_utterance.reset(token)


# -- a whole turn: what the fast brain is told -----------------------------------------------------

def _told(scenario_utterance, world_):
    from tests.core.dw_stub import StubDW, say
    from tests.core.test_voice_two_brain import go, turn

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("Yes, I hear you."))
            await turn(world_, dw, "jarvis can you hear me", utterance=scenario_utterance)
            return [json.dumps(e.body) for e in dw.of("turn")]
    return go(scenario)


def test_the_fast_brain_is_told_it_heard_the_user_through_the_named_microphone(world):
    bodies = _told(ci.Utterance(client="mac_voice_loop", audio=b"RIFF0000", spoken=True, device=MAC), world)
    assert bodies and all("MacBook Pro Microphone" in body and "you heard it" in body for body in bodies)


def test_a_spoken_turn_from_a_page_that_names_no_microphone_is_told_it_was_heard_without_an_id(world):
    bodies = _told(ci.Utterance(client="ws-7f3a9c", audio=b"RIFF0000", spoken=True), world)
    assert bodies and all("the device they spoke into" in body for body in bodies)
    assert not any("ws-7f3a9c" in body for body in bodies)


# -- the prompt cache: the fact lives in the moment's tier, never ahead of a cached one ---------------

def _system_of(scenario_utterance, world_):
    from tests.core.dw_stub import StubDW, say
    from tests.core.test_voice_two_brain import go, turn

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("Yes, I hear you."))
            await turn(world_, dw, "jarvis can you hear me", utterance=scenario_utterance)
            system = dw.of("turn")[0].body["messages"][0]["content"]
            # A string, or -- once the same front was sent before and marked for
            # the provider's cache -- text blocks.
            return system if isinstance(system, str) else "".join(b.get("text", "") for b in system)
    return go(scenario)


def test_switching_microphones_never_changes_the_bytes_a_prompt_cache_holds(world):
    from backend.core import prompt_layout

    airpods = ci.CaptureDevice(name="AirPods Pro", uid="AP-1", transport="bluetooth")
    systems = [_system_of(ci.Utterance(client="mac_voice_loop", audio=b"RIFF0000", spoken=True, device=d), world)
               for d in (MAC, airpods, None)]
    fronts = [prompt_layout.declared(s) for s in systems]
    assert all(fronts) and len({f[-1] for f in fronts}) == 1          # the stable tiers end at the same byte
    stable = {s[:f[-1]] for s, f in zip(systems, fronts)}
    assert len(stable) == 1                                          # ... and are the same bytes
    for system, front, said in zip(systems, fronts, ('"MacBook Pro Microphone"', '"AirPods Pro"',
                                                     "the device they spoke into")):
        assert system.find(said) > front[-1]                         # the fact only after the last cached tier
        assert "How this request reached you" not in system[:front[-1]]
