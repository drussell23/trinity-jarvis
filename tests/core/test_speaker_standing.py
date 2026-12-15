"""backend.core.voice_gate -- who spoke a turn, once, and what no mode lets through.

2026-11-25 22:29: television speech in the follow-up window ("she messages
she must", rejected at -0.00) was answered and opened Messages, because
observe mode let a rejected speaker proceed. These tests pin:

* the three standings, read from the derived marks only (read 0.75, ask
  again from 0.60 here, pinned through the operator overrides);
* the rules that hold in EVERY mode: a rejected voice never passes above
  conversation; an uncertain one never acts; an unaddressed turn passes
  nothing above conversation unless the owner was verified;
* one identification per utterance, however many levels ask;
* the turn table read from the policy file, closed when it is broken.
"""
from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Any, Dict, List, Optional

import pytest

from backend.core import command_cancel as cc
from backend.core import voice_gate as vg
from backend.core.command_identity import Utterance, utterance_scope
from backend.hud import voice_identity as vi

AUDIO = b"RIFF" + b"\x01\x02" * 400
MARKS = {"read": 0.75, "act": 0.85, "ask_from": 0.60}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("VBI_CONFIDENT_THRESHOLD", "0.85")
    monkeypatch.setenv("VBI_BORDERLINE_THRESHOLD", "0.75")
    monkeypatch.setenv("VBI_REJECTION_THRESHOLD", "0.60")
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "observe")
    cc.reset_cancellation_registry()
    vg.reset_voice_gate()
    vg._RULE_PROBLEMS.clear()
    yield
    vg.reset_voice_gate()
    cc.reset_cancellation_registry()
    vg._RULE_PROBLEMS.clear()


def said(*, addressed: Optional[bool] = True, audio: Optional[bytes] = AUDIO, **kw: Any) -> Utterance:
    return Utterance(client="jarvis-audiod", audio=audio, mime_type="audio/wav", spoken=True,
                     addressed=addressed, **kw)


class Voice:
    """The verifier's surface the gate uses: one answer, counted."""

    def __init__(self, verdict: str = "verified", confidence: float = 0.9, *, delay: float = 0.0,
                 raises: Optional[BaseException] = None, marks: Optional[Dict[str, Any]] = None) -> None:
        self.verdict, self.confidence, self.delay, self.raises = verdict, confidence, delay, raises
        self.marks = MARKS if marks is None else marks
        self.calls = 0

    async def identify(self, audio: Optional[bytes], *, sample: str = "") -> vi.Identification:
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        if self.raises is not None:
            raise self.raises
        return vi.Identification(verdict=self.verdict, confidence=self.confidence, speaker="speaker_primary",
                                 spoken_reason="That didn't sound like you.", marks=dict(self.marks))

    async def liveness(self, audio: Any, *, speaker: str, confidence: float):
        from backend.voice_unlock.voice_biometric_intelligence import PHYSICS_AUTHENTIC
        return PHYSICS_AUTHENTIC, "live"

    def enrolled_speaker(self) -> str:
        return "speaker_primary"


def ident(verdict: str, confidence: float) -> vi.Identification:
    return vi.Identification(verdict=verdict, confidence=confidence, marks=dict(MARKS))


# ------------------------------------------------------------- standings
@pytest.mark.parametrize("verdict, conf, standing", [
    ("verified", 0.90, vg.Standing.VERIFIED_OWNER),
    ("verified", 0.75, vg.Standing.VERIFIED_OWNER),          # at the read mark: a match
    ("verified", 0.7499, vg.Standing.UNCERTAIN_OR_MISSING),  # just below it
    ("rejected", 0.5999, vg.Standing.CONFIRMED_REJECTED),    # below "ask again"
    ("rejected", 0.60, vg.Standing.UNCERTAIN_OR_MISSING),    # at it: uncertain, not rejected
    ("rejected", -0.10, vg.Standing.CONFIRMED_REJECTED),
    ("rejected", 0.80, vg.Standing.UNCERTAIN_OR_MISSING),    # the verifier said no above the read mark
    ("no_audio", 0.0, vg.Standing.UNCERTAIN_OR_MISSING),
    ("uncalibrated", 0.0, vg.Standing.UNCERTAIN_OR_MISSING),
    ("not_ready", 0.0, vg.Standing.UNCERTAIN_OR_MISSING),
])
def test_a_standing_comes_from_the_verdict_and_the_derived_marks(verdict: str, conf: float,
                                                                  standing: vg.Standing) -> None:
    assert vg.standing_of(ident(verdict, conf), MARKS) is standing


@pytest.mark.parametrize("level", list(vg.Assurance))
@pytest.mark.parametrize("standing", list(vg.Standing))
@pytest.mark.parametrize("addressed", [True, False])
def test_the_binding_rule_in_full(level: vg.Assurance, standing: vg.Standing, addressed: bool) -> None:
    # In every mode: a rejected voice never passes above conversation; an
    # uncertain one never acts, and passes nothing above conversation when
    # nobody addressed the turn. Conversation and unlocking (its own flow)
    # are never bound here; the verified owner never is.
    S, A = vg.Standing, vg.Assurance
    # Too little clear speech binds as uncertainty does: it is not known who spoke.
    unknown = (S.UNCERTAIN_OR_MISSING, S.INSUFFICIENT_SPEECH)
    expect = (level in (A.SPEAKER, A.LIVE_SPEAKER)
              and (standing is S.CONFIRMED_REJECTED
                   or (standing in unknown and (level is A.LIVE_SPEAKER or not addressed))))
    table = {
        (S.CONFIRMED_REJECTED, A.SPEAKER): True, (S.CONFIRMED_REJECTED, A.LIVE_SPEAKER): True,
        (S.UNCERTAIN_OR_MISSING, A.LIVE_SPEAKER): True, (S.UNCERTAIN_OR_MISSING, A.SPEAKER): not addressed,
        (S.INSUFFICIENT_SPEECH, A.LIVE_SPEAKER): True, (S.INSUFFICIENT_SPEECH, A.SPEAKER): not addressed,
    }
    assert vg._binding(standing, level, addressed) is table.get((standing, level), False) is expect


def test_no_answer_or_no_mark_is_never_better_than_uncertain() -> None:
    assert vg.standing_of(None, MARKS) is vg.Standing.UNCERTAIN_OR_MISSING
    assert vg.standing_of(ident("verified", 0.99), {}) is vg.Standing.UNCERTAIN_OR_MISSING
    assert vg.standing_of(ident("rejected", -0.5), {"read": None}) is vg.Standing.UNCERTAIN_OR_MISSING
    # a "read" mark with no "ask again" mark: a rejection is judged against the read mark itself
    assert vg.standing_of(ident("rejected", 0.10), {"read": 0.75}) is vg.Standing.CONFIRMED_REJECTED


# ------------------------------------------------ what no mode lets through
def admit(voice: Voice, level: vg.Assurance, utt: Utterance, **kw: Any) -> vg.GateDecision:
    async def go() -> vg.GateDecision:
        return await vg.VoiceGate(voice).admit(vg.Requirement(level, "t"), utterance=utt, **kw)
    return asyncio.run(go())


@pytest.mark.parametrize("addressed", [True, False])
@pytest.mark.parametrize("level", [vg.Assurance.SPEAKER, vg.Assurance.LIVE_SPEAKER])
def test_a_rejected_voice_never_passes_above_conversation_in_observe(level: vg.Assurance, addressed: bool) -> None:
    decision = admit(Voice("rejected", -0.003), level, said(addressed=addressed))
    assert decision.binding and decision.enforced and not decision.proceed
    assert decision.standing == vg.Standing.CONFIRMED_REJECTED.value


def test_conversation_is_never_bound_by_the_gate() -> None:
    voice = Voice("rejected", -0.5)
    decision = admit(voice, vg.Assurance.NONE, said(addressed=False))
    assert decision.proceed and not decision.binding and voice.calls == 0


def test_an_uncertain_voice_never_acts_but_may_read_when_it_named_jarvis() -> None:
    between = Voice("verified", 0.70)                  # below read, above ask-again
    acting = admit(between, vg.Assurance.LIVE_SPEAKER, said(addressed=True))
    assert acting.binding and not acting.proceed and acting.outcome == vg.OUTCOME_CONFIRM
    assert "say that again" in acting.spoken
    reading = admit(between, vg.Assurance.SPEAKER, said(addressed=True))
    assert not reading.binding and reading.proceed     # observe, as before, for a read


def test_an_unaddressed_turn_passes_nothing_above_conversation_unless_the_owner_was_verified() -> None:
    assert not admit(Voice("verified", 0.70), vg.Assurance.SPEAKER, said(addressed=False)).proceed
    owner = admit(Voice("verified", 0.80), vg.Assurance.SPEAKER, said(addressed=False))
    assert owner.proceed and owner.outcome == vg.OUTCOME_PASS and not owner.binding


def test_a_verified_owner_short_of_the_acting_mark_is_still_only_observed() -> None:
    decision = admit(Voice("verified", 0.80), vg.Assurance.LIVE_SPEAKER, said(addressed=True))
    assert decision.outcome == vg.OUTCOME_CONFIRM and decision.proceed and not decision.binding


def test_enforce_mode_still_enforces_what_observe_lets_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")
    decision = admit(Voice("verified", 0.80), vg.Assurance.LIVE_SPEAKER, said(addressed=True))
    assert not decision.proceed and decision.enforced and not decision.binding


def test_a_sample_with_jarvis_in_it_never_acts() -> None:
    utt = said(addressed=True, contamination=0.9, contamination_cutoff=0.1)
    voice = Voice("verified", 0.99)
    decision = admit(voice, vg.Assurance.LIVE_SPEAKER, utt)
    assert decision.binding and not decision.proceed and voice.calls == 0


def test_a_turn_without_audio_never_acts() -> None:
    decision = admit(Voice("no_audio", 0.0), vg.Assurance.LIVE_SPEAKER, said(addressed=True, audio=None))
    assert decision.binding and not decision.proceed


def test_a_slow_verifier_never_lets_an_act_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vg, "_verify_timeout_s", lambda: 0.01)
    decision = admit(Voice(delay=1.0), vg.Assurance.LIVE_SPEAKER, said(addressed=True))
    assert decision.verdict == "timeout" and decision.binding and not decision.proceed


def test_the_gate_off_judges_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "off")
    decision = admit(Voice("rejected", -0.5), vg.Assurance.LIVE_SPEAKER, said(addressed=False))
    assert decision.proceed and not decision.applies and not decision.binding


def test_a_client_that_does_not_say_is_addressed() -> None:
    # A page's push-to-talk: speaking to it is the address.
    decision = admit(Voice("verified", 0.70), vg.Assurance.SPEAKER, said(addressed=None))
    assert decision.proceed and not decision.binding


def test_enforce_mode_logs_no_binding_note(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "enforce")
    with caplog.at_level(logging.INFO, logger="backend.core.voice_gate"):
        admit(Voice("rejected", -0.003), vg.Assurance.LIVE_SPEAKER, said(addressed=False))
        admit(Voice("verified", 0.80), vg.Assurance.LIVE_SPEAKER, said(addressed=True))
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[VoiceGate] request=")]
    assert len(lines) == 2 and all("enforced" in ln and "binding in every mode" not in ln for ln in lines)


def test_the_log_names_the_standing_and_why_observe_did_not_let_it_through(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger="backend.core.voice_gate"):
        admit(Voice("rejected", -0.003), vg.Assurance.LIVE_SPEAKER, said(addressed=False))
    [line] = [r.getMessage() for r in caplog.records if r.getMessage().startswith("[VoiceGate] request=")]
    assert "standing=confirmed_rejected" in line and "binding in every mode" in line and "mode=observe" in line


# --------------------------------------------- one identification per utterance
def test_every_level_reuses_the_one_check_of_its_utterance() -> None:
    async def go() -> None:
        voice = Voice("verified", 0.90)
        utt = said()
        check = vg.SpeakerCheck.begin(utt, identity=voice)
        gate = vg.VoiceGate(voice)
        with vg.speaker_scope(check), utterance_scope(utt):
            first = await gate.admit(vg.Requirement(vg.Assurance.SPEAKER, "read"))
            second = await gate.admit(vg.Requirement(vg.Assurance.LIVE_SPEAKER, "act"))
        assert voice.calls == 1 and first.outcome == vg.OUTCOME_PASS and second.outcome == vg.OUTCOME_PASS
        assert (await check.result()).standing is vg.Standing.VERIFIED_OWNER
    asyncio.run(go())


def test_the_scope_ends_with_its_block() -> None:
    check = vg.SpeakerCheck(said(), None, vg.SpeakerResult(vg.Standing.VERIFIED_OWNER))
    assert vg.current_speaker_check() is None
    with vg.speaker_scope(check):
        assert vg.current_speaker_check() is check
        with vg.speaker_scope(None):
            assert vg.current_speaker_check() is None
        assert vg.current_speaker_check() is check
    assert vg.current_speaker_check() is None


def test_a_check_of_another_utterances_audio_is_not_reused() -> None:
    async def go() -> None:
        voice = Voice("verified", 0.90)
        check = vg.SpeakerCheck.begin(said(), identity=voice)
        other = dataclasses.replace(said(), audio=b"OTHER-AUDIO")
        with vg.speaker_scope(check):
            await vg.VoiceGate(voice).admit(vg.Requirement(vg.Assurance.SPEAKER, "read"), utterance=other)
        await check.result()
        assert voice.calls == 2
    asyncio.run(go())


def test_another_utterance_of_the_same_audio_is_identified_once() -> None:
    """Two objects of one sample (the early check's, the turn's): one identification."""
    async def go() -> None:
        voice = Voice("verified", 0.90)
        check = vg.SpeakerCheck.begin(said(), identity=voice)
        other = said()
        with vg.speaker_scope(check):
            decision = await vg.VoiceGate(voice).admit(vg.Requirement(vg.Assurance.SPEAKER, "read"),
                                                       utterance=other)
        assert decision.outcome == vg.OUTCOME_PASS and (await check.result()).identification is not None
        assert voice.calls == 1
    asyncio.run(go())


def test_a_check_that_found_no_answer_refuses_and_binds_the_act() -> None:
    async def go() -> None:
        voice = Voice(raises=RuntimeError("encoder gone"))
        utt = said()
        check = vg.SpeakerCheck.begin(utt, identity=voice)
        with vg.speaker_scope(check):
            decision = await vg.VoiceGate(voice).admit(vg.Requirement(vg.Assurance.LIVE_SPEAKER, "act"),
                                                       utterance=utt)
        assert decision.outcome == vg.OUTCOME_REFUSE and decision.binding and not decision.proceed
        assert "encoder gone" in decision.reason and voice.calls == 1
        assert decision.verdict == "-" and decision.spoken == vg._LIVENESS_UNKNOWN   # not "too long"
        assert not (await check.result()).timed_out
    asyncio.run(go())


def test_a_check_that_timed_out_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vg, "_verify_timeout_s", lambda: 0.01)

    async def go() -> None:
        voice = Voice(delay=1.0)
        utt = said()
        check = vg.SpeakerCheck.begin(utt, identity=voice)
        result = await check.result()
        assert result.timed_out and result.standing is vg.Standing.UNCERTAIN_OR_MISSING
        with vg.speaker_scope(check):
            decision = await vg.VoiceGate(voice).admit(vg.Requirement(vg.Assurance.LIVE_SPEAKER, "act"),
                                                       utterance=utt)
        assert decision.verdict == "timeout" and decision.binding and "too long" in decision.spoken
        assert voice.calls == 1                         # the turn's answer, timed out: not asked again
    asyncio.run(go())


def test_a_check_is_settled_at_once_when_there_is_nothing_to_ask(monkeypatch: pytest.MonkeyPatch) -> None:
    async def go() -> None:
        voice = Voice()
        mixed = vg.SpeakerCheck.begin(said(contamination=0.9, contamination_cutoff=0.1), identity=voice)
        assert mixed.done and (await mixed.result()).standing is vg.Standing.UNCERTAIN_OR_MISSING
        monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", "off")
        off = vg.SpeakerCheck.begin(said(), identity=voice)
        assert off.done and (await off.result()).reason == "gate off"
        assert voice.calls == 0
    asyncio.run(go())


def test_a_reader_stopped_while_waiting_does_not_stop_the_check() -> None:
    async def go() -> None:
        voice = Voice("verified", 0.9, delay=0.05)
        check = vg.SpeakerCheck.begin(said(), identity=voice)
        waiter = asyncio.ensure_future(check.result())
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert (await check.result()).standing is vg.Standing.VERIFIED_OWNER
    asyncio.run(go())


def test_a_running_check_is_not_done_until_it_answers_and_says_the_score() -> None:
    async def go() -> None:
        check = vg.SpeakerCheck.begin(said(), identity=Voice("verified", 0.8123, delay=0.05))
        assert not check.done
        result = await check.result()
        assert check.done and result.reason == "verified at 0.81"
    asyncio.run(go())


def test_cancelling_a_check_that_already_answered_is_harmless() -> None:
    async def go() -> None:
        settled = vg.SpeakerCheck(said(), None, vg.SpeakerResult(vg.Standing.VERIFIED_OWNER))
        settled.cancel()                                  # nothing running: nothing to stop
        answered = vg.SpeakerCheck.begin(said(), identity=Voice("verified", 0.9))
        first = await answered.result()
        answered.cancel()
        assert (await answered.result()) == first        # the answer stands
    asyncio.run(go())


def test_a_cancelled_check_is_uncertain_for_whoever_still_asks() -> None:
    async def go() -> None:
        check = vg.SpeakerCheck.begin(said(), identity=Voice(delay=1.0))
        await asyncio.sleep(0)
        check.cancel()
        result = await check.result()
        assert result.standing is vg.Standing.UNCERTAIN_OR_MISSING and "stopped" in result.reason
    asyncio.run(go())


def test_the_barge_in_drop_uses_the_same_rejection_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import onset_record
    monkeypatch.setattr(onset_record, "rejection_standing",       # the record shows rejections (its own test)
                        lambda channel, level: onset_record.Standing(True, "PASS: shown (test)"))
    async def go() -> List[Optional[bool]]:
        out = []
        for verdict, conf in (("rejected", 0.59), ("rejected", 0.60), ("verified", 0.9)):
            v = await vg.barge_in_match(AUDIO, identity=Voice(verdict, conf), utterance=said())
            out.append(v.owner)
        return out
    assert asyncio.run(go()) == [False, None, True]


# ------------------------------------------------------------ the turn table
def policy(monkeypatch: pytest.MonkeyPatch, section: Any) -> None:
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: section if name == "voice_gate" else {})


def test_the_shipped_table_is_the_operators_decision() -> None:
    S = vg.Standing
    expect = {(True, S.VERIFIED_OWNER): vg.TURN_PROCEED, (True, S.UNCERTAIN_OR_MISSING): vg.TURN_PROCEED,
              (True, S.CONFIRMED_REJECTED): vg.TURN_ASK_AGAIN, (False, S.VERIFIED_OWNER): vg.TURN_PROCEED,
              (False, S.UNCERTAIN_OR_MISSING): vg.TURN_DROP, (False, S.CONFIRMED_REJECTED): vg.TURN_DROP}
    for (addressed, standing), action in expect.items():
        got, why = vg.turn_rule(standing, addressed=addressed)
        assert got == action and why.startswith("voice_gate.turns."), (addressed, standing, why)


def test_the_table_is_read_from_the_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    policy(monkeypatch, {"turns": {"addressed": {"confirmed_rejected": "DROP"},
                                   "unaddressed": {"uncertain_or_missing": " ask_again "}}})
    assert vg.turn_rule(vg.Standing.CONFIRMED_REJECTED, addressed=True)[0] == vg.TURN_DROP
    assert vg.turn_rule(vg.Standing.UNCERTAIN_OR_MISSING, addressed=False)[0] == vg.TURN_ASK_AGAIN


@pytest.mark.parametrize("section", [
    {},                                                    # no table
    {"turns": "proceed"},                                  # not a table
    {"turns": {"unaddressed": "drop"}},                    # a row that is not a table
    {"turns": {"addressed": {"confirmed_rejected": "proceeds"},
               "unaddressed": {"confirmed_rejected": "yes"}}},  # values that are no action
])
def test_a_broken_table_is_closed_and_said_once(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture,
                                                section: Any) -> None:
    policy(monkeypatch, section)
    S = vg.Standing
    with caplog.at_level(logging.WARNING, logger="backend.core.voice_gate"):
        for _ in range(3):
            assert vg.turn_rule(S.CONFIRMED_REJECTED, addressed=True)[0] == vg.TURN_ASK_AGAIN
            assert vg.turn_rule(S.CONFIRMED_REJECTED, addressed=False)[0] == vg.TURN_DROP
            assert vg.turn_rule(S.UNCERTAIN_OR_MISSING, addressed=True)[0] == vg.TURN_ASK_AGAIN
            assert vg.turn_rule(S.UNCERTAIN_OR_MISSING, addressed=False)[0] == vg.TURN_DROP
            assert vg.turn_rule(S.VERIFIED_OWNER, addressed=False)[0] == vg.TURN_PROCEED
    warned = [r for r in caplog.records if "the turn rule is closed" in r.getMessage()]
    assert len(warned) == 5


def test_an_unreadable_policy_is_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    from backend.core import policy_file

    def broken(name: str) -> Dict[str, Any]:
        raise OSError("policy file missing")
    monkeypatch.setattr(policy_file, "section", broken)
    action, why = vg.turn_rule(vg.Standing.CONFIRMED_REJECTED, addressed=False)
    assert action == vg.TURN_DROP and "policy file missing" in why
