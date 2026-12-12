"""Who a turn was said to is decided before a turn without the name is dropped.

2026-12-02: "uh no jars that's okay", said in reply to JARVIS's own question,
was dropped as "heard, not for JARVIS": the drop knew only "running, speaking,
or 8 s after JARVIS spoke", and matched the name as text. Now a local verdict
(``voice.addressee``) comes first: an answer to an open question, or the name
half-heard where a name is said, is taken -- and only the owner's voice may
make such a turn, which spends nothing until that is known and teaches nothing.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.audio.echo_calibration import Cutoff
from backend.core import command_cancel as cc
from backend.voice import addressee as ad
from backend.voice.recognition import Alternative, Recognition, Word

FOUND = {"half_life_s": 10.0, "min_answer_score": 0.25, "max_leading_markers": 3, "leading_words": 2,
         "trailing_words": 1, "min_wake_alike": 0.75, "max_alternative_delta": 3.0, "min_partial_progress": 0.5,
         "confirm_below_margin": 0.15, "discourse_markers": frozenset({"uh", "um", "hey", "no", "wait"}),
         "question_ceiling_s": 45.0}
UNSURE = 0.6                                                             # the owner's learned unsure line


def heard(text: str, unsure: Optional[Dict[str, Any]] = None) -> Recognition:
    """*text* as the recogniser heard it: every word sure, except those in
    *unsure* -- word -> its confidence, or (confidence, alternatives)."""
    words = []
    for w in text.split():
        spec = (unsure or {}).get(w)
        if spec is None:
            words.append(Word(w, 0.97, 0.98))
        else:
            conf, alts = spec if isinstance(spec, tuple) else (spec, ())
            words.append(Word(w, conf, conf, tuple(alts)))
    return Recognition(tuple(words), 0.9, min(w.confidence for w in words))


def judge(text: str, **kw: Any) -> ad.AddresseeVerdict:
    kw.setdefault("exact_wake", False)
    kw.setdefault("wake_names", ("jarvis",))
    kw.setdefault("unsure_below", UNSURE)
    kw.setdefault("found", FOUND)
    return ad.judge(text, **kw)


@pytest.fixture(autouse=True)
def _fresh():
    ad.reset_for_tests()
    yield
    ad.reset_for_tests()


# ------------------------------------------------------------------ the reported turn
def test_the_reported_reply_to_jarvis_s_question_is_an_answer():
    verdict = judge("uh no jars that's okay", question_age_s=3.0)
    assert verdict.directed and verdict.path == ad.OPEN_QUESTION and verdict.needs_owner
    assert verdict.prompt_age_s == 3.0


def test_the_reported_words_with_no_question_are_the_name_half_heard_as_word_three():
    verdict = judge("uh no jars that's okay", recognition=heard("uh no jars that's okay", {"jars": 0.4}))
    assert verdict.directed and verdict.path == ad.VOCATIVE_PHONETIC and verdict.needs_owner


@pytest.mark.parametrize("text", ["hey uh jars move Finder", "bring Finder back jars"])
def test_a_name_half_heard_where_a_name_is_said_is_directed(text):
    assert judge(text, recognition=heard(text, {"jars": 0.4})).path == ad.VOCATIVE_PHONETIC


def test_an_acknowledging_word_before_the_name_is_a_marker_too():
    """'okay' and 'yeah' are the backchannel's own acknowledging phrases, in
    no list here: read as markers, the name after them is still in its slot."""
    text = "okay yeah jars open safari"
    assert judge(text, recognition=heard(text, {"jars": 0.4})).path == ad.VOCATIVE_PHONETIC


# ------------------------------------------------------------------ what is not said to JARVIS
@pytest.mark.parametrize("text", ["put the pasta sauce in the jars", "the jars are on the shelf",
                                  "put it in jars"])
def test_a_noun_bound_into_a_phrase_is_never_the_name_even_unsure(text):
    assert not judge(text, recognition=heard(text, {"jars": 0.4})).directed


def test_a_clearly_heard_wake_like_word_is_left_as_heard():
    text = "bring Finder back jars"
    assert not judge(text, recognition=heard(text)).directed


def test_mid_sentence_is_never_where_a_name_is_said():
    text = "I put jars away and then left"
    assert not judge(text, recognition=heard(text, {"jars": 0.4})).directed


def test_more_markers_than_the_policy_allows_move_the_name_out_of_its_slot():
    """Three markers are skipped; the leading span is the next two words. A
    fourth marker and another word push the name out of it."""
    text = "uh um hey wait well jars open safari"
    assert not judge(text, recognition=heard(text, {"jars": 0.4})).directed
    assert judge("uh um hey jars open safari",
                 recognition=heard("uh um hey jars open safari", {"jars": 0.4})).directed


def test_a_word_that_does_not_sound_like_the_name_is_not_it():
    text = "uh no chars that's okay"
    assert not judge(text, recognition=heard(text, {"chars": 0.4})).directed


def test_an_alternative_the_recogniser_nearly_heard_counts_within_its_bound():
    text = "uh jobs open safari"
    near = heard(text, {"jobs": (0.4, (Alternative("jarvis", -1.0),))})
    far = heard(text, {"jobs": (0.4, (Alternative("jarvis", -5.0),))})
    assert judge(text, recognition=near).directed and not judge(text, recognition=far).directed


def test_the_decoder_beginning_the_wake_phrase_counts_from_its_share():
    text = "uh jobs open safari"
    began = [{"kind": "partial", "phrase": "jarvis", "progress": 0.6}]
    barely = [{"kind": "partial", "phrase": "jarvis", "progress": 0.4}]
    assert judge(text, recognition=heard(text, {"jobs": 0.4}), wake_readings=began).directed
    assert not judge(text, recognition=heard(text, {"jobs": 0.4}), wake_readings=barely).directed
    assert not judge(text, recognition=heard(text), wake_readings=began).directed     # heard clearly


# ------------------------------------------------------------------ the open question decays
def test_an_answer_soon_after_the_question_is_taken_and_a_late_one_is_not():
    assert judge("yeah see you at seven", question_age_s=3.0).directed
    assert not judge("yeah see you at seven", question_age_s=30.0).directed           # a phone call
    assert not judge("yes", question_age_s=46.0).directed                              # past the ceiling


def test_past_the_ceiling_a_question_is_not_waiting_however_slow_its_decay():
    slow = {**FOUND, "half_life_s": 1e9}
    assert judge("yes", question_age_s=44.0, found=slow).directed
    assert not judge("yes", question_age_s=46.0, found=slow).directed


def test_a_long_sentence_is_less_an_answer_than_a_reply():
    long = "so I was telling him about the trip we took last summer to the lake and the cabin"
    assert not judge(long, question_age_s=2.0).directed and judge("no thanks", question_age_s=2.0).directed


def test_the_ceiling_is_the_confirm_back_lifetime(monkeypatch):
    from backend.core import policy_file
    real = policy_file.section
    monkeypatch.setattr(policy_file, "section",
                        lambda n, *a, **k: {"lifetime_s": 12} if n == "asr_confirm" else real(n, *a, **k))
    assert ad.policy()["question_ceiling_s"] == 12.0


# ------------------------------------------------------------------ what closes a path
def test_without_word_confidences_nothing_is_unsure():
    assert not judge("uh no jars that's okay", recognition=None).directed
    assert not judge("uh no jars", recognition=heard("uh no jars that's okay", {"jars": 0.4})).directed


def test_without_the_stopwords_corpus_the_name_path_is_closed(monkeypatch, caplog):
    monkeypatch.setattr(ad, "_function_words", lambda: None)
    text = "uh no jars that's okay"
    assert not judge(text, recognition=heard(text, {"jars": 0.4})).directed
    assert judge(text, question_age_s=2.0).directed                                   # the question path stands


def test_without_a_policy_only_the_name_directs_a_turn(monkeypatch):
    monkeypatch.setattr(ad, "policy", lambda: None)
    assert not ad.judge("uh no jars that's okay", exact_wake=False, question_age_s=1.0).directed
    assert ad.judge("jarvis open safari", exact_wake=True).path == ad.EXACT_WAKE


@pytest.mark.parametrize("bad", [{"discourse_markers": ["uh", False]}, {"discourse_markers": ["uh", " "]},
                                 {"min_wake_alike": 1.5},
                                 {"wake_span": {"max_leading_markers": 1, "leading_words": 0,
                                                "trailing_words": 1}}])
def test_a_policy_that_does_not_hold_is_no_policy(monkeypatch, bad):
    from backend.core import policy_file
    real = policy_file.section
    good = real("addressee")

    def section(name, *a, **k):
        return {**good, **bad} if name == "addressee" else real(name, *a, **k)
    monkeypatch.setattr(policy_file, "section", section)
    assert ad.policy() is None


def test_the_shipped_policy_holds_with_no_read_as_a_word():
    found = ad.policy()
    assert found is not None and "no" in found["discourse_markers"]


# ------------------------------------------------------------------ nothing of what was said is kept
def test_a_verdict_holds_no_word_of_the_turn():
    text = "uh no zebrajars that's okay"
    verdict = judge(text, recognition=heard(text, {"zebrajars": 0.4}), question_age_s=2.0)
    assert "zebrajars" not in repr(verdict) and "okay" not in repr(verdict)


def test_a_low_margin_rescue_carries_doubt_and_a_clear_one_does_not():
    from backend.voice.hearing_confirm import doubt_of
    low = SimpleNamespace(rescued=ad.VOCATIVE_PHONETIC, rescue_margin=0.05)
    clear = SimpleNamespace(rescued=ad.VOCATIVE_PHONETIC, rescue_margin=0.25)
    answer = SimpleNamespace(rescued=ad.OPEN_QUESTION, rescue_margin=0.0)
    assert doubt_of(low) is not None and doubt_of(clear) is None and doubt_of(answer) is None


def test_a_rescued_turn_never_teaches_the_voiceprint(monkeypatch):
    from backend.core import voice_gate
    from backend.voice_unlock import adaptive_enrollment
    taught: List[Any] = []
    monkeypatch.setattr(adaptive_enrollment, "get_adaptive_enrollment",
                        lambda: SimpleNamespace(consider=lambda u, d: taught.append(u)))
    voice_gate._teach(SimpleNamespace(rescued=ad.VOCATIVE_PHONETIC), object())
    voice_gate._teach(SimpleNamespace(rescued=ad.OPEN_QUESTION), object())

    async def judged(audio, **kw):
        taught.append("liveness judged")                                          # its audio was analysed
        return "unknown", "test"

    async def bootstrap():
        voice_gate._learn_on_bootstrap(SimpleNamespace(learning_liveness=judged), b"x",
                                       SimpleNamespace(rescued=ad.VOCATIVE_PHONETIC),
                                       SimpleNamespace(identification=SimpleNamespace(speaker="owner"), sample=""))
        while voice_gate._LEARNING_TASKS:
            await asyncio.gather(*list(voice_gate._LEARNING_TASKS))
    asyncio.run(bootstrap())
    assert taught == []
    voice_gate._teach(SimpleNamespace(rescued=""), object())
    assert len(taught) == 1


# ------------------------------------------------------------------ the voice loop, end to end
class Proc:
    def __init__(self) -> None:
        self.seen: List[str] = []

    async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
        self.seen.append(text)
        return {"response": "Certainly."}


@pytest.fixture
def loop(monkeypatch):
    cc.reset_cancellation_registry()
    cc.reset_heard_ledger()
    monkeypatch.delenv("JARVIS_VOICE_WAKE_REQUIRED", raising=False)
    monkeypatch.setenv("JARVIS_VOICE_FOLLOWUP_WINDOW_S", "0")
    from backend.core import voice_gate
    standing = {"now": voice_gate.Standing.VERIFIED_OWNER}

    checked: List[Any] = []

    def begin(utt, **kw):
        checked.append(utt)
        return voice_gate.SpeakerCheck(utt, None, voice_gate.SpeakerResult(standing["now"], reason="test"))
    monkeypatch.setattr(voice_gate.SpeakerCheck, "begin", classmethod(lambda cls, utt, **kw: begin(utt)))
    from backend.voice import asr_context, second_hearing
    sightings: List[Any] = []
    monkeypatch.setattr(asr_context, "note_transcript", lambda text, addressed: sightings.append(addressed))
    monkeypatch.setattr(second_hearing, "unsure_below", lambda found, records=None: UNSURE)
    proc = Proc()

    async def speak(key: str, text: str) -> bool:
        return True
    vl = mvl.VoiceLoop(speak=speak, processor=proc, cutoff=lambda: Cutoff(0.1, "default"))
    return SimpleNamespace(vl=vl, proc=proc, standing=standing, sightings=sightings, voice_gate=voice_gate,
                           checked=checked)


async def say(vl, uid: str, text: str, recognition: Optional[Recognition] = None) -> None:
    payload: Dict[str, Any] = {"utterance_id": uid, "text": text}
    if recognition is not None:
        payload["recognition"] = {
            "confidence": recognition.confidence, "min_word_confidence": recognition.min_word_confidence,
            "words": [{"text": w.text, "confidence": w.confidence, "mean_confidence": w.mean_confidence,
                       "alternatives": [{"text": a.text, "delta_log_prob": a.delta_log_prob}
                                        for a in w.alternatives]} for w in recognition.words]}
    await vl.handle("turn_end", payload)
    while vl._tasks:
        await asyncio.gather(*list(vl._tasks))


def asked(vl, line: str = "Shall I close the other Finder window?") -> None:
    vl._last_line = line
    vl._voice_ended("k-question")


def outcome(vl, uid: str) -> Dict[str, Any]:
    return next(t for t in vl.turns if t.get("utterance_id") == uid)


def test_the_owner_answering_jarvis_s_question_without_the_name_is_heard(loop):
    async def go():
        asked(loop.vl)
        await say(loop.vl, "u1", "uh no jars that's okay")
    asyncio.run(go())
    assert loop.proc.seen == ["uh no jars that's okay"]
    assert loop.vl._question_since is None                                       # answered: the question closes
    # The turn's utterance says how it was taken: what keeps it from teaching.
    assert [u.rescued for u in loop.checked] == [ad.OPEN_QUESTION]


def test_a_tv_saying_yes_during_an_open_question_is_not_a_turn_and_nothing_of_it_is_kept(loop):
    loop.standing["now"] = loop.voice_gate.Standing.CONFIRMED_REJECTED

    async def go():
        asked(loop.vl)
        await say(loop.vl, "u1", "yes")
    asyncio.run(go())
    record = outcome(loop.vl, "u1")
    assert loop.proc.seen == [] and record["outcome"] == "dropped_not_owner" and record["text"] == ""
    assert loop.sightings == []                                                   # no bias-ledger sighting
    assert loop.vl._question_since is not None                                   # still waiting for the owner


def test_the_owner_s_name_half_heard_with_no_question_is_heard(loop):
    async def go():
        await say(loop.vl, "u1", "bring Finder back jars", heard("bring Finder back jars", {"jars": 0.4}))
    asyncio.run(go())
    assert loop.proc.seen == ["bring Finder back jars"]
    assert loop.vl.addressee_counts == {ad.VOCATIVE_PHONETIC: 1} and loop.sightings == []


def test_the_owner_talking_to_someone_else_about_jars_is_not_a_turn(loop):
    async def go():
        await say(loop.vl, "u1", "put the pasta sauce in the jars",
                  heard("put the pasta sauce in the jars", {"jars": 0.4}))
    asyncio.run(go())
    assert loop.proc.seen == [] and outcome(loop.vl, "u1")["outcome"] == "not_addressed"
    assert loop.vl.addressee_counts == {"not_directed": 1}


def test_a_line_that_asks_nothing_closes_the_question(loop):
    async def go():
        asked(loop.vl)
        asked(loop.vl, "Done. The window is closed.")
        await say(loop.vl, "u1", "uh no jars that's okay")
    asyncio.run(go())
    assert loop.proc.seen == [] and outcome(loop.vl, "u1")["outcome"] == "not_addressed"


def test_with_the_name_the_turn_is_as_it_always_was(loop):
    async def go():
        await say(loop.vl, "u1", "jarvis open safari")
    asyncio.run(go())
    assert loop.proc.seen == ["jarvis open safari"] and loop.sightings == [True]
    assert loop.vl.addressee_counts == {}                                         # never judged: it named JARVIS


def test_a_question_withdrawn_with_no_new_line_is_no_longer_waiting(loop):
    async def go():
        asked(loop.vl)
        loop.vl._last_line = ""                                                   # the task that asked was withdrawn
        await say(loop.vl, "u1", "uh no jars that's okay")
    asyncio.run(go())
    assert loop.proc.seen == [] and outcome(loop.vl, "u1")["outcome"] == "not_addressed"


def test_an_open_consent_question_is_a_question_too(loop, monkeypatch):
    from backend.core import ghost_task
    monkeypatch.setattr(ghost_task, "awaiting", lambda: [object()])

    async def go():
        asked(loop.vl, "I'll wait for your word on the move.")                   # the line itself asked nothing
        await say(loop.vl, "u1", "yes go ahead")
    asyncio.run(go())
    assert loop.proc.seen == ["yes go ahead"]


def test_a_rescued_turn_teaches_neither_the_tap_shadow_nor_the_onset_record(loop, monkeypatch):
    """Both taps heard it, and the onset's quick match judged it: for a turn
    named JARVIS both are kept to learn from; a rescued one keeps neither."""
    from backend.core.command_identity import Utterance
    from backend.voice_unlock import tap_shadow
    taught: List[Any] = []
    monkeypatch.setattr(tap_shadow, "teach", lambda utt, processed: taught.append("shadow") or asyncio.sleep(0))
    monkeypatch.setattr(loop.vl, "_keep_onset", lambda *a, **k: taught.append("onset") or asyncio.sleep(0))
    monkeypatch.setattr(loop.vl, "_utterance_of", lambda sample: Utterance(client="t", audio=b"wav", spoken=True))

    async def go():
        for uid, text in (("u1", "jarvis open safari"), ("u2", "bring Finder back jars")):
            loop.vl._processed[uid] = (b"processed",)
            done = asyncio.get_running_loop().create_future()
            done.set_result(SimpleNamespace(drop_turn=False, reason=""))
            loop.vl._verdicts[uid] = done
            recognition = heard(text, {"jars": 0.4}) if uid == "u2" else None
            await say(loop.vl, uid, text, recognition)
            yield_point = list(taught)
            taught.clear()
            seen.append(yield_point)
    seen: List[Any] = []
    asyncio.run(go())
    assert sorted(seen[0]) == ["onset", "shadow"] and seen[1] == []
