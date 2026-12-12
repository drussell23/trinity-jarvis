"""A turn answered on the Engine is heard as one answered on the Mac.

The Body/Engine relay forwarded a list of daemon events of its own, and it
had drifted from what the voice loop acts on: no partial transcript crossed,
nor an onset, a soft pause or a resume. A held onset whose words only
acknowledge ("uh-huh" while JARVIS speaks) was read by its words on the Mac
and had no words on the Engine -- so the Engine stopped JARVIS for it. The
relay now forwards every event the voice loop handles (``mac_voice_loop.EVENTS``)
less what may not leave the Mac.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import types
from typing import Any, List, Set, Tuple

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.audio import voice_link_relay as vr
from backend.audio.mac_audio_link import Frame
from tests.audio.test_mac_voice_loop import Proc, loop_with
from tests.audio.test_voice_link_relay import DaemonLink, Session


def _dispatched(function: Any) -> Set[str]:
    """Every event kind an ``if kind == ...`` / ``elif kind in (...)`` chain names."""
    kinds: Set[str] = set()
    for node in ast.walk(ast.parse(inspect.getsource(function).strip().replace("\n    ", "\n"))):
        if isinstance(node, ast.Compare) and isinstance(node.left, ast.Name) and node.left.id == "kind":
            for right in node.comparators:
                values = right.elts if isinstance(right, (ast.Tuple, ast.List, ast.Set)) else [right]
                kinds |= {v.value for v in values if isinstance(v, ast.Constant) and isinstance(v.value, str)}
    return kinds


def test_the_voice_loop_declares_exactly_the_events_it_acts_on() -> None:
    assert _dispatched(mvl.VoiceLoop.handle) == set(mvl.EVENTS)


def test_the_relay_forwards_every_one_of_them_but_the_users_raw_voice() -> None:
    assert vr.FORWARDED == mvl.EVENTS - vr.BODY_ONLY
    assert vr.BODY_ONLY <= mvl.EVENTS                                   # nothing withheld that is not an event
    assert "voice_sample_processed" in vr.BODY_ONLY
    for needed in ("transcript_partial", "speech_start", "soft_pause", "soft_resume", "turn_end", "barge_in_candidate"):
        assert needed in vr.FORWARDED, needed


def test_a_partial_and_a_soft_pause_cross_and_the_raw_voice_does_not() -> None:
    async def go() -> List[Any]:
        session = Session()
        body = vr.BodyVoiceRelay(session, DaemonLink())
        await body._from_daemon(Frame(1, 1, {"type": "transcript_partial", "utterance_id": "b1", "text": "Uh-huh"}))
        await body._from_daemon(Frame(1, 2, {"type": "soft_pause", "edge_id": "e1", "paused": True,
                                             "pause_fade_ms": 15}))
        await body._from_daemon(Frame(1, 3, {"type": "voice_sample_processed", "utterance_id": "b1"}, b"\x00" * 64))
        await body._from_daemon(Frame(1, 4, {"type": "no_such_event"}))
        return session.sent
    sent = asyncio.run(go())
    assert [f["voice"]["type"] for f in sent] == ["transcript_partial", "soft_pause"]
    assert sent[0]["voice"]["payload"]["text"] == "Uh-huh" and "wav_b64" not in sent[0]["voice"]


def _held_over_the_relay(owner: Any, partial: str) -> Tuple[List[Tuple[str, str, str]], Any]:
    """A held onset read on the Engine, its partial transcript sent by the Mac's daemon."""
    async def go() -> Tuple[List[Tuple[str, str, str]], Any]:
        session, daemon_side = Session(), Session()
        body = vr.BodyVoiceRelay(daemon_side, DaemonLink())
        engine = vr.EngineVoiceRelay(session, processor=Proc())

        async def matcher(_audio: Any) -> Any:
            return types.SimpleNamespace(owner=owner, reason="test", drop_turn=False)
        engine.loop._matcher = matcher
        if partial:
            await body._from_daemon(Frame(1, 1, {"type": "transcript_partial", "utterance_id": "b1", "text": partial}))
        for frame in daemon_side.sent:
            await engine.handle(frame["voice"])
        await engine.loop._on_candidate({"utterance_id": "b1", "barge_id": "b1", "stop": "pending"}, b"")
        verdicts = [(f["voice"]["barge_id"], f["voice"]["decision"], f["voice"]["speaker"]) for f in session.sent
                    if f["voice"]["type"] == "barge_in_verdict"]
        return verdicts, engine.loop
    return asyncio.run(go())


def _held_on_the_mac(owner: Any, partial: str) -> List[Tuple[str, str, str]]:
    async def go() -> List[Tuple[str, str, str]]:
        async def matcher(_audio: Any) -> Any:
            return types.SimpleNamespace(owner=owner, reason="test", drop_turn=False)
        loop, _ = loop_with(Proc(), matcher=matcher)
        sent: List[Tuple[str, str, str]] = []

        async def verdict(barge_id: str, decision: str, speaker: str) -> bool:
            sent.append((barge_id, decision, speaker))
            return True
        loop.barge_verdict = verdict
        if partial:
            await loop.handle("transcript_partial", {"utterance_id": "b1", "text": partial})
        await loop._on_candidate({"utterance_id": "b1", "barge_id": "b1", "stop": "pending"}, b"")
        return sent
    return asyncio.run(go())


@pytest.mark.parametrize("owner, partial", [(True, "Uh-huh"), (True, "mm-hmm right"), (None, "yeah"),
                                            (True, "wait stop"), (True, ""), (False, "wait")])
def test_a_held_onset_gets_the_same_verdict_over_the_relay_as_on_the_mac(owner: Any, partial: str) -> None:
    """Keep speaking through an "uh-huh" on both paths; stop for a request on both."""
    over_the_relay, engine_loop = _held_over_the_relay(owner, partial)
    assert over_the_relay == _held_on_the_mac(owner, partial)
    if partial == "Uh-huh":
        assert over_the_relay == [("b1", "resume", "owner")]
        assert engine_loop.acknowledgements == {"jarvis_kept_speaking": 1}


def test_the_log_says_how_each_ramp_went(caplog: pytest.LogCaptureFixture) -> None:
    """What the operator reads in a live run: the stop, the pause and the
    resume each say whether the voice faded, and over how long."""
    import logging

    async def go() -> None:
        loop, _ = loop_with(Proc())
        await loop.handle("soft_pause", {"edge_id": "e1", "paused": True, "pause_fade_ms": 15, "pause_latency_ms": 0.4})
        await loop.handle("soft_resume", {"edge_id": "e1", "reason": "not_owner", "resumed": True,
                                          "resume_fade_ms": 15, "paused_ms": 220})
        await loop.handle("soft_pause", {"edge_id": "e2", "paused": True, "pause_fade_ms": 0})
        await loop.handle("soft_resume", {"edge_id": "e2", "reason": "watchdog", "resumed": True})
    with caplog.at_level(logging.INFO, logger="JARVIS.MacVoiceLoop"):
        asyncio.run(go())
    said = [r.getMessage() for r in caplog.records if r.name == "JARVIS.MacVoiceLoop"]
    assert any("paused in 0.400 ms; the voice faded out over 15.000 ms" in s for s in said), said
    assert any("not_owner; the voice faded in over 15.000 ms" in s for s in said), said
    assert any("paused in" in s and "the voice was cut" in s for s in said), said
    assert any("watchdog; the voice came back at once" in s for s in said), said
    assert mvl._ramp_said(True, "faded", "cut") == "cut"                 # a flag is not a length
