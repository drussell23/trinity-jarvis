"""backend.core.voice_gate -- who must be speaking before a spoken command runs.

The verifier is a test double behind the real VoiceIdentity (no model, no
voiceprint database). Liveness is the real liveness model, fitted to
simulated live and replay evidence (tests/voice/pad_sim.py); the unlock
path's own physics check keeps its detector double.
"""
from __future__ import annotations

import asyncio
import base64
import logging
from types import SimpleNamespace

import pytest

from backend.core import agent_bindings as ab
from backend.core import command_cancel as cc
from backend.core import voice_gate as vg
from backend.core.command_identity import Utterance, utterance_of, utterance_scope
from backend.core.intent_classifier import ClassificationResult, CommandIntent
from backend.hud import voice_identity as vi
from backend.voice_unlock import voice_biometric_intelligence as vbi

@pytest.fixture(autouse=True)
def _pinned_marks(monkeypatch):
    """These tests are about the gate's FLOW. Its marks are derived per channel
    from measured scores (tests/voice/test_voiceprint_calibration.py); here they
    are pinned through the explicit operator overrides at the values the flow
    was written for (once the static VBI defaults)."""
    monkeypatch.setenv("VBI_CONFIDENT_THRESHOLD", "0.85")
    monkeypatch.setenv("VBI_BORDERLINE_THRESHOLD", "0.75")
    monkeypatch.setenv("VBI_REJECTION_THRESHOLD", "0.60")
    monkeypatch.setenv("JARVIS_VOICEPRINT_DIR", str(_tmp_vp(monkeypatch)))


def _tmp_vp(monkeypatch):
    import tempfile
    from backend.voice_unlock import voiceprint_ledger as _vl
    _vl.reset_voiceprint_ledger()
    return tempfile.mkdtemp(prefix="vp-")


AUDIO = b"RIFF" + b"\x01\x02" * 400
SPOKEN = Utterance(client="client_a", audio=AUDIO, mime_type="audio/wav", spoken=True)


def mind(intent=CommandIntent.ACTION, capability="", **kw):
    return ClassificationResult(intent=intent, confidence=0.9, matched_signal="ai:test",
                                action_category=capability, capability=capability,
                                classification_source="jprime", **kw)


class FakeService:
    """The speaker-verification service's surface VoiceIdentity uses."""

    def __init__(self, verified=True, confidence=0.9, delay=0.0, enrolled=True):
        self.verified, self.confidence, self.delay = verified, confidence, delay
        self.speaker_profiles = {"speaker_primary": {"embedding": [0.1]}} if enrolled else {}
        self.calls = 0
        self.converted = 0

    async def verify_speaker(self, audio, name):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        return {"verified": self.verified, "confidence": self.confidence, "speaker_name": name}

    def verification_capability(self, speaker):
        return (True, "ok")

    async def _convert_audio_for_verification(self, audio):
        self.converted += 1
        return b"pcm16k" * 10


@pytest.fixture(autouse=True)
def _isolated(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")
    monkeypatch.delenv("JARVIS_VOICE_MIN_CONFIDENCE", raising=False)
    monkeypatch.delenv("JARVIS_VOICE_AUTHORITY_ENABLED", raising=False)
    cc.reset_cancellation_registry()
    vg.reset_voice_gate()
    yield
    vg.reset_voice_gate()
    cc.reset_cancellation_registry()


def gate_with(service=None):
    identity = vi.VoiceIdentity(service=service or FakeService())
    return vg.VoiceGate(identity), identity


def admit(gate, requirement, utterance=SPOKEN, **kw):
    async def go():
        return await gate.admit(requirement, utterance=utterance, **kw)
    return asyncio.run(go())


# ------------------------------------------------- what a command will do
@pytest.mark.parametrize("classification, level", [
    (mind(CommandIntent.QUERY), vg.Assurance.NONE),
    (mind(capability="web_research"), vg.Assurance.NONE),
    (mind(capability="read_email"), vg.Assurance.SPEAKER),
    (mind(capability="check_calendar"), vg.Assurance.SPEAKER),
    (mind(capability="send_email"), vg.Assurance.LIVE_SPEAKER),
    (mind(capability="open_for_user"), vg.Assurance.LIVE_SPEAKER),
    (mind(capability="native_app_control"), vg.Assurance.LIVE_SPEAKER),
    # the agent decides what to do itself: as strong as anything it can do
    (mind(capability="handle_workspace_query"), vg.Assurance.LIVE_SPEAKER),
    (mind(capability="google_workspace_agent"), vg.Assurance.LIVE_SPEAKER),
    (mind(capability="email"), vg.Assurance.LIVE_SPEAKER),
    # silence is "acts": a capability nobody classified, or none named
    (mind(capability="unlock_the_garage"), vg.Assurance.LIVE_SPEAKER),
    (mind(capability=""), vg.Assurance.LIVE_SPEAKER),
    (mind(capability="read_email", requires_vision=True), vg.Assurance.LIVE_SPEAKER),
    (mind(capability="read_email", steps=("read my mail", "reply to it")), vg.Assurance.LIVE_SPEAKER),
    (mind(capability="", needs_screen=True), vg.Assurance.SPEAKER),
    (None, vg.Assurance.LIVE_SPEAKER),
    (ClassificationResult(intent=CommandIntent.QUERY, confidence=0.5, matched_signal="kw",
                          action_category=""), vg.Assurance.LIVE_SPEAKER),   # not the Mind's
])
def test_the_level_follows_what_the_command_will_do(classification, level):
    assert vg.required_assurance(classification).level is level


def test_unlocking_keeps_its_own_flow():
    req = vg.required_assurance(mind(capability="send_email"), own_flow=True)
    assert req.level is vg.Assurance.OWN_FLOW


def test_learning_the_voice_may_start_before_anyone_is_enrolled():
    req = vg.required_assurance(mind(capability="learn_user_voice"))
    assert req.level is vg.Assurance.LIVE_SPEAKER and req.bootstrap


def test_an_undeclared_or_misspelt_effect_is_acting():
    binding = ab.AgentBinding("x", "json", "", "t", {"a", "b"}, effect="nonee", effects={"b": "none"})
    assert binding.effect_for("a") == ab.EFFECT_ACTS
    assert binding.effect_for("b") == ab.EFFECT_NONE
    assert ab.strongest_effect([]) == ab.EFFECT_ACTS
    assert ab.strongest_effect([ab.EFFECT_ENROLLS, ab.EFFECT_ACTS]) == ab.EFFECT_ACTS


def test_a_user_binding_override_declares_its_own_effect(monkeypatch, tmp_path):
    override = tmp_path / "bindings.json"
    override.write_text('[{"agent_id": "web_search_agent", "effect": "acts"}]')
    monkeypatch.setenv("JARVIS_AGENT_BINDINGS_PATH", str(override))
    try:
        ab.reload_bindings()
        assert ab.effect_of("web_research") == ab.EFFECT_ACTS
    finally:
        monkeypatch.delenv("JARVIS_AGENT_BINDINGS_PATH")
        ab.reload_bindings()
    assert ab.effect_of("web_research") == ab.EFFECT_NONE


# --------------------------------------------------------------- the marks
def test_the_marks_come_from_the_calibration_and_overrides_are_explicit(monkeypatch):
    """Was: the marks were VBIConfig's static 0.75 / 0.85 / 0.60. Now they are
    the channel's derived calibration; an env value is an operator override,
    and with neither there is no mark (uncalibrated)."""
    marks = {"read": 0.31, "act": 0.42, "ask_from": 0.22}
    assert vg.thresholds(vg.Assurance.SPEAKER, marks) == (0.31, 0.22)
    assert vg.thresholds(vg.Assurance.LIVE_SPEAKER, marks) == (0.42, 0.22)
    assert vg.thresholds(vg.Assurance.LIVE_SPEAKER, {"read": 0.31, "act": None}) == (None, None)
    for name in ("VBI_CONFIDENT_THRESHOLD", "VBI_BORDERLINE_THRESHOLD", "VBI_REJECTION_THRESHOLD"):
        monkeypatch.delenv(name)
    from backend.voice_unlock.voiceprint_calibration import marks_for
    m = marks_for("speaker_primary", "page")
    assert m.state == "uncalibrated" and m.read is None and m.act is None
    monkeypatch.setenv("VBI_CONFIDENT_THRESHOLD", "0.88")
    m = marks_for("speaker_primary", "page")
    assert m.act == 0.88 and m.state == "override" and "VBI_CONFIDENT_THRESHOLD" in m.overrides["act"]


def test_an_uncalibrated_channel_refuses_actions_aloud(monkeypatch):
    for name in ("VBI_CONFIDENT_THRESHOLD", "VBI_BORDERLINE_THRESHOLD", "VBI_REJECTION_THRESHOLD"):
        monkeypatch.delenv(name)
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")
    gate, _ = gate_with(FakeService(verified=True, confidence=0.99))
    d = admit(gate, vg.Requirement(vg.Assurance.LIVE_SPEAKER, "t"))
    assert d.outcome == vg.OUTCOME_REFUSE and not d.proceed
    assert "uncalibrated" in d.reason and "enroll voiceprint" in d.spoken


# ------------------------------------------------------------------ scope
def test_a_typed_command_is_never_checked():
    service = FakeService(verified=False, confidence=0.0)
    gate, _ = gate_with(service)
    typed = utterance_of("client_a", {"text": "send it", "metadata": {"source": "text_input"}})
    decision = admit(gate, vg.Requirement(vg.Assurance.LIVE_SPEAKER, "t"), utterance=typed)
    assert decision.outcome == vg.OUTCOME_NOT_APPLICABLE and decision.proceed
    assert service.calls == 0


def test_a_spoken_command_without_audio_is_still_spoken():
    msg = {"text": "send it", "metadata": {"source": "voice"}}
    assert utterance_of("client_a", msg).spoken
    assert utterance_of("client_a", {"type": "voice_command", "text": "x"}).spoken
    assert utterance_of("c", {"audio_data": base64.b64encode(AUDIO).decode()}).spoken
    gate, _ = gate_with()
    decision = admit(gate, vg.Requirement(vg.Assurance.SPEAKER, "t"), utterance=utterance_of("c", msg))
    assert decision.outcome == vg.OUTCOME_REFUSE and decision.verdict == "no_audio"
    assert "didn't capture your voice" in decision.spoken


def test_conversation_never_consults_the_verifier():
    class Broken:
        def enrolled_speaker(self):
            raise AssertionError("must not be asked")
        async def identify(self, *a, **k):
            raise AssertionError("must not be asked")
    gate = vg.VoiceGate(Broken())
    decision = admit(gate, vg.Requirement(vg.Assurance.NONE, "a question"))
    assert decision.outcome == vg.OUTCOME_PASS and decision.proceed and decision.answer_only


def test_the_gate_off_judges_nothing(monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "off")
    gate, identity = gate_with(FakeService(verified=False, confidence=0.0))
    assert admit(gate, vg.Requirement(vg.Assurance.LIVE_SPEAKER, "t")).outcome == vg.OUTCOME_NOT_APPLICABLE


def test_modes_default_to_observe_and_a_typo_enforces(monkeypatch):
    monkeypatch.delenv("JARVIS_VOICE_GATE_MODE")
    assert vg.gate_mode() == vg.MODE_OBSERVE
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforcee")
    assert vg.gate_mode() == vg.MODE_ENFORCE


def test_observe_decides_and_logs_but_lets_the_command_proceed(monkeypatch, caplog):
    # The owner, matched at the read mark (0.75) but short of the acting one
    # (0.85): observe lets it act, as it did before -- only a rejected voice,
    # or an uncertain one, is held whatever the mode.
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "observe")
    gate, _ = gate_with(FakeService(verified=True, confidence=0.80))
    with caplog.at_level(logging.INFO, logger="backend.core.voice_gate"):
        decision = admit(gate, vg.Requirement(vg.Assurance.LIVE_SPEAKER, "t"))
    assert decision.outcome == vg.OUTCOME_CONFIRM and decision.proceed and not decision.enforced
    assert decision.standing == vg.Standing.VERIFIED_OWNER.value and not decision.binding
    assert not decision.answer_only
    assert any("observed (proceeds)" in r.getMessage() for r in caplog.records)


# --------------------------------------------------------------- outcomes
def test_reading_the_owners_data_passes_on_a_solid_match():
    gate, _ = gate_with(FakeService(verified=True, confidence=0.80))
    decision = admit(gate, vg.Requirement(vg.Assurance.SPEAKER, "read_email"))
    assert decision.outcome == vg.OUTCOME_PASS and decision.proceed and decision.pass_at == 0.75


def test_an_uncertain_voice_is_asked_to_say_it_again():
    # verifier said yes, but below the acting mark
    gate, _ = gate_with(FakeService(verified=True, confidence=0.80))
    decision = admit(gate, vg.Requirement(vg.Assurance.LIVE_SPEAKER, "send_email"))
    assert decision.outcome == vg.OUTCOME_CONFIRM and not decision.proceed
    assert "say that again" in decision.reply("send it")["response"]
    # verifier said no, but within the uncertain band
    gate, _ = gate_with(FakeService(verified=False, confidence=0.65))
    assert admit(gate, vg.Requirement(vg.Assurance.SPEAKER, "t")).outcome == vg.OUTCOME_CONFIRM


def test_someone_else_is_refused_in_the_verifiers_words():
    gate, _ = gate_with(FakeService(verified=False, confidence=0.30))
    decision = admit(gate, vg.Requirement(vg.Assurance.SPEAKER, "t"))
    assert decision.outcome == vg.OUTCOME_REFUSE and decision.spoken == "That didn't sound like you."


def live_world(monkeypatch, record="fitted"):
    """The liveness model the gate judges with: fitted to simulated live and
    replay evidence through this utterance's microphone, as the speaker's
    calibration record would hold it (``liveness_evaluator``)."""
    from backend.voice_unlock import voiceprint_calibration as cal
    from tests.voice import pad_sim

    rec, live, replay = pad_sim.gate_evidence(f"name:{SPOKEN.client}")

    def recorded(speaker, channel=None):
        if record == "raises":
            raise RuntimeError("calibration unreadable")
        return rec if record == "fitted" else record

    monkeypatch.setattr(cal, "liveness_in_context", recorded)
    as_utt = lambda raw: Utterance(client=SPOKEN.client, audio=AUDIO, mime_type="audio/wav",  # noqa: E731
                                   spoken=True, raw=(raw, pad_sim.RATE))
    return as_utt(live), as_utt(replay)


def test_acting_needs_a_clear_match_and_a_live_voice(monkeypatch):
    live, _ = live_world(monkeypatch)
    gate, _ = gate_with(FakeService(verified=True, confidence=0.93))
    decision = admit(gate, vg.Requirement(vg.Assurance.LIVE_SPEAKER, "send_email"), utterance=live)
    assert decision.outcome == vg.OUTCOME_PASS and decision.liveness == vbi.PHYSICS_AUTHENTIC
    assert "live" in decision.reason


def test_a_recording_is_refused(monkeypatch):
    _, replay = live_world(monkeypatch)
    gate, _ = gate_with(FakeService(verified=True, confidence=0.95))
    decision = admit(gate, vg.Requirement(vg.Assurance.LIVE_SPEAKER, "t"), utterance=replay)
    assert decision.outcome == vg.OUTCOME_REFUSE and decision.liveness == vbi.PHYSICS_SPOOFED
    assert "recording" in decision.spoken and "LLR" in decision.reason


def test_reading_never_asks_for_liveness(monkeypatch):
    _, replay = live_world(monkeypatch)
    gate, _ = gate_with(FakeService(verified=True, confidence=0.95))
    decision = admit(gate, vg.Requirement(vg.Assurance.SPEAKER, "t"), utterance=replay)
    assert decision.outcome == vg.OUTCOME_PASS and decision.liveness == ""


@pytest.mark.parametrize("record, why, says", [
    (None, vbi.PHYSICS_UNAVAILABLE, "no liveness evidence"),                     # nothing captured yet
    ({"models": {}}, vbi.PHYSICS_UNAVAILABLE, "no liveness evidence"),           # not through this mic
    ("raises", vbi.PHYSICS_ERROR, "calibration unreadable"),
])
def test_liveness_that_cannot_be_confirmed_fails_closed(monkeypatch, record, why, says):
    live, _ = live_world(monkeypatch, record)
    gate, _ = gate_with(FakeService(verified=True, confidence=0.95))
    decision = admit(gate, vg.Requirement(vg.Assurance.LIVE_SPEAKER, "t"), utterance=live)
    assert decision.outcome == vg.OUTCOME_REFUSE and decision.liveness == why
    assert "couldn't confirm" in decision.spoken and says in decision.reason


def test_liveness_measures_the_gate_audio_when_there_is_no_raw_tap(monkeypatch):
    """A relayed utterance carries only its WAV: measured on that basis, and
    the raw-tap model does not judge it."""
    live_world(monkeypatch)
    gate, _ = gate_with(FakeService(verified=True, confidence=0.95))
    from tests.voice import pad_sim

    wav = pad_sim.wav_of(pad_sim.clip(True, 5000, 25.0))
    utt = Utterance(client=SPOKEN.client, audio=wav, mime_type="audio/wav", spoken=True)
    decision = admit(gate, vg.Requirement(vg.Assurance.LIVE_SPEAKER, "t"), utterance=utt)
    assert decision.liveness == vbi.PHYSICS_UNAVAILABLE and "gate_wav" in decision.reason


def test_no_voiceprint_refuses_actions_but_not_conversation():
    gate, _ = gate_with(FakeService(enrolled=False))
    gate._identity._enrolled_cache, gate._identity._enrolled_at = "", 10 ** 12   # store: nobody
    decision = admit(gate, vg.Requirement(vg.Assurance.SPEAKER, "t"))
    assert decision.outcome == vg.OUTCOME_REFUSE and decision.verdict == "not_enrolled"
    assert "voiceprint" in decision.spoken
    assert admit(gate, vg.Requirement(vg.Assurance.NONE, "t")).proceed


def test_learning_the_voice_is_let_through_only_while_nobody_is_enrolled(monkeypatch):
    gate, identity = gate_with(FakeService(enrolled=False))
    identity._enrolled_cache, identity._enrolled_at = "", 10 ** 12
    boot = vg.Requirement(vg.Assurance.LIVE_SPEAKER, "learn_user_voice", bootstrap=True)
    assert admit(gate, boot).outcome == vg.OUTCOME_PASS
    # someone IS enrolled: re-enrolling is acting, checked like any action
    gate, _ = gate_with(FakeService(verified=False, confidence=0.2))
    assert admit(gate, boot).outcome == vg.OUTCOME_REFUSE


def test_a_verifier_still_loading_refuses_with_its_reason():
    identity = vi.VoiceIdentity()
    identity._readiness = vi.Readiness.WARMING
    identity.start_warming = lambda: None                  # no model load in a test
    identity._enrolled_cache, identity._enrolled_at = "speaker_primary", 10 ** 12
    decision = admit(vg.VoiceGate(identity), vg.Requirement(vg.Assurance.SPEAKER, "t"))
    assert decision.verdict == "not_ready" and "still loading" in decision.spoken


def test_a_slow_verifier_times_out_closed(monkeypatch):
    monkeypatch.setattr(vbi.vbi_config(), "full_verify_timeout", 0.02)
    gate, _ = gate_with(FakeService(delay=1.0))
    decision = admit(gate, vg.Requirement(vg.Assurance.SPEAKER, "t"))
    assert decision.outcome == vg.OUTCOME_REFUSE and decision.verdict == "timeout"
    assert "took too long" in decision.spoken


def test_a_fault_in_the_gate_refuses_an_action():
    class Faulty:
        def enrolled_speaker(self):
            return "speaker_primary"
        async def identify(self, *a, **k):
            raise RuntimeError("boom")
    decision = admit(vg.VoiceGate(Faulty()), vg.Requirement(vg.Assurance.SPEAKER, "t"))
    assert decision.outcome == vg.OUTCOME_REFUSE and not decision.proceed


def test_unlocking_is_not_judged_here():
    service = FakeService(verified=False)
    gate, _ = gate_with(service)
    decision = admit(gate, vg.Requirement(vg.Assurance.OWN_FLOW, "unlock"))
    assert decision.outcome == vg.OUTCOME_NOT_APPLICABLE and service.calls == 0


# ------------------------------------------------------- async behaviour
def test_a_stop_while_the_voice_is_being_checked_is_never_a_pass():
    service = FakeService(delay=5.0)
    gate, _ = gate_with(service)

    async def go():
        with utterance_scope(SPOKEN), cc.cancel_scope("cmd-verify") as token:
            judging = asyncio.ensure_future(
                gate.admit(vg.Requirement(vg.Assurance.SPEAKER, "read_email")))
            await asyncio.sleep(0.02)
            token.cancel("barge_in")
            with pytest.raises(cc.CommandInterrupted):
                await judging
    asyncio.run(go())
    assert service.calls == 1


def test_a_shutdown_while_checking_propagates():
    gate, _ = gate_with(FakeService(delay=5.0))

    async def go():
        judging = asyncio.ensure_future(
            gate.admit(vg.Requirement(vg.Assurance.SPEAKER, "t"), utterance=SPOKEN))
        await asyncio.sleep(0.02)
        judging.cancel()
        with pytest.raises(asyncio.CancelledError):
            await judging
    asyncio.run(go())


def test_verifying_does_not_hold_the_event_loop():
    gate, _ = gate_with(FakeService(delay=0.2))
    ticks = []

    async def ticker():
        for _ in range(5):
            ticks.append(1)
            await asyncio.sleep(0.02)

    async def go():
        await asyncio.gather(gate.admit(vg.Requirement(vg.Assurance.SPEAKER, "t"), utterance=SPOKEN),
                             ticker())
    asyncio.run(go())
    assert len(ticks) == 5


def test_asking_again_at_a_stricter_level_reuses_the_same_verdict(monkeypatch):
    live, _ = live_world(monkeypatch)
    service = FakeService(verified=True, confidence=0.95)
    gate, _ = gate_with(service)
    first = admit(gate, vg.Requirement(vg.Assurance.SPEAKER, "t"), utterance=live)
    second = admit(gate, vg.Requirement(vg.Assurance.LIVE_SPEAKER, "escalated"), utterance=live, prior=first)
    assert first.proceed and second.proceed and service.calls == 1


def test_each_decision_is_logged_once_without_audio(caplog):
    gate, _ = gate_with(FakeService(verified=False, confidence=0.2))
    with caplog.at_level(logging.INFO):
        admit(gate, vg.Requirement(vg.Assurance.SPEAKER, "read_email: reads_personal"))
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[VoiceGate]")]
    assert len(lines) == 1
    line = lines[0]
    assert "level=speaker" in line and "outcome=refuse" in line and "conf=0.20" in line
    assert vi.sample_digest(AUDIO) in line
    every = " ".join(r.getMessage() for r in caplog.records)
    assert base64.b64encode(AUDIO).decode()[:40] not in every and "\\x01\\x02" not in every


# ---------------------------------------------- one liveness authority
@pytest.mark.parametrize("verdict, spoofed", [
    (vbi.PHYSICS_SPOOFED, True),
    (vbi.PHYSICS_AUTHENTIC, False),
    (vbi.PHYSICS_UNAVAILABLE, False),        # unconfirmed is recorded, never decided as a spoof here
    (vbi.PHYSICS_ERROR, False),
])
def test_vbi_reads_the_one_liveness_verdict(monkeypatch, verdict, spoofed):
    """VBI's physics_spoof_check is VoiceIdentity.judge_liveness (the
    liveness evaluator): no detector of its own, no stand-in heuristics."""
    seen = {}

    async def judge(self, audio, *, speaker, purpose="", pcm_rate=None):
        seen.update(audio=audio, pcm_rate=pcm_rate)
        return verdict, "why"

    monkeypatch.setattr(vi.VoiceIdentity, "judge_liveness", judge)
    engine = vbi.VoiceBiometricIntelligence.__new__(vbi.VoiceBiometricIntelligence)
    engine._config, engine._owner_name = vbi.VBIConfig(), "speaker_primary"
    result = SimpleNamespace(voice_confidence=0.99, behavioral=None,
                             audio=SimpleNamespace(duration_ms=300, snr_db=40))   # once "suspicious" shapes
    got, reason, details = asyncio.run(engine._check_spoofing(AUDIO, result))
    assert got is spoofed and details["verdict"] == verdict and details["detector_used"] == "liveness_evaluator"
    assert seen["audio"] == AUDIO and seen["pcm_rate"]


def test_the_legacy_detector_is_gone():
    import importlib.util

    assert importlib.util.find_spec("backend.voice_unlock.core.anti_spoofing") is None
    assert not hasattr(vbi, "_get_anti_spoofing_detector")
