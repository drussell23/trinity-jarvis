"""The three tracks' seams, driven together -- $0, no network, no live audio.

Each track passed its own tests; the handoffs between them had not run
together. Here the REAL merged code of each runs in one turn, with stand-ins
only at the edges (the DoubleWord stub, the agents behind the orchestrator,
the speaker verifier's answer):

1. A doubtful mutating turn, end to end: the voice loop (D-1 recognition, D-3
   second hearing, D-4.2 lattice + senses, D-4.3 arbiter) hands its utterance
   to the two-brain turn (#1 speaker gate, #5 budgets, D-4.4 confirm-back on
   the planned step); the user's "yes" releases exactly that step, once.
2. A rejected voice (the TV) inside an open follow-up window: no paid read in
   context, no confirm-back, the turn is not admitted.
3. A stop while a confirm-back waits, and while a step is working: nothing
   acts, and the step's wait ends with the turn.
4. A clear, confident turn: no second hearing, no senses, no arbiter, and the
   prompt's cached tiers are byte-for-byte the same as before D-4.
"""
from __future__ import annotations

import asyncio
import time
import types
from typing import Any, Dict, List

import pytest

from backend.core import command_identity as ci
from backend.core import ghost_task, intent_audit, voice_gate
from backend.core import voice_brain_lane as lane
from backend.voice import contextual_arbiter as ca
from backend.voice import hearing_confirm as hc
from backend.voice import second_hearing as sh
from backend.voice import witnesses as wt

# the two-brain turn's own world: the DW stub, the agents, the pinned gate marks
from tests.core.test_voice_two_brain import _pinned_marks, go, plan, step, turn, world  # noqa: F401


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    ghost_task.reset_for_tests()

    async def admitted(found):
        return None          # the memory authority's admission is tested in tests/core/test_memory_authority.py
    monkeypatch.setattr(sh, "admit", admitted)
    yield
    ghost_task.reset_for_tests()


def payload(uid: str, text: str, weak: float, *, weakest: int = 1) -> Dict[str, Any]:
    """A turn_end from the daemon: every word sure but the *weakest*-th, at *weak*."""
    return {"utterance_id": uid, "text": text,
            "recognition": {"confidence": 0.8, "min_word_confidence": weak, "words": [
                {"text": w, "confidence": weak if i == weakest else 0.97, "mean_confidence": 0.97,
                 "alternatives": [{"text": "text", "delta_log_prob": -1.0}] if i == weakest else []}
                for i, w in enumerate(text.split())]},
            "acoustics": {"snr_db": 40.0, "clipped_onset": False}}


def standing(monkeypatch, value: voice_gate.Standing) -> None:
    async def answered(self):
        return voice_gate.SpeakerResult(value, reason=f"test: {value.value}")
    monkeypatch.setattr(voice_gate.SpeakerCheck, "result", answered)


class Paid:
    """The voice lane's fast brain, counted: what it was asked, by whom.
    :meth:`restore` puts the real lane back (for the turn's own half)."""

    def __init__(self, monkeypatch, proposal: Any = None) -> None:
        self.calls: List[str] = []
        self.proposal = proposal
        self._real = (lane.lane_decision, lane.call, voice_gate.SpeakerCheck.result)
        monkeypatch.setattr(lane, "lane_decision", lambda: lane.LaneDecision(True, "test"))
        monkeypatch.setattr(lane, "call", self.call)

    def restore(self, monkeypatch) -> None:
        decision, call_, result = self._real
        monkeypatch.setattr(lane, "lane_decision", decision)
        monkeypatch.setattr(lane, "call", call_)
        monkeypatch.setattr(voice_gate.SpeakerCheck, "result", result)

    async def call(self, role, messages, *, caller_id, tools=None, max_tokens=None, temperature=None):
        self.calls.append(caller_id)
        if caller_id == "contextual-arbiter" and self.proposal is not None:
            return "", types.SimpleNamespace(tool_calls=(types.SimpleNamespace(name=ca.TOOL_NAME,
                                                                               arguments=self.proposal),))
        return "", types.SimpleNamespace(tool_calls=())


def heard_by_loop(monkeypatch, text: str, weak: float, *, followup: bool = False, uid: str = "u1"):
    """One turn through the REAL voice loop; what it handed the processor --
    with the speaker check every gate decision of it would reuse."""
    from tests.audio.test_mac_voice_loop import Proc, loop_with, pcm, settle

    class Seeing(Proc):
        async def process_command(self, text: str, request_id: str = "") -> Dict[str, Any]:
            out = await super().process_command(text, request_id)
            self.seen[-1]["check"] = voice_gate.current_speaker_check()
            return out
    proc = Seeing(sentences=("Done.",))

    async def run():
        vl, _ = loop_with(proc)
        if followup:
            vl._open_followup()
        await vl.handle("voice_sample_processed", {"utterance_id": uid, "sample_rate": 16000}, pcm(v=0.2))
        await vl.handle("turn_end", payload(uid, text, weak))
        await settle()
        for t in list(vl._tasks):
            await asyncio.wait_for(t, 5)
        return vl
    vl = asyncio.run(run())
    return proc, vl


# -- 1. a doubtful mutating turn, end to end ---------------------------------------------------------

def test_a_doubtful_send_is_read_in_context_confirmed_and_sent_once_on_the_yes(world, monkeypatch):
    from tests.core.dw_stub import StubDW, call, say
    from tests.core.test_ghost_workspace_part4 import _Brain as Judge
    from tests.core.test_part5_pr4 import _no_audit

    # The loop's half: "jarvis next sam running late" -- "next" unsure, the
    # second hearing heard "text"; the arbiter proposes it, the code checks it.
    standing(monkeypatch, voice_gate.Standing.VERIFIED_OWNER)
    monkeypatch.setattr(sh, "listen", lambda w, f: ("jarvis text sam running late", 0.9))
    gathered: List[int] = []

    async def gather(*a, **k):
        gathered.append(1)
        return (wt.Witness("abilities", "What JARVIS can do: send message."),)
    monkeypatch.setattr(wt, "gather", gather)
    paid = Paid(monkeypatch, {"changes": [{"from": 1, "to": 1, "text": "text", "because": "second_hearing"}],
                              "confidence": 0.9})
    proc, _vl = heard_by_loop(monkeypatch, "jarvis next sam running late", 0.3)
    (handed,) = proc.seen
    utterance = handed["utt"]
    assert paid.calls == ["contextual-arbiter"] and gathered == [1]                  # D-4.2 + D-4.3, once
    assert utterance.second_hearing is not None                                     # D-3
    assert utterance.contextual_reading.text == "jarvis text sam running late"      # checked, rebuilt
    assert handed["check"].utterance is utterance        # the turn's one identification, for THIS utterance

    # The turn's half: the REAL two-brain turn with that utterance. The plan's
    # send acts, so D-4.4 asks before it.
    paid.restore(monkeypatch)
    _no_audit(monkeypatch)
    monkeypatch.setattr(intent_audit, "_default_brain", Judge({"answer": "yes", "quote": "yes"}))

    async def asks(goal, capability, args, doubt, found):
        return "Send Sam the message running late?"
    monkeypatch.setattr(hc, "compose", asks)
    spoken = ci.Utterance(client="page", audio=b"RIFF-doubtful", spoken=True,
                          second_hearing=utterance.second_hearing,
                          contextual_reading=utterance.contextual_reading)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "text Sam running late", "say": ""}))
            dw.script("plan", call("run_steps", plan(step("s1", "send Sam running late", "send_email"))))
            first, _ = await turn(world, dw, "jarvis text sam running late", utterance=spoken)
            sent_before_yes = len(world.agents.calls)
            asked = list(world.said)
            dw.script("turn", say("Sure."))
            dw.script("plan", say("Sent."))
            await turn(world, dw, "yes", request_id="r2",
                       utterance=ci.Utterance(client="page", audio=b"RIFF-yes", spoken=True))
            return first, sent_before_yes, asked
    first, sent_before_yes, asked = go(scenario)
    assert first["pending"] is True and sent_before_yes == 0                        # nothing sent on doubt
    assert "Send Sam the message running late?" in asked[-1]
    assert [c["capability"] for c in world.agents.calls] == ["send_email"]          # released once, by the yes
    assert ghost_task.awaiting() == []


# -- 2. the TV in the room, inside the follow-up window ------------------------------------------------

def test_a_rejected_voice_in_the_follow_up_window_is_never_read_in_context_or_paid_for(monkeypatch):
    standing(monkeypatch, voice_gate.Standing.CONFIRMED_REJECTED)
    listened: List[int] = []
    monkeypatch.setattr(sh, "listen", lambda w, f: listened.append(1) or ("set a reminder for four", 0.8))
    paid = Paid(monkeypatch, {"changes": [], "confidence": 0.9})
    proc, vl = heard_by_loop(monkeypatch, "had a reminder for it", 0.28, followup=True, uid="tv")
    assert paid.calls == []                                                          # $0, nothing read in context
    assert ghost_task.awaiting() == []                                               # no confirm-back
    assert [t["outcome"] for t in vl.turns if t["utterance_id"] == "tv"] != ["answered"]  # not admitted
    handed = proc.seen[0]["utt"] if proc.seen else None
    assert handed is None or handed.contextual_reading is None


def test_a_rejected_voice_that_says_the_wake_word_is_asked_again_never_read_in_context(monkeypatch):
    """The TV says "jarvis ...": addressed, so the policy's rule is to ask
    again rather than drop it -- still not a turn that proceeds, so nothing
    is paid for or read in context."""
    rule = voice_gate.turn_rule(voice_gate.Standing.CONFIRMED_REJECTED, addressed=True)[0]
    assert rule not in (voice_gate.TURN_PROCEED, voice_gate.TURN_DROP)        # the case this test is for
    standing(monkeypatch, voice_gate.Standing.CONFIRMED_REJECTED)
    monkeypatch.setattr(sh, "listen", lambda w, f: ("set a reminder for four", 0.8))
    paid = Paid(monkeypatch, {"changes": [], "confidence": 0.9})
    heard_by_loop(monkeypatch, "jarvis had a reminder for it", 0.28, uid="tv-addressed")
    assert paid.calls == []


def test_an_owner_in_the_same_window_is_read_in_context(monkeypatch):
    """The fix holds back the TV, not the owner: the same turn, the owner's voice, is read."""
    standing(monkeypatch, voice_gate.Standing.VERIFIED_OWNER)
    monkeypatch.setattr(sh, "listen", lambda w, f: ("set a reminder for four", 0.8))
    paid = Paid(monkeypatch, {"changes": [], "confidence": 0.9})
    heard_by_loop(monkeypatch, "had a reminder for it", 0.28, followup=True, uid="me")
    assert paid.calls == ["contextual-arbiter"]


def test_a_turn_stopped_while_its_speaker_is_checked_ends_its_check_too(monkeypatch):
    """Stopped before the rule answered: the turn ends, and its check and rule end with it."""
    from backend.core import command_cancel as cc
    from tests.audio.test_mac_voice_loop import Proc, loop_with, pcm, settle
    monkeypatch.setattr(sh, "listen", lambda w, f: ("set a reminder for four", 0.8))
    paid = Paid(monkeypatch, {"changes": [], "confidence": 0.9})
    release = asyncio.Event()

    async def slow(self):
        await release.wait()
        return voice_gate.SpeakerResult(voice_gate.Standing.VERIFIED_OWNER, reason="late")
    monkeypatch.setattr(voice_gate.SpeakerCheck, "result", slow)
    ended: List[Any] = []
    real_cancel = voice_gate.SpeakerCheck.cancel
    monkeypatch.setattr(voice_gate.SpeakerCheck, "cancel", lambda self: ended.append(self) or real_cancel(self))
    proc = Proc(sentences=("Done.",))

    async def run():
        vl, _ = loop_with(proc)
        await vl.handle("voice_sample_processed", {"utterance_id": "u9", "sample_rate": 16000}, pcm(v=0.2))
        task = asyncio.ensure_future(vl.handle("turn_end", payload("u9", "jarvis had a reminder for it", 0.28)))
        deadline = time.monotonic() + vl.verdict_wait_s() + 5        # the onset verdict is waited on first
        while not vl._command_of.get("u9") and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        cc.cancel_command(vl._command_of["u9"], "test: stopped")
        await asyncio.wait_for(task, 5)
        await settle()
        release.set()
        return vl
    vl = asyncio.run(run())
    assert paid.calls == [] and proc.seen == []
    assert [t["outcome"] for t in vl.turns if t["utterance_id"] == "u9"] == ["interrupted"]
    assert ended                                                                     # its check ended with it


# -- 3. a stop while a confirm-back waits, and while a step works ----------------------------------------

def test_a_stop_while_the_confirm_back_waits_sends_nothing(world, monkeypatch):
    from tests.core.dw_stub import StubDW, call, say
    from tests.core.test_ghost_workspace_part4 import _Brain as Judge
    from tests.core.test_part5_pr4 import _no_audit
    _no_audit(monkeypatch)
    monkeypatch.setattr(intent_audit, "_default_brain", Judge({"answer": "no", "quote": "stop"}))

    async def asks(*a, **k):
        return "Send Sam the message running late?"
    monkeypatch.setattr(hc, "compose", asks)
    doubtful = ci.Utterance(client="page", audio=b"RIFF-doubt", spoken=True, contextual_reading=ca.Reading(
        "jarvis next sam running late", "jarvis text sam running late",
        (ca.Change(1, 1, "next", "text", "second_hearing"),), 0.9))

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "text Sam running late", "say": ""}))
            dw.script("plan", call("run_steps", plan(step("s1", "send Sam running late", "send_email"))))
            await turn(world, dw, "jarvis text sam running late", utterance=doubtful)
            dw.script("turn", say("Okay."))
            await turn(world, dw, "stop", request_id="r2",
                       utterance=ci.Utterance(client="page", audio=b"RIFF-stop", spoken=True))
    go(scenario)
    assert world.agents.calls == [] and ghost_task.awaiting() == []
    assert hc.DECLINED_SAID in " ".join(world.said)


def test_a_stop_while_a_step_works_ends_its_wait_at_once(world, monkeypatch):
    """#71068: a plan's waits stop on cancel -- the turn ends within the stop's own
    bound, not the step's (stand-in) 30 s, and nothing after it runs."""
    from backend.core import command_cancel as cc
    from tests.core.dw_stub import StubDW, call
    from tests.core.test_part5_pr4 import _no_audit
    _no_audit(monkeypatch)
    started = asyncio.Event()

    async def slow(goal):
        # Waits as the desktop's own waits do (#71068): one that ends when
        # the command is stopped (command_cancel.race), never a bare sleep.
        started.set()
        await cc.race(asyncio.sleep(30))
        return {"success": True, "result": "late"}
    world.agents.on("send_email", slow)

    async def scenario():
        async with StubDW() as dw:
            dw.script("turn", call("delegate", {"task": "text Sam", "say": ""}))
            dw.script("plan", call("run_steps", plan(step("s1", "send Sam running late", "send_email"),
                                                      step("s2", "send Sam a second note", "send_email",
                                                           after=("s1",)))))
            work = asyncio.ensure_future(turn(world, dw, "jarvis text sam running late", request_id="rc",
                                              utterance=ci.Utterance(client="page", audio=b"RIFF-sure",
                                                                     spoken=True)))
            await asyncio.wait_for(started.wait(), 10)
            began = time.monotonic()
            cc.cancel_command("rc", "test: stop")
            try:
                await asyncio.wait_for(work, 5)
            except Exception:  # noqa: BLE001 -- the turn may end by its stop
                pass
            return time.monotonic() - began
    took = go(scenario)
    assert took < 5
    assert [c["capability"] for c in world.agents.calls] == ["send_email"]           # s2 never started


# -- 4. a clear turn pays nothing of D-3 / D-4 ---------------------------------------------------------------

def test_a_clear_confident_turn_pays_nothing_and_its_cached_tiers_are_unchanged(world, monkeypatch):
    standing(monkeypatch, voice_gate.Standing.VERIFIED_OWNER)
    listened: List[int] = []
    monkeypatch.setattr(sh, "listen", lambda w, f: listened.append(1) or ("", 0.0))
    gathered: List[int] = []

    async def gather(*a, **k):
        gathered.append(1)
        return ()
    monkeypatch.setattr(wt, "gather", gather)
    paid = Paid(monkeypatch)
    proc, _vl = heard_by_loop(monkeypatch, "jarvis open my notes", 0.97)
    (handed,) = proc.seen
    utterance = handed["utt"]
    assert listened == [] and gathered == [] and paid.calls == []
    assert utterance.second_hearing is None and utterance.contextual_reading is None
    assert hc.doubt_of(utterance) is None                                              # no confirm-back owed

    # The prompt the brains get: Tier 1/2 byte-identical to a turn with no
    # recognition at all (what every turn was before D-1 .. D-4).
    paid.restore(monkeypatch)
    from backend.core import prompt_layout
    from tests.core.dw_stub import StubDW, say

    def system_of(u):
        async def scenario():
            async with StubDW() as dw:
                dw.script("turn", say("Opening your notes."))
                await turn(world, dw, "jarvis open my notes", utterance=u)
                system = dw.of("turn")[0].body["messages"][0]["content"]
                return system if isinstance(system, str) else "".join(b.get("text", "") for b in system)
        return go(scenario)
    plain = ci.Utterance(client=utterance.client, audio=b"RIFF0000", spoken=True)
    now = ci.Utterance(client=utterance.client, audio=b"RIFF0000", spoken=True, recognition=utterance.recognition,
                       turn_id=utterance.turn_id, acoustics=utterance.acoustics)
    a, b = system_of(plain), system_of(now)
    fa, fb = prompt_layout.declared(a), prompt_layout.declared(b)
    assert fa and fb and a[: fa[-1]] == b[: fb[-1]]
