"""Speech recognition mishears names; what JARVIS does about it depends on what
the turn would do (backend/core/spoken_names.py).

* A step that changes anything acts only on a name the user SAID, or chose by
  meaning -- never one read from a word that only sounds like it ("sporty fly"
  for Spotify, "branded" for Brandon): that is asked about.
* A turn that only reads or talks recovers what was meant, silently, from the
  user's own vocabulary (the recogniser's, ``asr_context``).
"""

from __future__ import annotations

import asyncio
import json
import types

import pytest

from backend.core import spoken_names as sn
from backend.core.action_contract import NAMED_KINDS, agent_action
from backend.core.command_identity import command_words


# ------------------------------------------------------------ said, alike, unspoken
@pytest.mark.parametrize("name, words, state, heard", [
    ("Spotify", "open spotify", sn.SAID, "Spotify"),
    ("TextEdit", "write it in text edit", sn.SAID, "TextEdit"),      # however speech split it
    ("Microsoft Word", "open word", sn.SAID, "word"),                # one of its words
    ("dogs - Google Search", "close the dogs search", sn.SAID, "dogs"),
    ("Notes", "write a note saying buy milk", sn.SAID, "note"),      # the same word, inflected
    ("Brenden Sprague", "message brenden", sn.SAID, "brenden"),
    ("Spotify", "play jazz on sporty fly", sn.ALIKE, "sporty fly"),  # what was heard, whole
    ("Brandon", "message branded saying thank you", sn.ALIKE, "branded"),
    ("Mail", "check my male", sn.ALIKE, "male"),
    ("TextEdit Pro", "write it in text edit", sn.SAID, "text edit"),   # a word of it, said split
    # Alike by SOUND, though spelled too differently to be alike by spelling:
    ("Phoebe", "message feebee saying hi", sn.ALIKE, "feebee"),
    ("Kaiser", "email keyser the report", sn.ALIKE, "keyser"),
    ("Inn", "check in on the build", sn.UNSPOKEN, ""),                 # "in" holds the sentence, names nothing
    ("Safari", "open a browser", sn.UNSPOKEN, ""),                    # chosen by meaning
    ("Report.docx", "close that file", sn.UNSPOKEN, ""),
    ("Zoom", "join the meeting", sn.UNSPOKEN, ""),
])
def test_a_name_is_said_alike_or_unspoken(name, words, state, heard):
    assert sn.heard_as(name, words) == sn.Heard(state, name, heard)


def test_a_word_that_only_holds_the_sentence_together_names_nothing():
    """'the' is the turn lexicon's determiner: it does not name The Unarchiver."""
    assert "the" in sn.function_words()
    assert sn.heard_as("The Unarchiver", "close the window").state == sn.UNSPOKEN


def test_the_endings_are_data(monkeypatch, tmp_path):
    data = tmp_path / "spoken_names.json"
    data.write_text(json.dumps({"schema": "spoken_names.1", "language": "en", "endings": []}))
    monkeypatch.setenv("JARVIS_SPOKEN_NAMES_PATH", str(data))
    assert sn.heard_as("Notes", "write a note").state == sn.ALIKE       # no ending: another word
    data.write_text(json.dumps({"schema": "spoken_names.1", "language": "en", "endings": ["s"]}))
    import os
    os.utime(data, (1, 1))                                               # a changed file is read again
    assert sn.heard_as("Notes", "write a note").state == sn.SAID


def test_how_alike_is_a_setting(monkeypatch):
    monkeypatch.setenv("JARVIS_SPOKEN_NAME_SIMILARITY_MIN", "0.99")
    monkeypatch.setenv("JARVIS_SPOKEN_NAME_PHONETIC_MIN_CHARS", "12")    # nothing compared by sound
    assert sn.heard_as("Spotify", "play jazz on sporty fly").state == sn.UNSPOKEN


def test_the_recipient_resolver_compares_by_the_same_rule():
    from backend.core import recipient_resolution as rr

    assert rr._alike("branded", "brandon") == sn.alike("branded", "brandon") == 1.0


# ------------------------------------------------------------ what an action names
def test_an_argument_declares_what_it_names():
    @agent_action("x_open", requires={"app_name": "the app"}, names={"app_name": "app"})
    def handler(payload):
        return payload

    (contract,) = handler.__agent_actions__
    assert contract.names == {"app_name": "app"} and "names" not in json.dumps(contract.schema())


@pytest.mark.parametrize("names, why", [({"window": "app"}, "not an argument"),
                                        ({"app_name": "planet"}, "not one of")])
def test_a_declaration_of_names_is_checked(names, why):
    with pytest.raises(ValueError, match=why):
        agent_action("x_bad", requires={"app_name": "the app"}, names=names)(lambda p: p)


@pytest.mark.parametrize("capability, argument, kind", [
    ("operate_app", "app_name", "app"), ("show_me", "app_name", "app"), ("open_for_user", "target_app", "app"),
    ("open_for_user", "path", "file"), ("native_app_control", "app_name", "app"),
    ("interact_with_app", "app_name", "app"), ("switch_to_app", "app_name", "app"),
    ("find_window", "app_name", "app"), ("send_email", "to", "person"), ("create_event", "attendees", "person"),
])
def test_the_actions_declare_what_their_arguments_name(capability, argument, kind):
    from backend.core.agent_bindings import resolve_action

    assert resolve_action(capability).contract.names.get(argument) == kind
    assert kind in NAMED_KINDS


def test_a_file_is_named_by_its_name_and_people_one_by_one():
    contract = types.SimpleNamespace(names={"path": "file", "to": "person", "attendees": "person"})
    got = sn.values_named(contract, {"path": "/Users/example/Documents/Q3 report.pdf", "to": "Sam, Lee",
                                     "attendees": ["ann@x.com", ""], "other": "Spotify"})
    assert got == [("Q3 report", "file"), ("Sam", "person"), ("Lee", "person"), ("ann@x.com", "person")]


@pytest.mark.parametrize("capability, args, words, asks", [
    ("operate_app", {"app_name": "Spotify"}, "play jazz on sporty fly", True),
    ("operate_app", {"app_name": "Notes"}, "write hello in notes", False),
    ("operate_app", {"app_name": "Safari"}, "play the video in my browser", False),
    ("send_email", {"to": "Brandon", "body": "hi"}, "email branded saying hi", True),
    ("send_email", {"to": "Sam", "body": "hi"}, "email sam saying hi", False),
])
def test_a_step_is_asked_about_only_when_it_acts_on_a_mishearing(capability, args, words, asks):
    asked = sn.unsaid_in_step(capability, args, words)
    assert bool(asked) is asks
    if asks:
        assert "Did you mean" in asked and "I didn't do that" in asked


def test_a_name_that_cannot_be_checked_is_asked_about(monkeypatch):
    def broken(name, words):
        raise RuntimeError("no codes")
    monkeypatch.setattr(sn, "heard_as", broken)
    assert "couldn't check" in sn.unsaid("Spotify", "app", "open spotify")


# ------------------------------------------------------------ the plan's gate: by risk tier
class _Switch:
    def is_kill_switch_active(self):
        return False


def _audit_with(effect, item, words):
    from backend.core import intent_audit as ia
    from backend.core.agentic_safety_gate import AgenticSafetyGate

    async def auditor(texts, *, goal=""):
        return [ia.Verdict(0, effect, "judged")]
    gate = AgenticSafetyGate(confirmation_timeout_s=1, safety_manager=_Switch(), auditor=auditor)

    async def go():
        token = command_words.set(words)
        try:
            return await gate.audit_plan([item], words)
        finally:
            command_words.reset(token)
    return asyncio.run(go())


SPOTIFY = {"description": "play jazz in Spotify", "capability": "operate_app", "args": {"app_name": "Spotify"}}


def test_a_step_that_changes_something_does_not_act_on_a_misheard_name():
    from backend.core import intent_audit as ia

    audit = _audit_with(ia.CHANGES_LOCAL, SPOTIFY, "play jazz on sporty fly")
    assert 'I heard "sporty fly"' in audit.unresolved[0] and audit.risky_steps == []


def test_a_step_that_only_reads_may_act_on_what_was_meant():
    from backend.core import intent_audit as ia

    assert _audit_with(ia.READS, SPOTIFY, "play jazz on sporty fly").unresolved == {}


def test_a_step_on_a_name_the_user_said_runs():
    from backend.core import intent_audit as ia

    assert _audit_with(ia.CHANGES_LOCAL, SPOTIFY, "play jazz on spotify").unresolved == {}


def test_the_plan_declines_the_misheard_step_with_its_question(monkeypatch):
    """The orchestrator hands the gate each step's capability and arguments,
    and declines the step whose name was a mishearing."""
    from backend.core import headless_command, intent_audit as ia, runtime_task_orchestrator as rto
    from backend.core.agentic_safety_gate import AgenticSafetyGate

    async def auditor(texts, *, goal=""):
        return [ia.Verdict(i, ia.CHANGES_LOCAL, "acts") for i in range(len(texts))]
    gate = AgenticSafetyGate(confirmation_timeout_s=1, safety_manager=_Switch(), auditor=auditor)
    monkeypatch.setattr(headless_command, "action_gate", lambda: gate)
    orchestrator = rto.RuntimeTaskOrchestrator.__new__(rto.RuntimeTaskOrchestrator)

    async def go():
        token = command_words.set("play jazz on sporty fly")
        try:
            return await orchestrator._authorize([{"goal": "play jazz in Spotify", "capability": "operate_app",
                                                   "args": {"app_name": "Spotify"}}], "play jazz on sporty fly")
        finally:
            command_words.reset(token)
    out = asyncio.run(go())
    assert list(out.declined) == [0] and 'I heard "sporty fly"' in out.declined[0]


# ------------------------------------------------------------ a target chosen as the step runs
def _close(monkeypatch, words, chosen):
    from backend.core import desktop_close, runtime_task_orchestrator as rto

    closed = []

    async def open_windows():
        return [("Spotify", ""), ("Safari", "")]

    async def close_target(target):
        closed.append(target)
        return desktop_close.CloseOutcome(True, target, closed=(target,), method="stand-in")
    monkeypatch.setattr(desktop_close, "open_windows", open_windows)
    monkeypatch.setattr(desktop_close, "close_target", close_target)
    orchestrator = rto.RuntimeTaskOrchestrator.__new__(rto.RuntimeTaskOrchestrator)

    async def resolve(goal, step, windows):
        return chosen
    orchestrator._resolve_close_target = resolve

    async def go():
        token = command_words.set(words)
        try:
            return await orchestrator._dispatch_to_close(words, {})
        finally:
            command_words.reset(token)
    return asyncio.run(go()), closed


def test_what_the_close_route_chose_from_a_mishearing_is_asked_about_not_closed(monkeypatch):
    result, closed = _close(monkeypatch, "close sporty fly", "Spotify")
    assert closed == [] and result["success"] is False and result["addressed_to_user"] is True
    assert 'I heard "sporty fly"' in result["result"]


@pytest.mark.parametrize("words, chosen", [("close spotify", "Spotify"), ("close the browser", "Safari")])
def test_what_the_user_named_or_meant_is_closed(monkeypatch, words, chosen):
    result, closed = _close(monkeypatch, words, chosen)
    assert closed == [chosen] and result["success"] is True


# ------------------------------------------------------------ recovering what was meant (read-only)
VOCABULARY = ["jarvis", "hey jarvis", "autonomous systems", "trinity ai", "spotify", "brenden sprague",
              "messages", "ghost five"]


def test_the_users_own_phrases_near_their_words_are_found():
    words = "we use consciousness systems in our ai infrastructure for real time debugging of the agents"
    assert sn.vocabulary_near(words, VOCABULARY) == ["autonomous systems", "trinity ai"]
    assert sn.vocabulary_near("open sporty fly", VOCABULARY) == ["spotify"]


def test_a_phrase_said_whole_needs_no_recovery():
    assert "spotify" not in sn.vocabulary_near("open spotify now", VOCABULARY)


def test_how_many_phrases_a_turn_is_shown_is_a_setting(monkeypatch):
    monkeypatch.setenv("JARVIS_HEARD_VOCABULARY_MAX", "1")
    assert sn.vocabulary_near("consciousness systems in our ai stack", VOCABULARY) == ["autonomous systems"]


def test_the_note_says_to_recover_silently_and_that_actions_are_checked():
    note = sn.recovery_note("consciousness systems for real time debugging", VOCABULARY)
    assert '- "autonomous systems"' in note and "without remarking on it" in note
    assert "asks them first" in note
    assert sn.recovery_note("what time is it", VOCABULARY) == ""


def test_the_recognisers_vocabulary_is_the_one_the_turn_reads(monkeypatch):
    from backend.voice import asr_context

    class Link:
        def on(self, kind, handler):
            pass

        async def set_asr_context(self, phrases, digest):
            return True
    monkeypatch.setattr(asr_context, "_CURRENT", None)
    assert asr_context.current_phrases() == []
    registry = asr_context.install(Link())
    monkeypatch.setattr(registry, "phrases", lambda: list(VOCABULARY))
    assert asr_context.current_phrases() == VOCABULARY

    def broken():
        raise RuntimeError("mid-rebuild")
    monkeypatch.setattr(registry, "phrases", broken)
    assert asr_context.current_phrases() == []                          # never a fault for the turn


def test_finding_the_phrases_takes_a_turn_no_noticeable_time():
    """Off the loop, beside the turn's other notes: a full vocabulary in tens of ms."""
    import time

    phrases = VOCABULARY + [f"application number {i}" for i in range(256 - len(VOCABULARY))]
    words = "we use consciousness systems in our ai infrastructure for real time debugging of the agents"
    sn.vocabulary_near(words, phrases)
    began = time.perf_counter()
    sn.vocabulary_near(words, phrases)
    assert time.perf_counter() - began < 0.5


# -- phrases, word by word --------------------------------------------------------------------

def test_a_phrase_that_only_begins_the_same_way_is_not_alike():
    """``alike`` reads a phrase by its first sounds: "transfer" and "transfer
    all my money to bob" share a code. Word by word they are a fifth alike."""
    from backend.core.spoken_names import alike, words_alike
    assert alike("transfer", "transfer all my money to bob") == 1.0
    assert words_alike("transfer", "transfer all my money to bob") == pytest.approx(2 / 7)
    assert words_alike("jarvis open the notes app", "jarvis what is the weather") < 0.7


def test_phrases_alike_word_by_word_score_by_how_many_line_up_in_order():
    from backend.core.spoken_names import words_alike
    assert words_alike("open the notes", "open the note") == 1.0                    # each word sounds the same
    assert words_alike("for it", "four fifteen") == pytest.approx(0.5)             # one of two each
    assert words_alike("notes the open", "open the notes") == pytest.approx(1 / 3)  # out of order: one lines up
    assert words_alike("Note pad.", "notepad") == 1.0                               # spacing and punctuation aside
    assert words_alike("", "anything") == 0.0 and words_alike("?!", "x") == 0.0
    assert words_alike("", "") == 0.0 and words_alike("?!", "...") == 0.0        # no words: nothing alike


def test_phrase_alikeness_follows_the_word_floor(monkeypatch):
    from backend.core.spoken_names import words_alike
    # Words shorter than the phonetic minimum are compared by spelling ("go"
    # and "ga" are half alike): the floor decides whether they line up.
    monkeypatch.setenv("JARVIS_SPOKEN_NAME_SIMILARITY_MIN", "0.6")
    assert words_alike("go it", "ga it") == pytest.approx(0.5)
    monkeypatch.setenv("JARVIS_SPOKEN_NAME_SIMILARITY_MIN", "0.5")
    assert words_alike("go it", "ga it") == 1.0
