"""The voice loop tells the recogniser's list what it is doing, and reads an unsure app name where a command names one."""
from __future__ import annotations

import asyncio
import inspect
import time
from typing import Any, Dict, List

from backend.audio import mac_voice_loop as mvl


def _loop() -> mvl.VoiceLoop:
    async def speak(key: str, text: str) -> bool:
        return True
    return mvl.VoiceLoop(speak=speak)


def test_engagement_says_whether_a_conversation_is_under_way_and_when_it_ends_by_time():
    vl = _loop()
    assert vl.engagement() == (False, None)
    vl._followup_until = time.monotonic() + 5.0
    engaged, lapses = vl.engagement()
    assert engaged is True and 4.0 < lapses <= 5.0
    vl._running.add("cmd")
    assert vl.engagement() == (True, None)                             # a running command ends by an event, not a clock
    vl._running.clear()
    vl._speaking.add("line")
    assert vl.engagement() == (True, None)
    vl._speaking.clear()
    vl._followup_until = time.monotonic() - 0.1
    assert vl.engagement() == (False, None) and vl.engaged() is False


def test_engagement_and_engaged_agree():
    vl = _loop()
    for setup in (lambda: None, lambda: vl._running.add("c"), lambda: vl._running.clear(),
                  lambda: setattr(vl, "_followup_until", time.monotonic() + 1)):
        setup()
        assert vl.engagement()[0] == vl.engaged()


def test_the_loop_hands_the_registry_its_engagement():
    source = inspect.getsource(mvl.install)
    assert "install_asr_context(link, engagement=loop.engagement)" in source


def test_the_weight_rides_in_the_links_one_configuration():
    """The daemon rebuilds its whole config from each "configure": the weight
    is added to what the link already sends, never sent alone."""
    from backend.voice import asr_context

    class Link:
        def __init__(self) -> None:
            self.handlers: Dict[str, List[Any]] = {}
            self._config = lambda: {"JARVIS_AUDIOD_AEC_MODE": "auto"}
            self.sent: List[Dict[str, Any]] = []

        def on(self, kind: str, handler: Any) -> None:
            self.handlers.setdefault(kind, []).append(handler)

        async def _send(self, frame: Dict[str, Any]) -> bool:
            self.sent.append(frame)
            return True
    link = Link()
    reg = asr_context.install(link, engagement=lambda: (False, None))
    assert reg.tiered() and reg.state() == "wake_only_idle"
    assert asyncio.run(reg._set_weight(0.5)) is True
    assert link.sent[-1] == {"type": "configure", "config": {"JARVIS_AUDIOD_AEC_MODE": "auto",
                                                             "JARVIS_AUDIOD_STT_BIAS_WEIGHT": "0.5"}}
    assert link._config()["JARVIS_AUDIOD_STT_BIAS_WEIGHT"] == "0.5"            # a reconnect sends it too
    asyncio.run(reg._set_weight(9))
    assert link._config() == {"JARVIS_AUDIOD_AEC_MODE": "auto", "JARVIS_AUDIOD_STT_BIAS_WEIGHT": "9"}


def test_a_turn_is_rescored_before_anything_reads_its_words(monkeypatch):
    from backend.voice import app_rescoring
    seen: List[Any] = []

    def apply(payload: Any) -> Any:
        seen.append(payload["text"])
        return {**payload, "text": ""}                                 # nothing left to run: the turn ends there
    monkeypatch.setattr(app_rescoring, "apply", apply)
    vl = _loop()
    asyncio.run(vl._on_turn({"text": "move finest to your display", "utterance_id": "u1"}))
    assert seen == ["move finest to your display"] and vl.turns == []
    source = inspect.getsource(mvl.VoiceLoop._on_turn)
    assert source.index("app_rescoring.apply(payload)") < source.index('str(payload.get("text")')
