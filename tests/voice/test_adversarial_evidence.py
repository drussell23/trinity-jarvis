"""AdversarialEvaluator, step 1: the evidence it is derived from.

Labelled adversarial evidence in the voiceprint ledger (the owner live, the
owner REPLAYED into the microphone, other people), each row carrying the
microphone it came through (``CaptureDevice``: UID and transport, not the
name a device gives itself) and the SNR it was measured at (the one SNR
measure, ``measured_snr_db``). Hash-chained and projected like every other
record; malformed evidence is refused before it reaches the chain."""
from __future__ import annotations

import asyncio
import json

import numpy as np
import pytest

from backend.audio import mac_voice_loop as mvl
from backend.audio.echo_calibration import Cutoff
from backend.core import command_identity as ci
from backend.voice import voiceprint_enrollment as ve
from backend.voice_unlock import raw_tap_enrollment as rte
from backend.voice_unlock import voiceprint_ledger as vl

RAW = mvl.CLIENT
SPEAKER = "speaker_primary"
DIM = 192
RATE = 16000
AIRPODS = ci.CaptureDevice(name="The operator's AirPods", uid="AA-BB-CC:input", transport="bluetooth")
BUILT_IN = ci.CaptureDevice(name="MacBook Pro Microphone", uid="BuiltInMicrophoneDevice", transport="built_in")


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path / "vp"))
    vl.reset_voiceprint_ledger()
    yield
    vl.reset_voiceprint_ledger()


def unit(seed: int) -> np.ndarray:
    v = np.random.default_rng(seed).standard_normal(DIM).astype(np.float32)
    return (v / np.linalg.norm(v)).astype(np.float32)


def row(kind: str, device: ci.CaptureDevice = BUILT_IN, snr: float = 22.0, **extra):
    base = {"kind": kind, "origin": "live", "device_key": device.key, "device_uid": device.uid,
            "device": device.name, "transport": device.transport, "snr_db": snr}
    if kind == vl.ADV_HUMAN:
        base["person"] = "relative-1"
    if kind == vl.ADV_REPLAY:
        base["source"] = "iPhone speaker"
    return {**base, **extra}


def add(book, rows, seed=0):
    return book.append_evidence(vl.EVENT_ADVERSARIAL, speaker=SPEAKER, channel=RAW,
                                embeddings=[unit(seed + i) for i in range(len(rows))],
                                provenance={"batch": "b1", "rows": rows})


# ---------------------------------------------------------------- the capture device

def test_a_device_is_keyed_by_its_uid_not_the_name_it_gives_itself():
    renamed = ci.CaptureDevice(name="Totally The Built-In Mic", uid="AA-BB-CC:input", transport="bluetooth")
    assert renamed.key == AIRPODS.key != BUILT_IN.key
    # No UID readable: keyed by name, marked so it can never equal a UID.
    nameless = ci.CaptureDevice(name="BuiltInMicrophoneDevice")
    assert nameless.key == "name:BuiltInMicrophoneDevice" != BUILT_IN.key
    assert ci.CaptureDevice().key == ""


def test_the_device_comes_from_the_daemons_graph():
    graph = {"input_device": "MacBook Pro Microphone", "input_device_uid": "BuiltInMicrophoneDevice",
             "input_transport": "built_in", "processed_rate": 48000}
    assert ci.CaptureDevice.from_graph(graph) == BUILT_IN
    assert ci.CaptureDevice.from_graph({"processed_rate": 48000}) is None      # names no input
    assert ci.CaptureDevice.from_graph(None) is None
    # An older daemon (no UID, no transport): still a device, keyed by name.
    old = ci.CaptureDevice.from_graph({"input_device": "MacBook Pro Microphone"})
    assert old is not None and old.key == "name:MacBook Pro Microphone"


def test_every_turn_carries_the_microphone_it_came_through():
    seen = []

    class Proc:
        async def process_command(self, text, request_id=""):
            seen.append(ci.command_utterance.get())
            return {"response": ""}

    async def speak(k, t):
        return True

    async def go():
        loop = mvl.VoiceLoop(speak=speak, processor=Proc(), cutoff=lambda: Cutoff(0.1, "default"))
        await loop.handle("status", {"graph": {"input_device": "MacBook Pro Microphone",
                                               "input_device_uid": "BuiltInMicrophoneDevice",
                                               "input_transport": "built_in"}})
        await loop.handle("status", {"graph": {}})          # a report without a graph keeps the device
        await loop.handle("turn_end", {"utterance_id": "u1", "text": "jarvis what time is it"})
        for _ in range(20):
            await asyncio.sleep(0.01)
        return loop
    loop = asyncio.run(go())
    assert loop.input_device == BUILT_IN
    assert seen and seen[0].device == BUILT_IN


def test_the_enrollment_provenance_records_the_device_uid_and_transport():
    p = rte.capture_provenance(channel=RAW, device="", sample_rate=RATE, capture_device=AIRPODS)
    assert p["device"] == AIRPODS.name and p["device_uid"] == AIRPODS.uid
    assert p["device_transport"] == "bluetooth" and p["device_key"] == AIRPODS.key
    legacy = rte.capture_provenance(channel=RAW, device="MacBook Pro Microphone", sample_rate=RATE)
    assert legacy["device"] == "MacBook Pro Microphone" and legacy["device_key"] == ""


# ---------------------------------------------------------------- the evidence event

def test_labelled_evidence_is_chained_and_projected_by_speaker_and_channel():
    book = vl.VoiceprintLedger()
    rows = [row(vl.ADV_GENUINE_LIVE), row(vl.ADV_REPLAY, snr=14.5), row(vl.ADV_HUMAN, AIRPODS, snr=9.0)]
    rec = add(book, rows)
    assert rec["event"] == vl.EVENT_ADVERSARIAL and rec["speaker"] == SPEAKER
    sets = book.adversarial(SPEAKER, RAW)
    assert len(sets) == 1 and sets[0].seq == rec["seq"]
    assert sets[0].embeddings.shape == (3, DIM) and [r["kind"] for r in sets[0].rows] == [
        vl.ADV_GENUINE_LIVE, vl.ADV_REPLAY, vl.ADV_HUMAN]
    assert "rows" not in sets[0].provenance and sets[0].provenance["batch"] == "b1"
    replay, rrows = sets[0].of_kind(vl.ADV_REPLAY)
    assert replay.shape == (1, DIM) and rrows[0]["snr_db"] == 14.5
    assert np.allclose(replay[0], unit(1), atol=1e-6)
    empty, none = sets[0].of_kind("nothing")
    assert empty.shape == (0, DIM) and none == []
    # The in-memory projection sees it, and another speaker or channel does not.
    view = vl.VoiceprintProjection(book)
    view.refresh()
    assert len(view.adversarial(SPEAKER, RAW)) == 1
    assert view.adversarial("Someone Else", RAW) == [] and view.adversarial(SPEAKER, "web") == []
    # It is one more link in the same hash chain.
    add(book, [row(vl.ADV_GENUINE_LIVE, AIRPODS)], seed=50)
    assert book.broken_at() is None and len(book.adversarial(SPEAKER, RAW)) == 2
    fresh = vl.VoiceprintLedger(book.path)
    assert [s.seq for s in fresh.adversarial(SPEAKER, RAW)] == [s.seq for s in book.adversarial(SPEAKER, RAW)]


@pytest.mark.parametrize("bad, why", [
    ({"kind": "a guess"}, "kind"),
    ({"origin": "somewhere"}, "origin"),
    ({"device_key": ""}, "device_key"),
    ({"snr_db": None}, "snr_db"),
    ({"snr_db": float("nan")}, "snr_db"),
    ({"snr_db": True}, "snr_db"),
])
def test_evidence_that_is_not_evidence_of_anything_is_refused(bad, why):
    book = vl.VoiceprintLedger()
    with pytest.raises(ValueError, match=why):
        add(book, [{**row(vl.ADV_GENUINE_LIVE), **bad}])
    assert book.records() == []                             # nothing reached the chain


def test_a_human_row_names_the_person_and_a_replay_row_names_its_source():
    book = vl.VoiceprintLedger()
    with pytest.raises(ValueError, match="person"):
        add(book, [row(vl.ADV_HUMAN, person="")])
    with pytest.raises(ValueError, match="played it"):
        add(book, [row(vl.ADV_REPLAY, source="")])


def test_one_label_per_embedding_and_one_speaker_per_set():
    book = vl.VoiceprintLedger()
    with pytest.raises(ValueError, match="one label row per embedding"):
        book.append_evidence(vl.EVENT_ADVERSARIAL, speaker=SPEAKER, channel=RAW,
                             embeddings=[unit(1), unit(2)], provenance={"rows": [row(vl.ADV_GENUINE_LIVE)]})
    with pytest.raises(ValueError, match="one label row per embedding"):
        book.append_evidence(vl.EVENT_ADVERSARIAL, speaker=SPEAKER, channel=RAW,
                             embeddings=[unit(1)], provenance={})
    with pytest.raises(ValueError, match="name the speaker"):
        book.append_evidence(vl.EVENT_ADVERSARIAL, speaker=vl.ANY_SPEAKER, channel=RAW,
                             embeddings=[unit(1)], provenance={"rows": [row(vl.ADV_GENUINE_LIVE)]})
    assert book.records() == []


def test_an_edited_evidence_line_breaks_the_chain_and_nothing_after_it_is_used():
    book = vl.VoiceprintLedger()
    add(book, [row(vl.ADV_REPLAY)])
    add(book, [row(vl.ADV_GENUINE_LIVE)], seed=10)
    lines = book.path.read_text().splitlines()
    rec = json.loads(lines[0])
    rec["provenance"]["rows"][0]["kind"] = vl.ADV_GENUINE_LIVE          # relabel a replay as live
    lines[0] = json.dumps(rec)
    book.path.write_text("\n".join(lines) + "\n")
    edited = vl.VoiceprintLedger(book.path)
    assert edited.broken_at() == 1 and edited.adversarial(SPEAKER, RAW) == []
    # A running projection that sees the next append reaches the same verdict.
    view = vl.VoiceprintProjection(edited)
    view.refresh()
    assert view.broken_at == 1 and view.adversarial(SPEAKER, RAW) == []


def test_a_malformed_record_is_the_break_and_the_record_before_it_stands():
    book = vl.VoiceprintLedger()
    add(book, [row(vl.ADV_GENUINE_LIVE)])
    view = vl.VoiceprintProjection(book)
    view.refresh()
    with open(book.path, "a", encoding="utf-8") as fh:
        fh.write('{"schema": "voiceprint_ledger.1", "seq": 2, "prev": "x"}\n')      # no event: malformed
    view.refresh()
    assert view.broken_at == 2 and len(view.adversarial(SPEAKER, RAW)) == 1


def test_a_set_whose_labels_do_not_read_as_evidence_is_a_malformed_record():
    """Written past the writer's check (another tool, a bug): the reader
    refuses it as the break and keeps what came before."""
    book = vl.VoiceprintLedger()
    add(book, [row(vl.ADV_GENUINE_LIVE)])
    with open(book.path, "r", encoding="utf-8") as fh:
        prev = vl._line_hash(fh.read().splitlines()[-1])
    b64, dim, _ = vl.encode_embedding(unit(9))
    bad = {"schema": vl.SCHEMA, "seq": 2, "prev": prev, "at": 0.0, "event": vl.EVENT_ADVERSARIAL,
           "speaker": SPEAKER, "channel": RAW, "dim": dim, "embeddings": [b64],
           "provenance": {"rows": [{"kind": "replay"}]}, "stats": {}}
    with open(book.path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(bad, sort_keys=True, separators=(",", ":")) + "\n")
    fresh = vl.VoiceprintLedger(book.path)
    assert fresh.broken_at() == 2 and len(fresh.adversarial(SPEAKER, RAW)) == 1


def test_the_anchor_says_which_record_was_forged():
    """The projection follows by reading only appended bytes. An appended
    record that does not chain to the last applied one puts that one in
    doubt -- but that one IS the head the Secure Enclave signed, so it is
    authentic and the appended record is the forgery: it alone is dropped."""
    book = vl.VoiceprintLedger()
    add(book, [row(vl.ADV_GENUINE_LIVE)])
    add(book, [row(vl.ADV_REPLAY)], seed=5)
    view = vl.VoiceprintProjection(book)
    view.refresh()
    assert len(view.adversarial(SPEAKER, RAW)) == 2
    rec = json.loads(book.path.read_text().splitlines()[-1])
    forged = {**rec, "seq": 3, "prev": "0" * 64}                   # well-formed, does not chain to 2
    with open(book.path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(forged) + "\n")
    assert view.refresh() is True
    assert view.broken_at == 3 and len(view.adversarial(SPEAKER, RAW)) == 2


def test_calibration_and_impostor_sets_are_untouched_by_adversarial_evidence():
    book = vl.VoiceprintLedger()
    add(book, [row(vl.ADV_HUMAN)])
    assert book.impostors(RAW) == [] and book.calibration(SPEAKER, RAW) is None


# ---------------------------------------------------------------- the one SNR measure

def test_every_snr_is_the_one_measure():
    rng = np.random.default_rng(3)
    t = np.arange(RATE) / RATE
    speech = 0.2 * np.sin(2 * np.pi * 140 * t)
    x = np.concatenate([np.zeros(RATE // 2), speech, np.zeros(RATE // 2)])
    x = (x + 0.2 / np.sqrt(2) / 10 ** (18 / 20) * rng.standard_normal(x.size)).astype(np.float32)
    qa = ve.AudioQualityAnalyzer(RATE)
    assert ve.measured_snr_db(x, RATE) == qa._calculate_snr(x)
    assert ve.measured_snr_db(x, RATE) == pytest.approx(18.0, abs=1.5)
    assert ve.measured_snr_db(np.zeros(0, np.float32), RATE) == 0.0
    assert ve.measured_snr_db(np.full(RATE, 0.1, np.float32), RATE) == 0.0
