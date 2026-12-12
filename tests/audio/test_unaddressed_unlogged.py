"""Speech that is not for JARVIS is never written down (live 2026-11-27: a
private conversation in the room, and on another night a spoken test code,
went into the supervisor log word for word, because every ignored turn was
logged and narrated with its text).

A turn not addressed to an assistant, and a turn whose speaker is not let
through, are described by their SHAPE only -- how many words, how long, how
far over the room (``mac_voice_loop.unaddressed_shape``): in the log, in the
terminal, in every file a run leaves. A canary phrase said in such a turn is
found nowhere.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.audio import mac_voice_loop as mvl

CANARY = "private cousin chat canary nine nine one two"


# -- the shape ------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text,payload,shape", [
    ("hello there friend", {"speech_ms": 1840, "acoustics": {"snr_db": 7.24}}, "3 words, 1.8 s, 7 dB over the room"),
    ("hello", {}, "1 word"),
    ("", None, "0 words"),
    ("a b", {"speech_ms": 0, "acoustics": {"snr_db": float("nan")}}, "2 words"),
    ("a b", {"speech_ms": float("inf"), "acoustics": {"snr_db": float("-inf")}}, "2 words"),
    ("a b", {"speech_ms": True, "acoustics": {"snr_db": True}}, "2 words"),               # flags, not numbers
    ("a b", {"speech_ms": "900", "acoustics": "x"}, "2 words"),
    ("a b", {"speech_ms": -5, "acoustics": {"snr_db": -3.0}}, "2 words, -3 dB over the room"),
])
def test_a_turn_not_for_jarvis_is_described_by_its_shape_never_its_words(text, payload, shape):
    out = mvl.unaddressed_shape(text, payload)
    assert out == shape
    for word in str(text).split():
        assert word not in out.replace("words", "").replace("word", "")


def test_a_shape_that_cannot_be_read_says_no_more_than_it_can():
    class Odd:
        def get(self, *_a):
            raise RuntimeError("unreadable")
    assert mvl.unaddressed_shape("one two", Odd()) == "2 words"
    assert mvl.unaddressed_shape(None) == "0 words"


# -- nowhere, end to end ---------------------------------------------------------------------------------------

def _files_holding(root: Path, needle: str) -> List[str]:
    found = []
    for path in root.rglob("*"):
        if path.is_file():
            try:
                if needle in path.read_text(errors="ignore"):
                    found.append(str(path))
            except OSError:
                pass
    return found


def test_an_unaddressed_turn_leaves_its_words_nowhere(monkeypatch, caplog, capsys, tmp_path):
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "true")
    monkeypatch.setenv("JARVIS_LOG_DIR", str(tmp_path / "logs"))
    processed: List[str] = []

    class Proc:
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            processed.append(text)
            return {"response": "", "spoken": True}

    async def speak(_key: str, _text: str) -> bool:
        return True

    async def go() -> None:
        loop = mvl.VoiceLoop(speak=speak, processor=Proc())
        await loop.handle("speech_start", {"utterance_id": "u1"})
        await loop.handle("turn_end", {"utterance_id": "u1", "text": CANARY, "speech_ms": 2100,
                                       "acoustics": {"snr_db": 12.0}})
        for _ in range(100):
            await asyncio.sleep(0.01)
    with caplog.at_level(logging.DEBUG):
        asyncio.run(go())
    out = capsys.readouterr()
    assert processed == []                                                  # it was not for JARVIS
    assert "not for JARVIS (8 words, 2.1 s, 12 dB over the room)" in caplog.text
    assert "canary" not in caplog.text and "cousin" not in caplog.text
    assert "canary" not in out.out and "canary" not in out.err
    data = Path(os.environ.get("JARVIS_DATA_DIR", tmp_path))
    for root in {tmp_path, data}:
        assert _files_holding(root, "canary") == []


def test_a_speaker_not_let_through_leaves_their_words_nowhere(monkeypatch, caplog):
    """Asked again or dropped, the words may be anyone's in the room."""
    from backend.core import voice_gate
    narrated: List[str] = []
    monkeypatch.setattr("backend.core.console_view.narrate", lambda text, tone="": narrated.append(text))

    loop = mvl.VoiceLoop(speak=lambda *_a: asyncio.sleep(0, True), processor=None)

    async def sink(*_a):
        return None
    monkeypatch.setattr(loop, "sink_for", lambda command_id: sink)

    async def done():
        return None

    async def go(action):
        await loop._not_admitted("c1", asyncio.ensure_future(done()), action, "rejected at 0.1", CANARY)
    with caplog.at_level(logging.DEBUG):
        asyncio.run(go(voice_gate.TURN_ASK_AGAIN))
        asyncio.run(go(voice_gate.TURN_DROP))
    assert narrated == ["heard, not sure it was you (8 words)", "heard, not for JARVIS (8 words)"]
    assert "canary" not in caplog.text and not any("canary" in n for n in narrated)
