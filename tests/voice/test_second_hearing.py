"""A second listen, only when the first was unsure (PR D-3).

2026-11-25: "set a reminder for four fifteen" was recognised, twice, as
"jarvis had a reminder for it" (weakest word 0.28). An unsure turn in clear
speech is heard again -- locally, off the loop, bounded, stopped with the
turn -- and a disagreement reaches the brains as two labelled hearings in the
turn's moment tier. A clear turn pays nothing: no thread, no model, no token.
No real model runs here except the one check that the cached model loads
without a download.
"""
from __future__ import annotations

import asyncio
import io
import json
import struct
import time
import types
import wave
from typing import Any, Dict, List

import pytest

from backend.core import command_cancel as cc
from backend.core import command_identity as ci
from backend.core import policy_file
from backend.voice import recognition as rec
from backend.voice import second_hearing as sh

POLICY = {"enabled": True, "low_tail_quantile": 0.2, "min_records": 5, "cold_min_word_confidence": 0.4,
          "min_snr_db": 10, "timeout_s": 0.5, "model": "base", "compute_type": "int8", "beam_size": 1,
          "no_speech_prob_max": 0.6, "compression_ratio_max": 2.4, "language": "en", "working_set_multiple": 2}
CLEAR = {"snr_db": 40.0}


def heard(*words: Any) -> rec.Recognition:
    out = tuple(rec.Word(t, c, c) for t, c in words)
    return rec.Recognition(out, 0.75, min(w.confidence for w in out))


UNSURE = heard(("jarvis", 0.99), ("had", 0.28), ("a", 0.9), ("reminder", 0.95), ("for", 0.8), ("it", 0.4))
SURE = heard(("jarvis", 0.99), ("open", 0.95), ("notes", 0.93))


def wav(seconds: float = 0.5) -> bytes:
    n = int(16000 * seconds)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
        w.writeframes(struct.pack(f"<{n}h", *([1000] * n)))
    return buf.getvalue()


@pytest.fixture(autouse=True)
def _policy(monkeypatch):
    sh.reset_for_tests()
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name, *a, **k: dict(POLICY) if name == "asr_second_hearing" else real(name, *a, **k))
    from backend.voice import recognition_ledger
    monkeypatch.setattr(recognition_ledger, "records", lambda now=None: [])

    async def admitted(found):
        return None                      # admission is the memory authority's (tests/core/test_memory_authority.py)
    monkeypatch.setattr(sh, "admit", admitted)
    yield
    sh.reset_for_tests()


# -- the gate ----------------------------------------------------------------------------------

def test_a_sure_turn_is_not_heard_again():
    assert sh.gate(SURE, CLEAR).escalate is False and sh.gate(SURE, CLEAR).reason == "sure"


def test_an_unsure_turn_in_clear_speech_is_heard_again():
    g = sh.gate(UNSURE, CLEAR)
    assert g.escalate and g.threshold == 0.4                    # the cold value: no kept turns yet


@pytest.mark.parametrize("acoustics", [{}, {"snr_db": 5.0}, {"snr_db": "loud"}])
def test_speech_not_clear_of_the_room_is_not_heard_again(acoustics):
    assert sh.gate(UNSURE, acoustics).escalate is False


def test_no_evidence_and_a_switched_off_policy_hear_nothing_again():
    assert sh.gate(None, CLEAR).escalate is False
    assert sh.gate(UNSURE, CLEAR, dict(POLICY, enabled=False)).escalate is False


def test_unsure_is_the_owners_own_low_tail_once_enough_turns_are_kept():
    records = [{"min_word_confidence": v} for v in (0.2, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.97, 0.98, 0.99)]
    assert sh.unsure_below(POLICY, records) == 0.5                # the 20th percentile of ten kept turns
    assert sh.unsure_below(POLICY, records[:4]) == 0.4            # fewer than min_records: the cold value
    # A user whose weakest words are usually low is not re-heard on every turn.
    low_voice = [{"min_word_confidence": v} for v in (0.1, 0.15, 0.2, 0.22, 0.25)]
    assert sh.gate(UNSURE, CLEAR, POLICY, low_voice).escalate is False


@pytest.mark.parametrize("bad", [{}, dict(POLICY, low_tail_quantile=1.5), dict(POLICY, timeout_s=0),
                                 dict(POLICY, compression_ratio_max=1), dict(POLICY, min_records=0)])
def test_a_policy_that_does_not_hold_hears_nothing_again(monkeypatch, bad):
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda name, *a, **k: dict(bad) if name == "asr_second_hearing" else real(name, *a, **k))
    assert sh.policy() is None and sh.gate(UNSURE, CLEAR).escalate is False


def test_the_shipped_policy_holds_the_section(monkeypatch):
    monkeypatch.undo()
    sh.reset_for_tests()
    assert sh.policy() is not None


# -- the second listen -------------------------------------------------------------------------

def test_a_clear_turn_pays_nothing(monkeypatch):
    def never(*_: Any) -> Any:
        raise AssertionError("a clear turn was heard again")
    monkeypatch.setattr(sh, "listen", never)
    began = time.monotonic()
    out = asyncio.run(sh.hear(SURE, CLEAR, wav()))
    assert out.escalated is False and out.hearing is None and time.monotonic() - began < 0.05
    assert out.metrics() == {"escalated": False, "second_pass_won": False, "nbest_injected": False}


def test_two_hearings_that_disagree_are_both_told_labelled(monkeypatch):
    monkeypatch.setattr(sh, "listen", lambda w, f: ("set a reminder for four fifteen", 0.81))
    out = asyncio.run(sh.hear(UNSURE, CLEAR, wav()))
    assert out.escalated and out.hearing is not None and not out.hearing.agree
    note = out.hearing.note()
    assert '"jarvis had a reminder for it"' in note and '"set a reminder for four fifteen"' in note
    assert '"had", at 28%' in note and "ask the user which they meant" in note
    assert out.metrics() == {"escalated": True, "second_pass_won": True, "nbest_injected": True}


def test_two_hearings_that_agree_tell_nothing(monkeypatch):
    monkeypatch.setattr(sh, "listen", lambda w, f: ("Jarvis, had a reminder for it.", 0.9))
    out = asyncio.run(sh.hear(UNSURE, CLEAR, wav()))
    assert out.escalated and out.hearing is not None and out.hearing.agree and out.hearing.note() == ""
    assert out.metrics()["nbest_injected"] is False


def test_a_less_sure_second_hearing_is_told_but_does_not_win(monkeypatch):
    monkeypatch.setattr(sh, "listen", lambda w, f: ("had a remainder for it", 0.1))
    out = asyncio.run(sh.hear(UNSURE, CLEAR, wav()))
    assert out.hearing is not None and out.hearing.note() and not out.hearing.second_won


def test_a_listen_past_its_timeout_leaves_the_first_hearing(monkeypatch):
    def slow(w, f):
        time.sleep(2)
        return ("never seen", 0.9)
    monkeypatch.setattr(sh, "listen", slow)

    async def go():
        began = time.monotonic()
        out = await sh.hear(UNSURE, CLEAR, wav())
        return out, time.monotonic() - began                 # the turn's wait, not the worker's
    out, took = asyncio.run(go())
    assert out.escalated and out.hearing is None and out.reason == "timed out"
    assert took < POLICY["timeout_s"] + 0.3


def test_a_stopped_turn_stops_its_listen(monkeypatch):
    def slow(w, f):
        time.sleep(1)
        return ("never seen", 0.9)
    monkeypatch.setattr(sh, "listen", slow)
    monkeypatch.setitem(POLICY, "timeout_s", 5.0)
    cc.reset_cancellation_registry()

    async def go() -> float:
        began = time.monotonic()
        with cc.cancel_scope("cmd-x"):
            asyncio.get_running_loop().call_later(0.1, cc.cancel_command, "cmd-x", "test")
            with pytest.raises(cc.CommandInterrupted):
                await sh.hear(UNSURE, CLEAR, wav())
        return time.monotonic() - began
    assert asyncio.run(go()) < 0.6


def test_a_fault_or_no_audio_leaves_the_first_hearing(monkeypatch):
    def broken(w, f):
        raise RuntimeError("model gone")
    monkeypatch.setattr(sh, "listen", broken)
    assert asyncio.run(sh.hear(UNSURE, CLEAR, wav())).reason == "fault"
    assert asyncio.run(sh.hear(UNSURE, CLEAR, None)).reason == "no turn audio"


class Seg(types.SimpleNamespace):
    pass


def test_the_listen_keeps_only_what_its_guards_pass_and_conditions_on_nothing(monkeypatch):
    seen: Dict[str, Any] = {}

    class Model:
        def transcribe(self, audio, **kw):
            seen.update(kw, samples=len(audio))
            return iter([Seg(text=" set a reminder", no_speech_prob=0.1, compression_ratio=1.2, avg_logprob=-0.2),
                         Seg(text=" thank you thank you thank you", no_speech_prob=0.1, compression_ratio=3.0,
                             avg_logprob=-0.1),
                         Seg(text=" for four fifteen", no_speech_prob=0.2, compression_ratio=1.1, avg_logprob=-0.3),
                         Seg(text=" (silence)", no_speech_prob=0.9, compression_ratio=1.0, avg_logprob=-0.1)]), None
    monkeypatch.setattr(sh, "_model", lambda f: Model())
    text, sure = sh.listen(wav(0.5), sh.policy())
    assert text == "set a reminder for four fifteen"
    import math
    assert abs(sure - math.exp(-0.25)) < 1e-9                  # the mean log-probability of what was kept
    assert seen["condition_on_previous_text"] is False and seen["beam_size"] == 1 and seen["language"] == "en"
    assert seen["samples"] == 8000


def test_a_listen_still_running_is_never_joined_by_a_second(monkeypatch):
    monkeypatch.setattr(sh, "_model", lambda f: (_ for _ in ()).throw(AssertionError("a second model run")))
    assert sh._LISTENING.acquire(blocking=False)            # an earlier listen, past its turn's timeout
    try:
        assert sh.listen(wav(), sh.policy()) is None
    finally:
        sh._LISTENING.release()


def test_a_turn_not_admitted_by_memory_is_not_heard_twice_and_says_why(monkeypatch):
    async def refused(found):
        raise sh.NotAdmitted("the system is paging (thrashing, 300 page-ins/s)")
    monkeypatch.setattr(sh, "admit", refused)
    monkeypatch.setattr(sh, "listen", lambda w, f: (_ for _ in ()).throw(AssertionError("listened under pressure")))
    out = asyncio.run(sh.hear(UNSURE, CLEAR, wav()))
    assert out.escalated and out.reason == "not admitted: the system is paging (thrashing, 300 page-ins/s)"


def test_the_model_is_loaded_from_the_cache_only(monkeypatch):
    seen: List[Dict[str, Any]] = []
    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = lambda name, **kw: seen.append({"name": name, **kw}) or object()
    monkeypatch.setitem(__import__("sys").modules, "faster_whisper", fake)
    sh._model(sh.policy())
    sh._model(sh.policy())
    assert seen == [{"name": "base", "device": "cpu", "compute_type": "int8", "local_files_only": True}]   # once


def test_the_shipped_model_is_cached_and_loads_without_a_download(monkeypatch):
    pytest.importorskip("faster_whisper")
    monkeypatch.undo()
    sh.reset_for_tests()
    found = sh.policy()
    assert found is not None
    try:
        sh._model(found)
    except Exception as exc:  # noqa: BLE001
        pytest.fail(f"the policy's model is not in the local cache: {exc}")


# -- the brains' moment tier -------------------------------------------------------------------

AGAIN = sh.Hearing("jarvis had a reminder for it", "set a reminder for four fifteen", "had", 0.28, 0.81)


def test_the_hearing_note_is_part_of_how_the_request_reached_the_brain():
    note = ci.Utterance(client="m", spoken=True, second_hearing=AGAIN).channel_note()
    assert "you heard it" in note and '"set a reminder for four fifteen"' in note
    same = sh.Hearing("open notes", "Open notes.", "notes", 0.3, 0.9)
    assert "Second hearing" not in ci.Utterance(client="m", spoken=True, second_hearing=same).channel_note()


from tests.core.test_voice_two_brain import _pinned_marks, world  # noqa: E402,F401 -- fixtures for the whole turn


def _system_of(utterance, world_):
    from tests.core.dw_stub import StubDW, say
    from tests.core.test_voice_two_brain import go, turn

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", say("Shall I set it for four fifteen?"))
            await turn(world_, dw, "jarvis had a reminder for it", utterance=utterance)
            system = dw.of("turn")[0].body["messages"][0]["content"]
            return system if isinstance(system, str) else "".join(b.get("text", "") for b in system)
    return go(scenario)


def test_a_second_hearing_never_changes_the_bytes_a_prompt_cache_holds(world):
    from backend.core import prompt_layout
    systems = [_system_of(ci.Utterance(client="mac_voice_loop", audio=b"RIFF0000", spoken=True, second_hearing=h),
                          world) for h in (None, AGAIN)]
    fronts = [prompt_layout.declared(s) for s in systems]
    assert all(fronts) and len({f[-1] for f in fronts}) == 1
    assert len({s[:f[-1]] for s, f in zip(systems, fronts)}) == 1        # Tiers 1 and 2: the same bytes
    assert systems[1].find("Second hearing") > fronts[1][-1]             # the hearings only in the moment tier
    assert "Second hearing" not in systems[0]


# -- the voice loop ----------------------------------------------------------------------------

def _payload(text: str, unsure: bool) -> Dict[str, Any]:
    weak = 0.28 if unsure else 0.95
    return {"utterance_id": "u-sh", "text": text,
            "recognition": {"confidence": 0.8, "min_word_confidence": weak, "words": [
                {"text": w, "confidence": weak if i == 1 else 0.95, "mean_confidence": 0.95, "alternatives": []}
                for i, w in enumerate(text.split())]},
            "acoustics": {"snr_db": 40.0, "clipped_onset": False}}


def _loop_turn(monkeypatch, text: str, *, unsure: bool, listen: Any):
    from tests.audio.test_mac_voice_loop import Proc, loop_with, pcm, settle
    calls: List[int] = []

    def counted(w, f):
        calls.append(len(w))
        return listen(w, f)
    monkeypatch.setattr(sh, "listen", counted)
    # An unsure turn is read in context next (D-4.3) through the lane: no paid
    # lane here, so the reading is the arbiter's own "lane off".
    from tests.support.paid_stand_ins import no_paid_lane
    no_paid_lane(monkeypatch)
    proc = Proc(sentences=("Done.",))

    async def go():
        vl, _ = loop_with(proc)
        await vl.handle("voice_sample_processed", {"utterance_id": "u-sh", "sample_rate": 16000}, pcm(v=0.2))
        await vl.handle("turn_end", _payload(text, unsure))
        await settle()
        return vl
    vl = asyncio.run(go())
    return vl, proc, calls


def test_an_unsure_turn_reaches_the_brains_with_both_hearings(monkeypatch):
    vl, proc, calls = _loop_turn(monkeypatch, "jarvis had a reminder for it", unsure=True,
                                 listen=lambda w, f: ("set a reminder for four fifteen", 0.8))
    assert len(calls) == 1 and calls[0] > 0                                # heard once, from the turn's audio
    utt = proc.seen[0]["utt"]
    assert utt.second_hearing is not None and utt.second_hearing.second == "set a reminder for four fifteen"


def test_a_sure_turn_is_never_heard_twice_by_the_loop(monkeypatch):
    vl, proc, calls = _loop_turn(monkeypatch, "jarvis open my notes", unsure=False,
                                 listen=lambda w, f: ("x", 0.9))
    assert calls == [] and proc.seen and proc.seen[0]["utt"].second_hearing is None


def test_the_daemon_is_told_to_send_the_turns_audio_while_the_second_hearing_is_on(monkeypatch):
    from backend.audio import mac_audio_daemon
    assert mac_audio_daemon.daemon_env({})["JARVIS_AUDIOD_PROCESSED_TURN_AUDIO"] == "1"
    monkeypatch.setitem(POLICY, "enabled", False)
    assert mac_audio_daemon.daemon_env({})["JARVIS_AUDIOD_PROCESSED_TURN_AUDIO"] == "0"
    from pathlib import Path
    swift = (Path(__file__).resolve().parents[2] / "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/AudioDaemonConfig.swift")
    assert '"JARVIS_AUDIOD_PROCESSED_TURN_AUDIO"' in swift.read_text()
