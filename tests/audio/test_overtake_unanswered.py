"""A newer turn takes over an earlier one whose answer nobody has heard yet.

2026-11-30, live (supervisor-20261130-082521.log): JARVIS was talked over 65
times in 42 minutes, and 60 of those were the owner really speaking. 47 of
the 51 replies stopped had waited for the user to finish, and in 36 the user
had already finished a NEWER turn before the old reply began: JARVIS answered
words the user had moved past, at the user's next pause, and was stopped by
the user going on. The rule here: once a newer turn's speaker is let
through, an earlier turn that is still running with none of its answer heard
(its acknowledgement, "One second.", may have been) and no work dispatched is
stopped, its waiting lines are withdrawn from the voice, and the newer turn
runs with both turns' words.
"""
from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.audio import mac_voice_loop as mvl
from backend.audio.echo_calibration import Cutoff
from backend.core import command_cancel as cc
from backend.core import progress_feedback
from backend.core.command_identity import command_voice


@pytest.fixture(autouse=True)
def _clean(monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.support.paid_stand_ins import no_paid_lane
    no_paid_lane(monkeypatch)
    cc.reset_cancellation_registry()
    cc.reset_heard_ledger()
    monkeypatch.setenv("JARVIS_VOICE_WAKE_REQUIRED", "false")
    monkeypatch.delenv("JARVIS_VOICE_OVERTAKE_UNANSWERED", raising=False)


class Brain:
    """A command that thinks until released. Before it waits it may
    acknowledge (``ack``), dispatch work (``work``) and hand the voice its
    answer (``answer``: the line then waits in the voice, as it does for
    the floor). Every command it is given is recorded."""

    def __init__(self, *, ack: str = "", work: bool = False, answer: str = "", then_wait: bool = False,
                 stubborn: bool = False) -> None:
        self.ack, self.work, self.answer, self.then_wait = ack, work, answer, then_wait
        #: Waits without racing its stop: a command that is slow to stop
        #: (work between safe points) and so still runs once it is replaced.
        self.stubborn = stubborn
        self.seen: List[Dict[str, Any]] = []
        self.outcome: Dict[str, str] = {}
        self.release = asyncio.Event()

    async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
        sink = command_voice.get()
        self.seen.append({"text": text, "id": request_id})
        with cc.cancel_scope(request_id) as stop:
            try:
                fb = progress_feedback.current()
                if self.ack and len(self.seen) == 1:
                    fb.voice(lambda line: sink(line, "ack"))
                    await fb.acknowledge(progress_feedback.HEDGE, self.ack)
                if self.work and len(self.seen) == 1:
                    fb.work_seen()
                if self.answer and len(self.seen) == 1:
                    await sink(self.answer, "reply")
                    if not self.then_wait:
                        self.outcome[request_id] = "answer handed over"
                        return {"response": self.answer, "spoken": True}
                if self.stubborn:
                    await self.release.wait()
                else:
                    await cc.race(self.release.wait())
                stop.checkpoint()
            except cc.CommandInterrupted as why:
                self.outcome[request_id] = f"stopped: {why.reason}"
                return {"interrupted": True, "response": "", "spoken": True}
        self.outcome[request_id] = "answered"
        return {"response": f"answer to: {text}"}


class Voice:
    """The daemon's voice as the loop sees it: what it was handed, and what
    it was asked to withdraw (each withdrawal reported back as the daemon
    does: ``speech_stopped`` with ``queued``)."""

    def __init__(self) -> None:
        self.said: List[Tuple[str, str]] = []
        self.withdrawn: List[Tuple[str, str]] = []
        self.loop: Optional[mvl.VoiceLoop] = None

    async def speak(self, key: str, text: str) -> bool:
        self.said.append((key, text))
        return True

    async def stop(self, key: str, reason: str) -> bool:
        self.withdrawn.append((key, reason))
        assert self.loop is not None
        await self.loop.handle("speech_stopped", {"request_id": key, "reason": reason, "queued": True})
        return True


def loop_for(brain: Any) -> Tuple[mvl.VoiceLoop, Voice]:
    voice = Voice()
    vl = mvl.VoiceLoop(speak=voice.speak, processor=brain, cutoff=lambda: Cutoff(0.1, "default"))
    vl.stop_line = voice.stop
    voice.loop = vl
    return vl, voice


async def until(cond: Any, what: str) -> None:
    for _ in range(300):
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"never: {what}")


def key_of(voice: Voice, text: str) -> str:
    return next(k for k, t in voice.said if t == text)


async def heard_whole(vl: mvl.VoiceLoop, key: str) -> None:
    await vl.handle("speech_started", {"request_id": key})
    await vl.handle("speech_finished", {"request_id": key})


# -- the live case --------------------------------------------------------------------------------

def test_a_newer_turn_takes_over_a_reply_that_only_said_one_second() -> None:
    """09:01:01: "One second." was said, the answer waited, the owner went on."""
    async def go() -> None:
        brain = Brain(ack="One second.")
        vl, voice = loop_for(brain)
        await vl.handle("turn_end", {"utterance_id": "a", "text": "i built the senses for it"})
        await until(lambda: voice.said, "the acknowledgement was handed over")
        await heard_whole(vl, key_of(voice, "One second."))
        await vl.handle("turn_end", {"utterance_id": "b", "text": "and the memory too"})
        await until(lambda: len(brain.seen) == 2, "the newer turn ran")
        first, second = brain.seen
        assert second["text"] == "i built the senses for it and the memory too"
        await until(lambda: first["id"] in brain.outcome, "the earlier command ended")
        assert brain.outcome[first["id"]] == f"stopped: {mvl.REASON_OVERTAKEN}"
        assert vl.status()["overtaken"] == 1 and vl.status()["continuations"] == 0
        brain.release.set()
        await until(lambda: len(vl.turns) == 2, "both turns recorded")
        a = next(t for t in vl.turns if t["utterance_id"] == "a")
        assert a["superseded_by"] == "i built the senses for it and the memory too"
        # The replaced command's voice is over: its ladder is let go (the
        # newer turn's reply still waits in this voice, and keeps its own).
        await until(lambda: first["id"] not in vl._feedback_of, "the replaced turn's ladder was let go")
        assert second["id"] in vl._feedback_of
    asyncio.run(go())


def test_the_waiting_answer_is_withdrawn_from_the_voice_and_never_said() -> None:
    """The answer was handed to the voice and waits there (for the floor):
    it is withdrawn, reported stopped, and the turn's voice is over."""
    async def go() -> None:
        brain = Brain(answer="Here is what I found about the old project.")
        vl, voice = loop_for(brain)
        await vl.handle("turn_end", {"utterance_id": "a", "text": "what did i say about it"})
        await until(lambda: voice.said, "the answer was handed over")
        waiting = key_of(voice, "Here is what I found about the old project.")
        await vl.handle("turn_end", {"utterance_id": "b", "text": "actually never mind that"})
        await until(lambda: len(brain.seen) == 2, "the newer turn ran")
        assert voice.withdrawn == [(waiting, mvl.REASON_OVERTAKEN)]
        assert brain.seen[1]["text"] == "what did i say about it actually never mind that"
        assert vl.heard.unstarted(brain.seen[0]["id"]) == []
        assert not vl.heard.pending(brain.seen[0]["id"])
    asyncio.run(go())


# -- what is never taken over ---------------------------------------------------------------------

def test_an_answer_already_heard_is_never_taken_over() -> None:
    """A line of the answer began: the user heard JARVIS answer, and talking
    over it is a barge-in's to decide, not this rule's."""
    async def go() -> None:
        brain = Brain(answer="It is nine o'clock.")
        vl, voice = loop_for(brain)
        await vl.handle("turn_end", {"utterance_id": "a", "text": "what time is it"})
        await until(lambda: voice.said, "the answer was handed over")
        await vl.handle("speech_started", {"request_id": key_of(voice, "It is nine o'clock.")})
        await vl.handle("turn_end", {"utterance_id": "b", "text": "and the date"})
        await until(lambda: len(brain.seen) == 2, "the newer turn ran")
        assert brain.seen[1]["text"] == "and the date"
        assert voice.withdrawn == [] and vl.status()["overtaken"] == 0
    asyncio.run(go())


def test_the_answer_after_an_acknowledgement_counts_as_heard() -> None:
    """With an acknowledgement, the first line is not the answer -- the
    second is: once IT began, nothing is taken over."""
    async def go() -> None:
        brain = Brain(ack="One second.", answer="It started in the spring.", then_wait=True)
        vl, voice = loop_for(brain)
        await vl.handle("turn_end", {"utterance_id": "a", "text": "tell me about it"})
        await until(lambda: len(voice.said) == 2, "the acknowledgement and the answer were handed over")
        cmd = brain.seen[0]["id"]
        await heard_whole(vl, key_of(voice, "One second."))
        assert not vl.heard.answer_heard(cmd, acknowledged=True)
        await vl.handle("speech_started", {"request_id": key_of(voice, "It started in the spring.")})
        assert vl.heard.answer_heard(cmd, acknowledged=True)
        await vl.handle("turn_end", {"utterance_id": "b", "text": "go on"})
        await until(lambda: len(brain.seen) == 2, "the newer turn ran")
        assert brain.seen[1]["text"] == "go on" and vl.status()["overtaken"] == 0
        brain.release.set()
    asyncio.run(go())


def test_a_command_that_dispatched_work_is_never_taken_over() -> None:
    """Work may have changed something: running the words again could do it twice."""
    async def go() -> None:
        brain = Brain(work=True)
        vl, voice = loop_for(brain)
        await vl.handle("turn_end", {"utterance_id": "a", "text": "send the operator a message"})
        await until(lambda: brain.seen, "the earlier turn ran")
        await vl.handle("turn_end", {"utterance_id": "b", "text": "saying hello"})
        await until(lambda: len(brain.seen) == 2, "the newer turn ran")
        assert brain.seen[1]["text"] == "saying hello" and vl.status()["overtaken"] == 0
        brain.release.set()
    asyncio.run(go())


def test_a_newer_turn_whose_speaker_is_not_let_through_takes_nothing_over() -> None:
    """The TV in the room must never cancel the owner's pending answer."""
    async def go() -> None:
        from backend.core import voice_gate
        brain = Brain(ack="One second.")
        vl, voice = loop_for(brain)
        calls = {"n": 0}
        real = vl._turn_rule

        async def rule(check: Any, addressed: bool) -> Tuple[str, str]:
            calls["n"] += 1
            if calls["n"] == 1:
                return await real(check, addressed)
            return voice_gate.TURN_DROP, "not the owner (test)"
        vl._turn_rule = rule                                                   # type: ignore[assignment]
        await vl.handle("turn_end", {"utterance_id": "a", "text": "what is on my calendar"})
        await until(lambda: voice.said, "the acknowledgement was handed over")
        await vl.handle("turn_end", {"utterance_id": "b", "text": "breaking news tonight"})
        await until(lambda: any(t["utterance_id"] == "b" for t in vl.turns), "the newer turn was judged")
        assert vl.status()["overtaken"] == 0 and voice.withdrawn == []
        assert brain.seen[0]["id"] not in brain.outcome                           # still thinking
        brain.release.set()
        await until(lambda: brain.outcome.get(brain.seen[0]["id"]) == "answered", "the earlier one answered")
    asyncio.run(go())


def test_the_switch_turns_the_rule_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("JARVIS_VOICE_OVERTAKE_UNANSWERED", "off")
    assert mvl.overtake_unanswered() is False

    async def go() -> None:
        brain = Brain(ack="One second.")
        vl, voice = loop_for(brain)
        await vl.handle("turn_end", {"utterance_id": "a", "text": "first"})
        await until(lambda: voice.said, "the acknowledgement was handed over")
        await vl.handle("turn_end", {"utterance_id": "b", "text": "second"})
        await until(lambda: len(brain.seen) == 2, "the newer turn ran")
        assert brain.seen[1]["text"] == "second" and vl.status()["overtaken"] == 0
        brain.release.set()
    asyncio.run(go())


def test_the_switch_defaults_on() -> None:
    assert mvl.overtake_unanswered() is True


# -- the parts --------------------------------------------------------------------------------------

def test_the_heard_record_tells_an_answer_from_its_acknowledgement() -> None:
    h = mvl.HeardTracker()
    h.sent("c", "c#1", "One second.")
    h.sent("c", "c#2", "The answer.")
    assert h.unstarted("c") == ["c#1", "c#2"]
    h.started("c#1")
    assert not h.answer_heard("c", acknowledged=True) and h.answer_heard("c", acknowledged=False)
    assert h.unstarted("c") == ["c#2"]
    h.finished("c#2")                                  # finished implies it started
    assert h.answer_heard("c", acknowledged=True) and h.unstarted("c") == []
    h.sent("d", "d#1", "Cut before it began.")
    h.cut("d#1")
    assert h.unstarted("d") == [] and not h.answer_heard("d", acknowledged=False)
    assert h.unstarted("nobody") == [] and not h.answer_heard("nobody", acknowledged=False)


def test_withdrawing_lines_never_raises_and_needs_a_voice() -> None:
    async def go() -> None:
        vl, voice = loop_for(Brain())
        vl.heard.sent("c", "c#1", "one")
        vl.heard.sent("c", "c#2", "two")
        asked: List[str] = []

        async def broken(key: str, reason: str) -> bool:
            asked.append(key)
            raise RuntimeError("daemon gone")
        vl.stop_line = broken
        await vl._withdraw_lines("c", "why")                   # both asked, despite the first failing
        assert asked == ["c#1", "c#2"]
        vl.stop_line = None
        await vl._withdraw_lines("c", "why")                   # no voice: nothing to ask
    asyncio.run(go())


def test_a_continuation_withdraws_its_fragments_waiting_lines_too() -> None:
    """The continuation path had the same gap: its fragment's command was
    stopped, but a line it had handed the voice still waited, and was said."""
    async def go() -> None:
        brain = Brain(answer="Opening a new tab.")
        vl, voice = loop_for(brain)
        await vl.handle("turn_end", {"utterance_id": "f", "text": "open a new tab"})
        await until(lambda: voice.said, "the fragment's line was handed over")
        await vl.handle("turn_end", {"utterance_id": "w", "continues": "f", "text": "open a new tab in chrome"})
        await until(lambda: len(brain.seen) == 2, "the whole request ran")
        assert voice.withdrawn == [(key_of(voice, "Opening a new tab."), mvl.REASON_CONTINUATION)]
        assert vl.status()["continuations"] == 1 and vl.status()["overtaken"] == 0
        assert brain.seen[1]["text"] == "open a new tab in chrome"                # the daemon's words, not joined
    asyncio.run(go())


def test_install_wires_the_line_stop_to_the_link() -> None:
    class Link:
        def __init__(self) -> None:
            self._config = lambda: {}
            self.stopped: List[Tuple[Any, Any]] = []

        def on(self, k: str, h: Any) -> None:
            pass

        async def _send(self, p: Dict[str, Any]) -> bool:
            return True

        async def stop(self, request_id: Optional[str] = None, reason: str = "backend_stop") -> bool:
            self.stopped.append((request_id, reason))
            return True

    async def go() -> None:
        link = Link()
        vl = mvl.install(link, processor=Brain())
        assert await vl.stop_line("x#1", "why") and link.stopped == [("x#1", "why")]
    asyncio.run(go())


def test_a_third_turn_takes_over_the_merged_one_without_saying_the_first_twice() -> None:
    """A replaced command can still be running (slow to reach its safe
    point): it is never taken over again, and the newer turn carries the
    words already merged into the one it takes over."""
    async def go() -> None:
        brain = Brain(stubborn=True)
        vl, voice = loop_for(brain)
        for uid, words in (("a", "one"), ("b", "two"), ("c", "three")):
            await vl.handle("turn_end", {"utterance_id": uid, "text": words})
            await until(lambda n=len(brain.seen): len(brain.seen) > n - 0 and any(
                s["text"].endswith(words) for s in brain.seen), f"turn {uid} ran")
        assert [s["text"] for s in brain.seen] == ["one", "one two", "one two three"]
        assert vl.status()["overtaken"] == 2
        brain.release.set()
    asyncio.run(go())


def test_an_answer_heard_while_the_newer_turn_is_judged_is_not_taken_over() -> None:
    """The takeover waits for the newer turn's speaker; if the earlier answer
    began meanwhile, the user heard it -- it is no longer unanswered."""
    async def go() -> None:
        brain = Brain(answer="It is nine o'clock.")
        vl, voice = loop_for(brain)
        judged = asyncio.Event()
        real = vl._turn_rule
        calls = {"n": 0}

        async def rule(check: Any, addressed: bool) -> Tuple[str, str]:
            calls["n"] += 1
            if calls["n"] == 2:
                await judged.wait()                    # the newer turn's speaker, not known yet
            return await real(check, addressed)
        vl._turn_rule = rule                                                   # type: ignore[assignment]
        await vl.handle("turn_end", {"utterance_id": "a", "text": "what time is it"})
        await until(lambda: voice.said, "the answer was handed over")
        await vl.handle("turn_end", {"utterance_id": "b", "text": "and the date"})
        await until(lambda: calls["n"] == 2, "the newer turn is being judged")
        await vl.handle("speech_started", {"request_id": key_of(voice, "It is nine o'clock.")})
        judged.set()
        await until(lambda: len(brain.seen) == 2, "the newer turn ran")
        assert brain.seen[1]["text"] == "and the date"
        assert voice.withdrawn == [] and vl.status()["overtaken"] == 0
    asyncio.run(go())
