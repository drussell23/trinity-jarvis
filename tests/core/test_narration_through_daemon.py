"""Narration goes through the audio daemon once it is up (live fix #7d).

2026-11-25: a boot line's ``say`` (pid 35673) outlived its kernel by 12 hours.
The orchestrator's queue spoke every line -- startup lines included -- with
``say`` + ``afplay``, a second voice beside the daemon's. Now a line goes to
jarvis-audiod first (``mac_audio_daemon.speak``: the one mouth, which waits
while the user holds the floor), and only a line the daemon cannot take --
before it is attached, or where there is none -- uses the bounded local paths.

The daemon helper's wait is the line's own bound (``speech_bound_s``), known
before the line is sent; a line that went to the daemon is never said again.
Nothing here plays audio: the link and the local paths are stand-ins.
"""
from __future__ import annotations

import asyncio
import time
import types
from datetime import datetime
from typing import Any, Dict, List

import pytest

from backend.audio import mac_audio_daemon as mad
from backend.core import operator_presence, policy_file
from backend.core.supervisor import unified_voice_orchestrator as uvo

POLICY = {"bound_floor_s": 0.2, "bound_margin": 1.0, "default_rate_wpm": 600.0, "gate_wait_max_s": 0.3}


@pytest.fixture
def policy(monkeypatch):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: dict(POLICY) if name == "speech" else real(name))
    return POLICY


def _line(text: str, topic: Any) -> uvo.VoiceMessage:
    return uvo.VoiceMessage(text=text, priority=uvo.VoicePriority.MEDIUM, source=uvo.VoiceSource.STARTUP,
                            created_at=datetime.now(), topic=topic)


def _orchestrator(monkeypatch, *, daemon: bool, gate: str = "") -> Dict[str, List[str]]:
    """A real orchestrator whose two local paths and the daemon are recorded."""
    orch = uvo.UnifiedVoiceOrchestrator()
    orch._is_macos = True
    orch.config.enabled = True
    heard: Dict[str, List[str]] = {"daemon": [], "afplay": [], "say": []}

    async def through_daemon(text: str, **_: Any) -> bool:
        if daemon:
            heard["daemon"].append(text)
        return daemon

    async def afplay(text: str) -> None:
        heard["afplay"].append(text)

    async def say(text: str) -> None:
        heard["say"].append(text)
    monkeypatch.setattr(mad, "speak", through_daemon)
    monkeypatch.setattr(orch, "_execute_say_via_afplay", afplay)
    monkeypatch.setattr(orch, "_execute_say", say)
    monkeypatch.setattr(operator_presence, "speech_gate", lambda urgent=False: gate)
    heard["orch"] = orch                                  # type: ignore[assignment]
    return heard


@pytest.mark.parametrize("topic", [uvo.SpeechTopic.STARTUP, uvo.SpeechTopic.GENERAL])
def test_with_the_daemon_up_every_line_is_said_through_it_and_never_by_say(monkeypatch, policy, topic):
    heard = _orchestrator(monkeypatch, daemon=True)
    asyncio.run(heard["orch"]._speak_message(_line("Loading intelligence layer.", topic)))
    assert heard["daemon"] == ["Loading intelligence layer."] and heard["afplay"] == [] and heard["say"] == []


def test_before_the_daemon_is_up_a_startup_line_uses_the_bounded_local_path(monkeypatch, policy):
    heard = _orchestrator(monkeypatch, daemon=False)
    orch = heard["orch"]
    asyncio.run(orch._speak_message(_line("Loading intelligence layer.", uvo.SpeechTopic.STARTUP)))
    asyncio.run(orch._speak_message(_line("Ready.", uvo.SpeechTopic.GENERAL)))
    assert heard["daemon"] == [] and heard["afplay"] == ["Loading intelligence layer."] and heard["say"] == ["Ready."]


def test_a_muted_line_never_reaches_the_daemon(monkeypatch, policy):
    heard = _orchestrator(monkeypatch, daemon=True, gate="muted")
    asyncio.run(heard["orch"]._speak_message(_line("Loading intelligence layer.", uvo.SpeechTopic.STARTUP)))
    assert heard["daemon"] == heard["afplay"] == heard["say"] == []


def test_with_the_voice_switched_off_nothing_is_said_anywhere(monkeypatch, policy):
    heard = _orchestrator(monkeypatch, daemon=True)
    heard["orch"].config.enabled = False
    asyncio.run(heard["orch"]._speak_message(_line("Loading intelligence layer.", uvo.SpeechTopic.STARTUP)))
    assert heard["daemon"] == heard["afplay"] == heard["say"] == []


def test_a_daemon_that_fails_is_not_the_lines_end(monkeypatch, policy):
    """The seam raising is a line not said there: the local path says it."""
    heard = _orchestrator(monkeypatch, daemon=False)

    async def broken(text: str, **_: Any) -> bool:
        raise RuntimeError("link gone")
    monkeypatch.setattr(mad, "speak", broken)
    asyncio.run(heard["orch"]._speak_message(_line("Loading intelligence layer.", uvo.SpeechTopic.STARTUP)))
    assert heard["afplay"] == ["Loading intelligence layer."]


# -- the daemon helper -------------------------------------------------------------------------

class Link:
    """The daemon link: takes lines, sends no end event unless told."""

    def __init__(self, *, connected: bool = True, accepts: bool = True, end: str = ""):
        self.connected, self.accepts, self.end = connected, accepts, end
        self.sent: List[str] = []
        self.handlers: Dict[str, List[Any]] = {}

    def on(self, kind: str, handler: Any) -> None:
        self.handlers.setdefault(kind, []).append(handler)

    def off(self, kind: str, handler: Any) -> None:
        if handler in self.handlers.get(kind, []):           # as the real link: a handler not there is fine
            self.handlers[kind].remove(handler)

    async def speak(self, key: str, text: str) -> bool:
        self.sent.append(text)
        if self.accepts and self.end:
            for h in list(self.handlers.get(self.end, [])):
                h(types.SimpleNamespace(type=self.end, payload={"request_id": key}))
        return self.accepts


def _attached(monkeypatch, link: Link) -> Link:
    monkeypatch.setattr(mad, "_SUPERVISOR", types.SimpleNamespace(link=link))
    return link


def test_the_wait_is_the_lines_own_bound_render_and_playback(monkeypatch, policy):
    link = _attached(monkeypatch, Link())                 # never says the line ended
    text = "a few words"
    expected = 2 * uvo.speech_bound_s(text=text)
    began = time.monotonic()
    assert asyncio.run(mad.speak(text)) is True
    took = time.monotonic() - began
    assert link.sent == [text] and expected <= took < expected + 1.0


def test_an_end_event_ends_the_wait_at_once(monkeypatch, policy):
    link = _attached(monkeypatch, Link(end="speech_finished"))
    began = time.monotonic()
    assert asyncio.run(mad.speak("a few words")) is True
    assert time.monotonic() - began < 0.5 and link.handlers == {k: [] for k in link.handlers}


def test_a_bound_that_cannot_be_read_sends_nothing(monkeypatch):
    link = _attached(monkeypatch, Link())
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section", lambda name: {} if name == "speech" else real(name))
    assert asyncio.run(mad.speak("a few words")) is False
    assert link.sent == []                                # never sent: the caller's fallback is its only voice


def test_a_line_sent_is_said_whatever_happens_after(monkeypatch, policy):
    """Sent, the daemon says it: a failure while waiting for its end is still
    True, or the caller's fallback would say the line a second time."""
    link = _attached(monkeypatch, Link())

    async def broken_wait(*_: Any, **__: Any) -> None:
        raise RuntimeError("the wait broke")
    monkeypatch.setattr(mad.asyncio, "wait_for", broken_wait)
    assert asyncio.run(mad.speak("a few words")) is True and link.sent == ["a few words"]


@pytest.mark.parametrize("link", [None, Link(connected=False), Link(accepts=False)])
def test_no_daemon_or_one_that_refuses_is_false(monkeypatch, policy, link):
    monkeypatch.setattr(mad, "_SUPERVISOR", types.SimpleNamespace(link=link) if link is not None else None)
    assert asyncio.run(mad.speak("a few words")) is False
