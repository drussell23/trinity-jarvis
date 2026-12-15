"""A voiceprint per microphone (Senses->O+V Step 1, item 4a: root cause 1).

Live 2026-11-28 the owner was refused through the MacBook microphone because
it was never enrolled: every microphone was compared with the one template
of the channel ("jarvis-audiod", enrolled through AirPods), or, with no
channel template, with the stored print, which names no microphone at all.

* ``CaptureDevice.profile`` -- transport + a hash of the stable key and rate.
* ``voiceprint_channel(utterance)`` -- THE channel: ``client@profile``; every
  template, calibration, impostor set and learned sample is keyed by it.
* A microphone's channel has only its own template (no stored-print fallback).
* Impostor sets (rendered in memory, no microphone) serve every microphone of
  their client.
* A microphone with no voiceprint is said once; its spoken code alone
  approves (operator decision 2026-11-28); nothing else is relaxed.
"""
from __future__ import annotations

import ast
import asyncio
import subprocess
import types
from pathlib import Path
from typing import Any, List

import numpy as np
import pytest

from backend.core import command_identity as ci
from backend.core import voice_gate as vg
from backend.voice_unlock import voiceprint_ledger as vl

REPO = Path(__file__).resolve().parents[2]
SPEAKER = "speaker_primary"
CLIENT = "jarvis-audiod"
BUILT_IN = ci.CaptureDevice(name="MacBook Pro Microphone", uid="BuiltInMicrophoneDevice", transport="built_in",
                            rate=48_000)
AIRPODS = ci.CaptureDevice(name="The operator's Airpods", uid="AA-BB-CC-DD-EE-FF:input", transport="bluetooth", rate=24_000)


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(tmp_path / "vp"))
    vl.reset_voiceprint_ledger()
    vg._UNENROLLED_SAID.clear()
    yield
    vl.reset_voiceprint_ledger()
    vg._UNENROLLED_SAID.clear()


def unit(seed: int, dim: int = 192) -> np.ndarray:
    v = np.random.default_rng(seed).standard_normal(dim).astype(np.float32)
    return v / np.linalg.norm(v)


def said(device: Any = BUILT_IN, client: str = CLIENT) -> ci.Utterance:
    return ci.Utterance(client=client, audio=b"RIFF....", spoken=True, device=device)


# -- the microphone and its channel ----------------------------------------------------------------------

def test_a_microphone_profile_is_its_transport_and_a_hash_of_its_key_and_rate() -> None:
    p = BUILT_IN.profile
    assert p.startswith("built_in:") and len(p.split(":", 1)[1]) == ci.PROFILE_HASH_CHARS
    assert "BuiltInMicrophoneDevice" not in p and "AA-BB-CC" not in AIRPODS.profile      # no hardware address in logs
    assert ci.CaptureDevice(uid=BUILT_IN.uid, transport="built_in", rate=44_100).profile != p    # another rate
    assert ci.CaptureDevice(uid="other", transport="built_in", rate=48_000).profile != p        # another device
    assert ci.CaptureDevice(uid=BUILT_IN.uid, transport="built_in", rate=48_000).profile == p   # stable
    assert ci.CaptureDevice().profile == "" and ci.CaptureDevice(name="Mic").profile.startswith("unknown:")


@pytest.mark.parametrize("rate,expected", [(24_000, 24_000), (44_100.0, 44_100), (True, 0), ("48000", 0), (None, 0)])
def test_the_device_takes_its_rate_from_the_daemons_graph(rate: Any, expected: int) -> None:
    graph = {"input_device": "Mic", "input_device_uid": "u", "input_transport": "usb", "raw_rate": rate}
    d = ci.CaptureDevice.from_graph(graph)
    assert d is not None and d.rate == expected and d.as_dict()["profile"] == d.profile


def test_the_voiceprint_channel_is_the_client_and_the_microphone() -> None:
    assert ci.voiceprint_channel(said(BUILT_IN)) == f"{CLIENT}@{BUILT_IN.profile}"
    assert ci.voiceprint_channel(said(AIRPODS)) != ci.voiceprint_channel(said(BUILT_IN))
    assert ci.voiceprint_channel(said(None)) == CLIENT                                 # no microphone said
    assert ci.voiceprint_channel(said(ci.CaptureDevice())) == CLIENT
    assert ci.voiceprint_channel(said(BUILT_IN, client="")) == "" and ci.voiceprint_channel(None) == ""
    assert ci.channel_client(ci.voiceprint_channel(said(BUILT_IN))) == CLIENT and ci.channel_client(CLIENT) == CLIENT
    assert ci.channel_client("") == ""


# -- templates, impostors ----------------------------------------------------------------------------------

def test_a_microphone_is_compared_only_with_its_own_print() -> None:
    book = vl.VoiceprintLedger()
    book.append(vl.EVENT_LEGACY_SNAPSHOT, speaker=SPEAKER, channel=vl.LEGACY_CHANNEL, embedding=unit(1))
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=CLIENT, embedding=unit(2))
    airpods = ci.voiceprint_channel(said(AIRPODS))
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=airpods, embedding=unit(3))
    view = vl.VoiceprintProjection(book)
    view.refresh()
    assert np.allclose(view.template(SPEAKER, airpods).embedding, unit(3), atol=1e-6)
    assert view.template(SPEAKER, ci.voiceprint_channel(said(BUILT_IN))) is None     # never enrolled: nothing
    assert np.allclose(view.template(SPEAKER, CLIENT).embedding, unit(2), atol=1e-6)  # the client's own, as before
    assert np.allclose(view.template(SPEAKER, "other-client").embedding, unit(1), atol=1e-6)  # the stored print


def test_impostors_rendered_without_a_microphone_test_every_microphone_of_their_client() -> None:
    book = vl.VoiceprintLedger()
    book.append_evidence(vl.EVENT_IMPOSTORS, speaker=vl.ANY_SPEAKER, channel=CLIENT,
                         embeddings=np.stack([unit(10), unit(11)]), provenance={"basis": "synthetic"})
    mic = ci.voiceprint_channel(said(BUILT_IN))
    book.append_evidence(vl.EVENT_IMPOSTORS, speaker=vl.ANY_SPEAKER, channel=mic,
                         embeddings=np.stack([unit(12)]), provenance={"basis": "human"})
    view = vl.VoiceprintProjection(book)
    view.refresh()
    for source in (book, view):
        assert [m.shape[0] for m, _ in source.impostors(mic)] == [1, 2]                 # its own, then its client's
        assert [m.shape[0] for m, _ in source.impostors(CLIENT)] == [2]                  # the client's, once
        assert source.impostors(ci.voiceprint_channel(said(BUILT_IN, client="web"))) == []


# -- a microphone with no voiceprint ----------------------------------------------------------------------

class Voice:
    def __init__(self, owner: str = SPEAKER) -> None:
        self.owner = owner

    def enrolled_speaker(self) -> str:
        return self.owner


def view_with(*channels: str) -> Any:
    book = vl.VoiceprintLedger()
    for i, ch in enumerate(channels):
        book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=ch, embedding=unit(20 + i))
    view = vl.VoiceprintProjection(book)
    view.refresh()
    return view


def test_a_microphone_with_no_print_is_known_as_such() -> None:
    view = view_with(ci.voiceprint_channel(said(AIRPODS)))
    assert vg.unenrolled_microphone(said(BUILT_IN), Voice(), view) == ci.voiceprint_channel(said(BUILT_IN))
    assert vg.unenrolled_microphone(said(AIRPODS), Voice(), view) == ""                  # enrolled
    assert vg.unenrolled_microphone(said(None), Voice(), view) == ""                     # no microphone said
    assert vg.unenrolled_microphone(said(BUILT_IN), Voice(""), view) == ""               # nobody enrolled


@pytest.mark.parametrize("state", ["unbuilt", "broken", "untrusted"])
def test_a_missing_print_proves_nothing_on_a_ledger_that_cannot_be_trusted(state: str) -> None:
    view = view_with()
    if state == "unbuilt":
        view = vl.VoiceprintProjection(vl.VoiceprintLedger())
    fake = types.SimpleNamespace(
        ready=view.ready, template=view.template,
        broken_at=7 if state == "broken" else None,
        anchor_verdict=types.SimpleNamespace(ok=False) if state == "untrusted" else None)
    assert vg.unenrolled_microphone(said(BUILT_IN), Voice(), fake) == ""


def test_a_fault_is_never_unenrolled() -> None:
    class Broken:
        def enrolled_speaker(self) -> str:
            raise RuntimeError("store gone")
    assert vg.unenrolled_microphone(said(BUILT_IN), Broken(), view_with()) == ""


def test_it_is_said_once_per_microphone(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import console_view
    said_lines: List[str] = []
    monkeypatch.setattr(console_view, "narrate", lambda text, kind: said_lines.append(text))
    ch = ci.voiceprint_channel(said(BUILT_IN))
    vg.say_unenrolled_microphone(said(BUILT_IN), ch)
    vg.say_unenrolled_microphone(said(BUILT_IN), ch)
    vg.say_unenrolled_microphone(said(AIRPODS), ci.voiceprint_channel(said(AIRPODS)))
    assert len(said_lines) == 2
    assert said_lines[0].startswith("MacBook Pro Microphone has no voiceprint yet") and "enroll_voiceprint enroll" in said_lines[0]
    assert "spoken code alone" in said_lines[0] and "everyday commands work" in said_lines[0]


def test_a_turn_through_an_unenrolled_microphone_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.hud.voice_identity import Identification
    seen: List[str] = []
    monkeypatch.setattr(vg, "unenrolled_microphone", lambda u, v=None, p=None: "jarvis-audiod@built_in:x")
    monkeypatch.setattr(vg, "say_unenrolled_microphone", lambda u, ch: seen.append(ch))

    class NotEnrolled(Voice):
        async def identify(self, audio: Any, sample: str = "") -> Identification:
            return Identification(verdict="not_enrolled", speaker=SPEAKER, sample=sample)

    async def go() -> Any:
        return await vg.SpeakerCheck.begin(said(BUILT_IN), identity=NotEnrolled()).result()
    result = asyncio.run(go())
    assert seen == ["jarvis-audiod@built_in:x"] and result.standing is vg.Standing.UNCERTAIN_OR_MISSING


def test_another_answer_says_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.hud.voice_identity import Identification
    seen: List[str] = []
    monkeypatch.setattr(vg, "unenrolled_microphone", lambda u, v=None, p=None: seen.append("asked") or "")

    class Verified(Voice):
        async def identify(self, audio: Any, sample: str = "") -> Identification:
            return Identification(verdict="verified", confidence=0.9, speaker=SPEAKER, sample=sample)

    async def go() -> Any:
        return await vg.SpeakerCheck.begin(said(BUILT_IN), identity=Verified()).result()
    asyncio.run(go())
    assert seen == []


# -- an approval through an unenrolled microphone ---------------------------------------------------------

@pytest.mark.parametrize("unenrolled,approved", [("jarvis-audiod@built_in:x", True), ("", False)])
def test_its_spoken_code_alone_approves_and_nothing_else_is_relaxed(monkeypatch, unenrolled, approved) -> None:
    from backend.core import voice_approval as va

    class Gate:
        async def admit(self, requirement, utterance=None):
            return types.SimpleNamespace(outcome=vg.OUTCOME_REFUSE, reason="refused", spoken="That didn't sound like you.")
    monkeypatch.setattr(vg, "get_voice_gate", lambda: Gate())
    monkeypatch.setattr(vg, "unenrolled_microphone", lambda u, v=None, p=None: unenrolled)
    verdict = asyncio.run(va.VoiceApprovalProvider._owner_spoke(said(BUILT_IN), level=vg.Assurance.LIVE_SPEAKER))
    assert (verdict is None) is approved
    if not approved:
        assert verdict == "That didn't sound like you."


# -- nothing else derives a channel ----------------------------------------------------------------------

#: The modules a voiceprint channel is taken in: each through voiceprint_channel.
VOICEPRINT_MODULES = ("backend/core/voice_gate.py", "backend/voice/speaker_verification_service.py",
                      "backend/voice_unlock/voiceprint_calibration.py", "backend/voice_unlock/adaptive_enrollment.py",
                      "backend/voice_unlock/raw_tap_enrollment.py", "backend/voice_unlock/adversarial_capture.py")


def test_no_voiceprint_channel_is_taken_from_the_client_alone() -> None:
    found = []
    for rel in VOICEPRINT_MODULES:
        tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets = []
            if isinstance(node, ast.Assign):
                targets, value = [t for t in node.targets if isinstance(t, ast.Name)], node.value
            elif isinstance(node, ast.keyword) and node.arg == "channel":
                targets, value = [node], node.value
            if not targets:
                continue
            names = {getattr(t, "id", getattr(t, "arg", "")) for t in targets}
            if "channel" not in names:
                continue
            for sub in ast.walk(value):
                if (isinstance(sub, ast.Call) and getattr(sub.func, "id", "") == "getattr" and len(sub.args) >= 2
                        and isinstance(sub.args[1], ast.Constant) and sub.args[1].value == "client"):
                    found.append(f"{rel}:{node.lineno}")
    assert found == [], found


# -- the operator's commands name a client: every microphone of it ---------------------------------------

def test_a_bare_client_selects_every_microphone_of_it() -> None:
    mic = ci.voiceprint_channel(said(BUILT_IN))
    assert ci.channel_selects(CLIENT, mic) and ci.channel_selects(CLIENT, CLIENT) and ci.channel_selects(mic, mic)
    assert not ci.channel_selects(mic, ci.voiceprint_channel(said(AIRPODS)))             # one microphone, not another
    assert not ci.channel_selects("web", mic) and not ci.channel_selects("", mic) and not ci.channel_selects(mic, CLIENT)


def test_the_operator_rollback_reaches_each_microphone_by_name(monkeypatch, capsys) -> None:
    from backend.voice_unlock import enroll_voiceprint as cli
    book = vl.VoiceprintLedger()
    mic = ci.voiceprint_channel(said(BUILT_IN))
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=mic, embedding=unit(30),
                provenance={"device": "MacBook Pro Microphone", "authorization": "operator_grant"})
    monkeypatch.setattr(cli, "_need_tty", lambda what: None)
    assert cli.main(["rollback"]) == 0
    out = capsys.readouterr().out
    assert f"{SPEAKER} on MacBook Pro Microphone ({mic}) is already at its anchor" in out


def test_the_enrollment_provenance_names_the_microphones_profile() -> None:
    from backend.voice_unlock import raw_tap_enrollment as rte
    prov = rte.capture_provenance(channel="x", device="", sample_rate=16000, capture_device=AIRPODS)
    assert prov["device_profile"] == AIRPODS.profile and prov["device_rate"] == 24_000 and prov["device"] == AIRPODS.name


def test_nothing_selects_nothing() -> None:
    assert not ci.channel_selects("", "") and not ci.channel_selects("", CLIENT)


def test_evidence_recorded_without_a_microphone_serves_every_microphone_of_its_client() -> None:
    """The operator's recording files (``adversarial ingest``) are recorded on the client."""
    book = vl.VoiceprintLedger()
    rows = [{"kind": vl.ADV_HUMAN, "origin": "file", "device_key": "file", "person": "p1", "snr_db": 18.0}]
    book.append_evidence(vl.EVENT_ADVERSARIAL, speaker=SPEAKER, channel=CLIENT,
                         embeddings=[unit(40)], provenance={"rows": rows})
    mic = ci.voiceprint_channel(said(BUILT_IN))
    view = vl.VoiceprintProjection(book)
    view.refresh()
    for source in (book, view):
        assert len(source.adversarial(SPEAKER, mic)) == 1 and len(source.adversarial(SPEAKER, CLIENT)) == 1
        assert source.adversarial("Someone Else", mic) == []


def test_the_operators_capture_finds_a_print_that_is_only_on_a_microphone() -> None:
    from backend.voice_unlock import adversarial_capture as ac
    book = vl.VoiceprintLedger()
    mic = ci.voiceprint_channel(said(BUILT_IN))
    book.append(vl.EVENT_ENROLL, speaker=SPEAKER, channel=mic, embedding=unit(41))
    vl.get_voiceprint_projection().refresh()
    assert ac.capture_target(CLIENT) == (SPEAKER, CLIENT)                 # the command names the client
    assert ac.owner_on(mic) == SPEAKER and ac.owner_on(ci.voiceprint_channel(said(AIRPODS))) is None
