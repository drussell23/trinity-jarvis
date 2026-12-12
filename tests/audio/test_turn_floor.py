"""The words so far say whether the user still holds the floor -- and JARVIS
never starts speaking over a user who does.

2026-11-17, live: a breath after "and" or "even though" ended the turn, the
fragment was answered, and JARVIS spoke while the user was still finishing
the sentence. The daemon now reads its own transcript at the moment it
decides a turn has ended (JARVISAudio/TurnClause.swift), with words the
backend sends it (backend/voice/turn_lexicon.py); and a line of Daniel's
waits while an utterance of the user's is under way.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any, Dict, List

import pytest

from backend.audio import mac_audio_link as mal
from backend.voice import turn_lexicon as tl
from tests.audio.test_mac_audio_link import _collect, _wait_for, offline_daemon, rundir  # noqa: F401 -- fixtures

pytestmark = pytest.mark.native("jarvis-audiod")


# -- the lexicon -----------------------------------------------------------------------------------

def test_the_shipped_lexicon_builds_with_the_assistants_names_among_the_leading_words():
    lex = tl.build()
    assert lex is not None and lex["schema"] == tl.SCHEMA
    assert {"jarvis", "karen"} <= set(lex["leading"])                     # from agent_registry, not the file
    strengths = {h["class"]: h["strength"] for h in lex["dangling_heads"]}
    assert strengths["conjunction"] == "hold" and strengths["auxiliary"] == "extend"
    assert all(o["strength"] in tl.STRENGTHS for o in lex["openers"])
    assert any(o["opens"] == "not only" and o["resolved_by"] == ["but"] for o in lex["openers"])


def test_phrases_are_written_the_way_the_transcript_spells_them():
    lex = tl.build({"schema": tl.SCHEMA, "openers": [{"opens": "Even  Though,", "resolved_by": ["BUT"]}],
                    "dangling_heads": {"x": {"strength": "hold", "words": ["And", "and", "", 3]},
                                       "bad": {"strength": "maybe", "words": ["the"]},
                                       "none": {"strength": "hold", "words": []}},
                    "leading": ["Um"]})
    assert lex["openers"] == [{"opens": "even though", "resolved_by": ["but"], "strength": "extend"}]
    assert lex["dangling_heads"] == [{"class": "x", "strength": "hold", "words": ["and", "3"]}]
    assert "um" in lex["leading"]


@pytest.mark.parametrize("content", ["not json", json.dumps({"schema": "turn_lexicon.0"}), json.dumps([1])])
def test_a_missing_or_foreign_lexicon_is_none_and_turns_end_on_sound(tmp_path, monkeypatch, content):
    path = tmp_path / "lex.json"
    path.write_text(content)
    monkeypatch.setenv("JARVIS_TURN_LEXICON_PATH", str(path))
    assert tl.build() is None
    monkeypatch.setenv("JARVIS_TURN_LEXICON_PATH", str(tmp_path / "absent.json"))
    assert tl.build() is None


def test_it_is_sent_only_when_the_daemon_holds_another():
    sent: List[Any] = []

    async def send(lexicon, digest):
        sent.append(digest)
        return True
    sync = tl.TurnLexiconSync(send, load=lambda: {"schema": tl.SCHEMA, "openers": [], "dangling_heads": [],
                                                  "leading": []})

    async def frames():
        await sync.handle("status", {"turn_lexicon": {"digest": None, "active": False}})     # a fresh daemon
        await sync.handle("status", {"turn_lexicon": {"digest": sync.digest, "active": True}})
        await sync.handle("status", {})                                                     # an older daemon
        await sync.handle("speech_start", {"turn_lexicon": {"digest": "x"}})
        await sync.handle("status", {"turn_lexicon": {"digest": "another"}})                # restarted, other
    asyncio.run(frames())
    assert sent == [sync.digest, sync.digest] and sync.sends == 2


def test_no_lexicon_sends_nothing():
    sent: List[Any] = []

    async def send(lexicon, digest):
        sent.append(digest)
        return True
    asyncio.run(tl.TurnLexiconSync(send, load=lambda: None).handle("status", {"turn_lexicon": {"digest": None}}))
    assert sent == []


# -- the real daemon (offline) ---------------------------------------------------------------------

async def _listening(link: mal.AudioDaemonLink, got: List[Any], timeout: float = 10) -> None:
    """Until the daemon reports its ears running (``state: listening``)."""
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if any(f.type == "status" and f.payload.get("state") == "listening" for f in got):
            return
        await link.request_status()
        await asyncio.sleep(0.1)
    raise AssertionError("the daemon never reported listening")


def test_the_daemon_takes_the_lexicon_and_says_it_holds_it(offline_daemon: Any) -> None:
    rundir_, _proc = offline_daemon

    async def go() -> None:
        link = mal.AudioDaemonLink(path=rundir_ / "audiod.sock", config=dict)
        got = _collect(link)
        await link.start()
        assert await link.wait_connected(10)
        await _listening(link, got)                                        # its ears exist: "active" is theirs
        lex = tl.build()
        assert await link.set_turn_lexicon(lex, tl.digest_of(lex))
        end = asyncio.get_running_loop().time() + 5
        held: Dict[str, Any] = {}
        while asyncio.get_running_loop().time() < end and not held.get("active"):
            await asyncio.sleep(0.05)
            held = next((f.payload.get("turn_lexicon") or {} for f in reversed(got) if f.type == "status"), {})
        assert held["active"] is True and held["digest"] == tl.digest_of(lex)
        assert held["openers"] == len(lex["openers"]) and held["head_classes"] == len(lex["dangling_heads"])
        await link._send({"type": "turn_lexicon", "lexicon": {"schema": "turn_lexicon.0"}, "digest": "x"})
        err = await _wait_for(got, "error", 5)
        assert err.payload["code"] == "bad_turn_lexicon"
        await link.close()
    asyncio.run(go())


def test_daniel_never_starts_a_line_while_the_user_holds_the_floor(offline_daemon: Any) -> None:
    rundir_, _proc = offline_daemon

    async def go() -> None:
        link = mal.AudioDaemonLink(path=rundir_ / "audiod.sock", config=dict)
        got = _collect(link)
        await link.start()
        assert await link.wait_connected(10)
        await _listening(link, got)
        loop = asyncio.get_running_loop()
        await link._send({"type": "test_inject_speech", "seconds": 1.5, "amplitude": 0.1})
        await _wait_for(got, "speech_start", 5)
        began = loop.time()
        await link.speak("r-floor", "Here is what I found.")
        await link.speak("r-next", "And one more thing.")                  # queued behind it, also waiting
        waiting = await _wait_for(got, "speech_waiting", 5)
        assert waiting.payload["request_id"] == "r-floor" and waiting.payload["reason"] == "user_holds_floor"
        started = await _wait_for(got, "speech_started", 10)
        # It waited out the user's 1.5 s of speech: it began only once their
        # turn's end was decided (the floor given back), never over them.
        assert started.payload["request_id"] == "r-floor" and loop.time() - began >= 1.2
        await _wait_for(got, "turn_end", 10)
        order = [f.type for f in got]
        assert order.index("speech_waiting") < order.index("speech_started")
        assert order.count("speech_waiting") == 1                           # said once
        await link.close()
    asyncio.run(go())
