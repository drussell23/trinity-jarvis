"""What a step is about to do is said when its first act is accepted; silence after that is not left to run.

2026-11-23 09:57, live: "Opening TextEdit and typing that." was held for
thirteen seconds -- only one handler in the whole system ever said its own
checks had passed -- and was then dropped as "already done". The user heard
nothing for sixteen seconds. And a step that leaves JARVIS silent had nothing
to say it was still being worked on.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any, Dict, List, Optional

import pytest

from backend.core import action_speech as sp
from backend.core import command_cancel as cc
from backend.core import turn_trace as tt
from backend.ghost_hands import silent_actuator as sa


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    for name in [n for n in os.environ if n.startswith(("JARVIS_PROGRESS_CUE", "JARVIS_TURN_TRACE"))]:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(tmp_path / "turn-traces.jsonl"))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0.05")
    monkeypatch.setenv("JARVIS_PROGRESS_CUE_AFTER_S", "0.15")
    tt.reset_for_tests()
    yield
    tt.reset_for_tests()


def gate() -> tuple:
    said: List[str] = []

    async def say(text: str) -> None:
        said.append(text)
    return sp.ActionSpeech(say), said


# -- one release for every step that acts: its first accepted act ---------------------------------

@pytest.mark.parametrize("cmd, does", [
    ({"cmd": "key", "name": "n", "modifiers": ["command"]}, True),
    ({"cmd": "type_unicode", "text": "milk"}, True), ({"cmd": "enter_text", "text": "milk"}, True),
    ({"cmd": "ax_act", "id": "e1", "op": "press"}, True), ({"cmd": "pid_click", "x": 1, "y": 2}, True),
    ({"cmd": "ax_place", "frame": [0, 0, 10, 10]}, True), ({"cmd": "app_launch", "path": "/x.app"}, True),
    ({"cmd": "app_focus", "app": "Notes"}, True), ({"cmd": "ax_menu", "path": ["File", "New"]}, True),
    ({"cmd": "ax_front", "app": "Notes", "bring": True}, True),
    ({"cmd": "ax_menu", "list": True}, False), ({"cmd": "ax_front", "app": "Notes"}, False),
    ({"cmd": "ax_view", "app": "Notes"}, False), ({"cmd": "ax_window", "app": "Notes"}, False),
    ({"cmd": "app_state", "app": "Notes"}, False), ({"cmd": "input_state"}, False), ({"cmd": "ping"}, False),
    ({}, False),
])
def test_which_commands_act(cmd, does):
    assert sa.acts(cmd) is does


async def _voiced() -> None:
    """Let the lines released by an act reach the voice (they are said in
    the background: an act never waits for speech)."""
    for _ in range(5):
        await asyncio.sleep(0)


def _actuator(reply: Dict[str, Any]) -> sa.SilentActuator:
    actuator = sa.SilentActuator.__new__(sa.SilentActuator)

    async def send(cmd, *, timeout=None):
        return dict(reply)
    actuator._send_command = send
    return actuator


async def test_a_held_line_is_said_the_moment_the_steps_first_act_is_accepted():
    speech, said = gate()
    with sp.bound(speech):
        sp.arm()                                                  # a step that acts is next
        await speech.ahead("Opening TextEdit and typing that.")
        assert said == [] and speech.state == sp.PENDING
        actuator = _actuator({"ok": True})
        await actuator.request({"cmd": "ax_view", "app": "TextEdit"})          # a read releases nothing
        await _voiced()
        assert said == [] and speech.state == sp.PENDING
        await actuator.request({"cmd": "app_launch", "path": "/System/Applications/TextEdit.app"})
        assert speech.state == sp.CLEARED                         # decided with the act...
        await _voiced()
        assert said == ["Opening TextEdit and typing that."]      # ...and said without the act waiting for it
        await actuator.request({"cmd": "key", "name": "n"})
        await _voiced()
        assert said == ["Opening TextEdit and typing that."]      # once
        await speech.ahead("Typing it now.")
        assert said[-1] == "Typing it now."                       # cleared: later lines at once


async def test_a_refused_act_releases_nothing_so_a_refused_step_is_never_announced():
    speech, said = gate()
    with sp.bound(speech):
        sp.arm()
        await speech.ahead("Typing your note now.")
        refused = _actuator({"ok": False, "error": "the screen is locked (or that cannot be told), so nothing was typed"})
        reply = await refused.request({"cmd": "type_unicode", "text": "milk"})
        await _voiced()
        assert reply["ok"] is False and said == [] and speech.state == sp.PENDING
        sp.withhold("refused")
        assert speech.dropped == ["Typing your note now."]
        await _actuator({"ok": True}).request({"cmd": "key", "name": "escape"})
        await _voiced()
        assert said == [] and speech.state == sp.WITHHELD         # asked about or refused: an act does not un-refuse it


async def test_an_open_through_the_fallback_releases_too(monkeypatch):
    from backend.core import desktop_open as d
    from backend.ghost_hands import installed_apps

    monkeypatch.setattr(installed_apps, "find", lambda name: None)

    async def run(argv, timeout):
        return 0, ""
    monkeypatch.setattr(d, "_run", run)
    speech, said = gate()
    with sp.bound(speech):
        sp.arm()
        await speech.ahead("Opening WhatsApp.")
        out = await d._open_app_macos("WhatsApp")
        await _voiced()
    assert out.ok and said == ["Opening WhatsApp."]


async def test_an_act_never_waits_for_the_voice():
    """The voice may be busy with a reply still being spoken: the act's
    result goes back at once, and the line is said when the voice is free."""
    free = asyncio.Event()
    said: List[str] = []

    async def say(text: str) -> None:
        await free.wait()
        said.append(text)
    speech = sp.ActionSpeech(say)
    with sp.bound(speech):
        sp.arm()
        await speech.ahead("Opening TextEdit.")
        reply = await asyncio.wait_for(_actuator({"ok": True}).request({"cmd": "key", "name": "n"}), 1.0)
        assert reply["ok"] is True and said == [] and speech.state == sp.CLEARED
        free.set()
        await _voiced()
        assert said == ["Opening TextEdit."]


async def test_outside_a_turn_an_act_is_just_an_act():
    assert (await _actuator({"ok": True}).request({"cmd": "key", "name": "a"}))["ok"] is True
    await sp.acting()
    sp.watch()
    sp.unwatch()


# -- silence is not left to run --------------------------------------------------------------------

async def test_a_step_that_stays_quiet_after_it_cleared_says_so_once():
    speech, said = gate()
    with sp.bound(speech):
        await speech.cleared()
        speech.watch()
        await asyncio.sleep(0.6)
        assert said == ["Still working on that."] and speech.cues == said        # one cue: not every 0.15 s
        speech.unwatch()


async def test_nothing_is_said_for_a_step_whose_checks_have_not_passed():
    speech, said = gate()
    with sp.bound(speech):
        speech.arm()
        speech.watch()
        await asyncio.sleep(0.4)
        assert said == []                                         # pending: it may yet ask, or refuse
        speech.withhold("asking for approval")
        await asyncio.sleep(0.3)
        assert said == []                                         # asking: "still working" would be a lie
        speech.unwatch()


async def test_a_step_that_clears_late_is_cued_from_then_on():
    speech, said = gate()
    with sp.bound(speech):
        speech.arm()
        speech.watch()
        await asyncio.sleep(0.3)                                  # long quiet already, and not approved
        assert said == []
        await speech.acting()                                     # its first act went through
        await asyncio.sleep(0.1)
        assert said == ["Still working on that."]                 # already quiet past the mark: said now
        speech.unwatch()


@pytest.mark.parametrize("ending", ["unwatch", "block ends", "step replaced"])
async def test_the_cue_is_never_said_after_the_step_has_ended(ending):
    speech, said = gate()
    with sp.bound(speech):
        await speech.cleared()
        speech.watch()
        await asyncio.sleep(0.05)
        if ending == "unwatch":
            speech.unwatch()
        elif ending == "step replaced":
            speech.arm()                                          # the next step: not cleared
            speech.watch()
    if ending != "block ends":
        pass
    await asyncio.sleep(0.4)
    assert said == []


async def test_a_turn_the_user_stopped_gets_no_late_cue():
    speech, said = gate()
    with cc.cancel_scope("audiod-stopped-1"):
        with sp.bound(speech):
            await speech.cleared()
            speech.watch()
            cc.cancel_command("audiod-stopped-1", cc.REASON_BARGE_IN)
            await asyncio.sleep(0.4)
            assert said == []


async def test_the_quiet_is_measured_from_when_jarviss_voice_last_ended():
    speech, said = gate()
    async with tt.turn("audiod-quiet-1", text="open text edit"):
        with sp.bound(speech):
            await speech.cleared()
            tt.line_sent("audiod-quiet-1")                        # a line is handed to the voice...
            tt.line_started("audiod-quiet-1#1")
            assert tt.sound() == (tt.SOUNDING, 0.0)
            speech.watch()
            await asyncio.sleep(0.4)
            assert said == []                                     # ...and is still being said: nothing over it
            tt.line_finished("audiod-quiet-1#1")
            how, quiet = tt.sound()
            assert how == tt.QUIET and quiet < 0.1
            await asyncio.sleep(0.08)
            assert said == []                                     # not straight after it, either
            await asyncio.sleep(0.3)
            assert said == ["Still working on that."]


async def test_a_line_the_voice_did_not_take_is_not_waited_for():
    async with tt.turn("audiod-quiet-2"):
        tt.line_sent("audiod-quiet-2")
        assert tt.sound()[0] == tt.SOUNDING
        tt.line_not_taken("audiod-quiet-2")
        assert tt.sound()[0] == tt.QUIET
        assert await tt.sound_changes(0.05) is False              # nothing changes: the time passes
    assert tt.sound() == (tt.UNTRACED, 0.0)


def test_the_cue_and_its_delay_are_settings(monkeypatch):
    monkeypatch.setenv("JARVIS_PROGRESS_CUE_AFTER_S", "2.5")
    monkeypatch.setenv("JARVIS_PROGRESS_CUE", "One moment.")
    assert sp.quiet_after_s() == 2.5 and sp.progress_cue() == "One moment."
    monkeypatch.setenv("JARVIS_PROGRESS_CUE_AFTER_S", "0")
    speech, _ = gate()
    speech.watch()
    assert speech._watching is None                               # 0: never
    monkeypatch.delenv("JARVIS_PROGRESS_CUE_AFTER_S")
    assert sp.quiet_after_s() == 1.8


# -- the deep brain's steps use it ---------------------------------------------------------------

def test_every_step_is_watched_and_released_by_the_same_contract():
    import inspect

    from backend.core import voice_deep_brain as vdb

    source = inspect.getsource(vdb)
    before = source[source.index("action_speech.arm()"):source.index('task.emit("step_started"')]
    assert "action_speech.watch()" in before and "await action_speech.cleared()" in before
    after = source[source.index("async def after_step"):]
    assert after.index("action_speech.unwatch()") < after.index("rec = self._rec(index)")


async def test_the_cue_is_in_the_turns_trace_as_the_watchdogs():
    """What reads the reply later tells a line said DURING the work from the answer."""
    speech, said = gate()
    async with tt.turn("audiod-cue-1", text="look at my screen"):
        with sp.bound(speech):
            await speech.cleared()
            speech.watch()
            await asyncio.sleep(0.4)
        kept = tt.as_record(tt._of("audiod-cue-1"))["feedback"]
    assert said == ["Still working on that."]
    assert [(c["stage"], c["said"], c["text"]) for c in kept] == [(sp.WORKING, True, said[0])]
