"""What the operator's live enrollment of three microphones found (2026-11-29),
each pinned: impostor evidence recorded without a microphone re-derives every
microphone's print; the operator can re-derive from the evidence already
kept; a turn heard while the print is being stored never begins another
session nor becomes a command; a short first clip is never the only
reference a good sample is refused against; and the status shows each print
the evidence that counts for it, once."""
from __future__ import annotations

import asyncio
import dataclasses
import logging
import types

import numpy as np
import pytest

from backend.core import command_identity as ci
from backend.voice import voiceprint_enrollment as ve
from backend.voice_unlock import adversarial_capture as ac
from backend.voice_unlock import enroll_voiceprint as cli
from backend.voice_unlock import raw_tap_enrollment as rte
from backend.voice_unlock import voice_preparation as vp
from backend.voice_unlock import voiceprint_calibration as cal
from backend.voice_unlock import voiceprint_ledger as vl

from tests.voice.test_raw_tap_enrollment import (  # noqa: F401 -- the shared world
    OWNER, RAW, SPEAKER, progress, vec, world)

MAC = f"{RAW}@built_in:aaaaaaaaaaaa"
PODS = f"{RAW}@bluetooth:bbbbbbbbbbbb"


def _enroll(book, channel, seed, prep=None):
    from backend.voice.voiceprint_enrollment import summarize_voiceprint
    s = summarize_voiceprint([vec(seed + i, OWNER) for i in range(6)], [0.9] * 6)
    prov = {"preprocessing": (prep or vp.current()).stamp()}
    return book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=channel, embedding=s.embedding,
                       stats=s.stats(), provenance=prov)


def _impostors(book, channel, n=600, prep=None):
    return book.append_evidence(vl.EVENT_IMPOSTORS, speaker=vl.ANY_SPEAKER, channel=channel,
                                embeddings=[vec(7000 + i) for i in range(n)],
                                provenance={"basis": "synthetic: test voices",
                                            "preprocessing": (prep or vp.current()).stamp()})


def _state(book, channel):
    return ((book.calibration(SPEAKER, channel) or {}).get("stats") or {})


# ---------------------------------------------------------------- re-derived per microphone

def test_evidence_filed_under_the_client_re_derives_every_microphones_print(world):
    """The 904 system-voice embeddings were filed under the client and only
    the client's own (old) print was re-derived: the three new microphones
    stayed uncalibrated with the evidence sitting in the ledger."""
    book = vl.get_voiceprint_ledger()
    _enroll(book, MAC, 100)
    _enroll(book, PODS, 200)
    _impostors(book, RAW)
    done = cal.recalibrate_channel(RAW)
    assert sorted(done) == sorted([MAC, PODS])
    book = vl.get_voiceprint_ledger()
    assert _state(book, MAC)["n_impostor"] == 600 and _state(book, PODS)["n_impostor"] == 600
    assert _state(book, MAC)["state"] == "calibrated"


def test_a_microphones_own_channel_re_derives_only_its_print(world):
    book = vl.get_voiceprint_ledger()
    _enroll(book, MAC, 100)
    _enroll(book, PODS, 200)
    _impostors(book, MAC)
    assert cal.recalibrate_channel(MAC) == [MAC]
    assert vl.get_voiceprint_ledger().calibration(SPEAKER, PODS) is None


def test_a_client_print_and_its_microphones_are_all_re_derived(world):
    book = vl.get_voiceprint_ledger()
    _enroll(book, RAW, 50)
    _enroll(book, MAC, 100)
    _impostors(book, RAW)
    assert sorted(cal.recalibrate_channel(RAW)) == sorted([RAW, MAC])


def test_a_system_voice_ingest_re_derives_the_microphones(world, tmp_path, monkeypatch, caplog):
    from tests.voice.test_voice_preparation import Embeds, _fake_daemon, samples_of, turn
    book = vl.get_voiceprint_ledger()
    _enroll(book, MAC, 100)
    monkeypatch.setenv("JARVIS_AUDIOD_BINARY", _fake_daemon(tmp_path, samples_of(turn())))
    cal.queue_request(channel=RAW, voices=["v1", "v2", "v3"], phrases=["p", "q"])
    caplog.set_level(logging.INFO, logger="backend.voice_unlock.voiceprint_calibration")
    assert asyncio.run(cal.ingest_impostor_inbox(svc=Embeds())) == 1
    assert _state(vl.get_voiceprint_ledger(), MAC)["n_impostor"] == 1        # re-derived (too few to calibrate)
    # How much of the request the daemon rendered is said, numbers only.
    line = next(r.getMessage() for r in caplog.records if "system voices:" in r.getMessage())
    assert "1 clip(s) embedded of 6 requested, from 1 of 3 voice(s)" in line


def test_the_operator_re_derives_from_the_evidence_already_kept(world, monkeypatch, capsys):
    book = vl.get_voiceprint_ledger()
    _enroll(book, MAC, 100)
    _enroll(book, PODS, 200)
    _impostors(book, RAW)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    assert cli.main(["recalibrate"]) == 0
    out = capsys.readouterr().out
    assert out.count(": calibrated (") == 2 and "600 impostor" in out and "act " in out and "read " in out
    assert cli.main(["recalibrate", "--channel", PODS]) == 0
    out = capsys.readouterr().out
    assert PODS in out and MAC not in out


def test_recalibrate_refuses_off_a_terminal_and_without_a_print(world, monkeypatch, capsys):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: False)
    assert cli.main(["recalibrate"]) == 2
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    assert cli.main(["recalibrate", "--channel", "nowhere"]) == 1
    assert "No operator-enrolled voiceprint" in capsys.readouterr().err


# ---------------------------------------------------------------- one turn at a time

def _slow_store(monkeypatch):
    """persist_voiceprint held open until released: the seconds it takes live."""
    started, release = asyncio.Event(), asyncio.Event()
    real = ve.persist_voiceprint

    async def slow(*a, **k):
        started.set()
        await release.wait()
        return await real(*a, **k)
    monkeypatch.setattr(ve, "persist_voiceprint", slow)
    return started, release


def test_a_turn_heard_while_the_print_is_stored_starts_nothing_and_is_not_a_command(world, monkeypatch, caplog):
    """2026-11-29 20:38:51: the next sentence arrived while the print was
    being stored, found no session, began another from the stage being
    committed ("Carrying on from 100%"). A second accepted turn there could
    have stored the print twice."""
    caplog.set_level(logging.INFO, logger="backend.voice_unlock.raw_tap_enrollment")
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "3")
    g = rte.issue_grant(channel=RAW)
    bridge = rte.get_raw_tap_enrollment()
    turns = [world.turn(s) for s in (1, 4, 5, 6)]
    started, release = _slow_store(monkeypatch)

    async def go():
        for t in turns[:2]:
            assert await bridge.handle_turn(t, "hello", utterance_id=f"u{id(t)}")
        finishing = asyncio.create_task(bridge.handle_turn(turns[2], "the last", utterance_id="last"))
        await started.wait()                               # the print is being stored...
        during = asyncio.create_task(bridge.handle_turn(turns[3], "one more", utterance_id="during"))
        for _ in range(5):
            await asyncio.sleep(0)
        assert not during.done()                           # ...and the next turn waits for it
        release.set()
        return await finishing, await during
    assert asyncio.run(go()) == (True, True)               # both consumed: neither is a command
    begins = [p for p in progress(g.nonce) if p["event"] == "begin"]
    assert len(begins) == 1 and progress(g.nonce)[-1]["event"] == "enrolled"
    assert len([r for r in vl.get_voiceprint_ledger().records() if r["event"] == vl.EVENT_ENROLL]) == 1
    assert ve.get_enrollment_desk().active(RAW) is None
    assert any("was finishing: not a command" in r.getMessage() for r in caplog.records)


def test_turns_are_taken_in_the_order_they_were_heard(world, monkeypatch):
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "6")
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_VOICED_S", "60")
    rte.issue_grant(channel=RAW)
    bridge = rte.get_raw_tap_enrollment()
    desk = bridge.desk()
    real = desk.offer
    gate = asyncio.Event()

    async def offer(client, audio, transcript, **k):
        if k.get("utterance_id") == "first":
            await gate.wait()                               # the first turn is slow to judge
        return await real(client, audio, transcript, **k)
    monkeypatch.setattr(desk, "offer", offer)
    a, b = world.turn(1), world.turn(4)

    async def go():
        t1 = asyncio.create_task(bridge.handle_turn(a, "one", utterance_id="first"))
        await asyncio.sleep(0)
        t2 = asyncio.create_task(bridge.handle_turn(b, "two", utterance_id="second"))
        for _ in range(5):
            await asyncio.sleep(0)
        gate.set()
        await t1
        await t2
    asyncio.run(go())
    assert [s.utterance_id for s in ve.get_enrollment_desk().active(RAW).samples] == ["first", "second"]


def test_after_a_session_ended_by_withdrawal_the_next_turn_is_a_command(world):
    g = rte.issue_grant(channel=RAW)
    bridge = rte.get_raw_tap_enrollment()
    assert asyncio.run(bridge.handle_turn(world.turn(1), "hello"))
    rte.revoke_grant(g.nonce)
    assert asyncio.run(bridge.handle_turn(world.turn(2), "what time is it")) is False
    assert asyncio.run(bridge.handle_turn(world.turn(3), "and the weather")) is False


# ---------------------------------------------------------------- no reference of one

def test_a_short_first_clip_is_never_the_only_reference_and_is_left_out_at_the_end(world):
    """2026-11-29 20:44: a 0.64 s first clip was the whole reference, and
    four full sentences after it were refused as "not the same voice"."""
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "6")
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_VOICED_S", "4")
    g = rte.issue_grant(channel=RAW)
    bridge = rte.get_raw_tap_enrollment()
    stray = vec(990, OWNER, spread=2.5)
    owner = [vec(400 + i, OWNER, 0.4) for i in range(6)]
    assert ve._cosine(owner[0], stray) < ve.consistency_floor()        # the old rule refused them

    async def go():
        assert await bridge.handle_turn(world.turn(1, emb=stray), "hi", utterance_id="stray")
        for i, e in enumerate(owner):
            assert await bridge.handle_turn(world.turn(10 + i, emb=e), "a sentence", utterance_id=f"o{i}")
    asyncio.run(go())
    texts = [p["text"] for p in progress(g.nonce)]
    assert not any("same voice" in t for t in texts)                   # none of the owner's refused
    # At the sixth sample the stray is left out (five remain, one short), and
    # the seventh -- the last owner sentence -- completes the print.
    assert sum("left it out" in t for t in texts) == 1
    assert progress(g.nonce)[-1]["event"] == "enrolled"
    st = vl.get_voiceprint_ledger().channel(SPEAKER, RAW)
    assert st.anchor.stats["samples"] == 6                             # the six owner samples, not the stray
    centre = np.mean(owner, axis=0)
    assert ve._cosine(st.anchor.embedding, centre) > ve._cosine(st.anchor.embedding, stray)


def test_once_the_reference_holds_enough_another_voice_is_refused(world):
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_MIN_SAMPLES", "8")
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_VOICED_S", "60")
    g = rte.issue_grant(channel=RAW)
    bridge = rte.get_raw_tap_enrollment()

    async def go():
        for i in range(2):
            await bridge.handle_turn(world.turn(1 + i), "x", utterance_id=f"a{i}")
        await bridge.handle_turn(world.turn(9, emb=vec(999)), "x", utterance_id="other1")   # 2 collected: taken
        await bridge.handle_turn(world.turn(3), "x", utterance_id="a2")
        await bridge.handle_turn(world.turn(8, emb=vec(998)), "x", utterance_id="other2")   # 4 collected: judged
    asyncio.run(go())
    assert progress(g.nonce)[-1]["code"] == "inconsistent_voice"
    assert "other2" not in [s.utterance_id for s in ve.get_enrollment_desk().active(RAW).samples]


def test_the_reference_size_is_the_policys(monkeypatch):
    from backend.core import policy_file
    monkeypatch.delenv("JARVIS_VOICE_ENROLL_CONSISTENCY_REFERENCE_MIN", raising=False)
    monkeypatch.setattr(policy_file, "section", lambda n: {"consistency_reference_min": 4} if n == "voice_enrollment" else {})
    assert ve.consistency_reference_min() == 4
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_CONSISTENCY_REFERENCE_MIN", "1")
    assert ve.consistency_reference_min() == 1
    monkeypatch.setenv("JARVIS_VOICE_ENROLL_CONSISTENCY_REFERENCE_MIN", "0")
    assert ve.consistency_reference_min() == 1                         # clamped: never zero


def test_with_a_reference_of_one_the_old_refusal_returns(world):
    world.monkeypatch.setenv("JARVIS_VOICE_ENROLL_CONSISTENCY_REFERENCE_MIN", "1")
    g = rte.issue_grant(channel=RAW)
    bridge = rte.get_raw_tap_enrollment()
    asyncio.run(bridge.handle_turn(world.turn(1), "x", utterance_id="a"))
    asyncio.run(bridge.handle_turn(world.turn(2, emb=vec(999)), "x", utterance_id="b"))
    assert progress(g.nonce)[-1]["code"] == "inconsistent_voice"


# ---------------------------------------------------------------- each print its own evidence, once

def _aset(prep, kind, n, device="MacBook Pro Microphone"):
    return vl.AdversarialSet(seq=1, embeddings=np.zeros((n, 4), dtype=np.float32),
                             rows=[{"kind": kind, "device": device, "origin": "live", "snr_db": 30.0}] * n,
                             provenance={"preprocessing": prep.stamp()} if prep is not vp.WHOLE_CLIP else {})


class _View:
    def __init__(self, sets):
        self.sets = sets

    def adversarial(self, speaker, channel, preparation=None):
        return [s for s in self.sets if vp.prepared_like(s.provenance, preparation)]


def test_evidence_prepared_otherwise_is_named_as_not_counting_never_hidden():
    view = _View([_aset(vp.WHOLE_CLIP, vl.ADV_GENUINE_LIVE, 30), _aset(vp.VOICED_SPANS, vl.ADV_REPLAY, 4)])
    lines = ac.evidence_lines(SPEAKER, PODS, view=view, preparation=vp.VOICED_SPANS)
    assert lines[0].endswith(":") and any("replay" in l and "4 row(s)" in l for l in lines[1:-1])
    assert lines[-1].startswith("  not counted for this print (prepared as voiced_spans.v1)")
    assert "genuine_live 30 row(s) prepared as whole_clip.v1" in lines[-1]
    only_old = ac.evidence_lines(SPEAKER, PODS, view=_View([_aset(vp.WHOLE_CLIP, vl.ADV_GENUINE_LIVE, 30)]),
                                 preparation=vp.VOICED_SPANS)
    assert only_old[0].endswith("none yet") and "genuine_live 30" in only_old[1]
    assert ac.evidence_lines(SPEAKER, PODS, view=view) == ac.evidence_lines(SPEAKER, PODS, view=view, preparation=None)
    assert not any("not counted" in l for l in ac.evidence_lines(SPEAKER, PODS, view=view))


def test_status_prints_each_prints_evidence_once(world, monkeypatch, capsys):
    """The operator's status listed every microphone's evidence under the
    client's print and then again under each microphone."""
    book = vl.get_voiceprint_ledger()
    _enroll(book, RAW, 50, prep=vp.WHOLE_CLIP)
    _enroll(book, MAC, 100)
    _enroll(book, PODS, 200)
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    for ch in (RAW, MAC, PODS):
        assert out.count(f"adversarial evidence for {SPEAKER} on {ch}:") == 1


# ---------------------------------------------------------------- the gaps the mutants found

def test_the_render_count_counts_voices_not_clips(world, tmp_path, monkeypatch, caplog):
    """Two clips of ONE voice are two clips from one voice: the log line
    says how many of the requested voices macOS actually had."""
    from tests.voice.test_voice_preparation import Embeds, samples_of, turn
    x = samples_of(turn()).astype("<f4").tobytes()
    body = tmp_path / "clip.f32"
    body.write_bytes(x)
    script = tmp_path / "jarvis-audiod"
    script.write_text(
        "#!/usr/bin/env python3\nimport json, sys\nsys.stdin.read()\n"
        f"b = open({str(body)!r}, 'rb').read()\n"
        "for ph in (0, 1):\n"
        "    sys.stdout.buffer.write((json.dumps({'voice': 'v1', 'name': 'Tone', 'phrase': ph,"
        " 'samples': len(b) // 4, 'rate': 16000}) + '\\n').encode() + b)\n"
        "sys.stdout.buffer.write(b'{\"done\": true}\\n')\n")
    script.chmod(0o755)
    monkeypatch.setenv("JARVIS_AUDIOD_BINARY", str(script))
    caplog.set_level(logging.INFO, logger="backend.voice_unlock.voiceprint_calibration")
    embs, _items = asyncio.run(cal._stream_synthetic({"voices": ["v1", "v2"], "phrases": ["p", "q"]},
                                                     Embeds(), vp.current()))
    assert len(embs) == 2
    line = next(r.getMessage() for r in caplog.records if "system voices:" in r.getMessage())
    assert "2 clip(s) embedded of 4 requested, from 1 of 2 voice(s)" in line


def test_status_asks_each_prints_evidence_in_its_own_preparation(world, monkeypatch, capsys):
    book = vl.get_voiceprint_ledger()
    _enroll(book, RAW, 50, prep=vp.WHOLE_CLIP)
    _enroll(book, PODS, 200, prep=vp.VOICED_SPANS)
    asked = []

    def lines(speaker, channel, view=None, preparation=None):
        asked.append((channel, preparation))
        return []
    monkeypatch.setattr(ac, "evidence_lines", lines)
    assert cli.main(["status"]) == 0
    assert sorted(asked) == sorted([(RAW, vp.WHOLE_CLIP), (PODS, vp.VOICED_SPANS)])
