"""The recogniser's vocabulary follows what JARVIS remembers: the names in its
recent memory reach the daemon's phrase list, on the memory's own events."""
from __future__ import annotations

import asyncio
import types
from typing import List

import pytest

from backend.core import voice_memory as vm
from backend.voice import asr_context as ac


def M(kind: str, at: float, text: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(kind=kind, at=at, text=text)


ROWS = [
    M(vm.ACTIVITY, 100, "Code: Ghost Five — unified_supervisor.py"),
    M(vm.ACTIVITY, 90, "Safari: How to bake bread - Google Search"),
    M(vm.TURN, 80, "user: open ghost five and tell Zach I'm late\n"
                   "did: send_message -> Sent to Zach Miller in Messages\n"
                   "JARVIS: Done. I told Zach you're running late."),
    M(vm.TURN, 70, "user: what is the GLM model\nJARVIS: GLM-5.3 is the planning model. I use it to plan."),
    M(vm.TURN, 60, "user: how are you\nJARVIS: Open to anything. GLM-5.3 plans it."),
    M(vm.FACT, 50, "My project is called Ghost Five."),
    M(vm.FACT, 40, "Goat Fife is my dog."),
    M(vm.ACTIVITY, 30, "Terminal"),
]


def test_names_come_only_from_what_the_user_said_or_confirmed():
    """A window's title, what an action returned and JARVIS's replies teach
    the recogniser nothing (they once taught it "the dock" from its own
    answers); a fact the user gave does, and the user's words do once
    written the same way twice."""
    phrases = ac.memory_phrases(ROWS, 20)
    assert phrases == ["ghost five"]                       # the fact: "My project is called Ghost Five."
    for unsourced in ("google search", "messages", "zach miller", "glm 5 3"):
        assert unsourced not in phrases, unsourced         # titles, action results, JARVIS's replies


def test_what_only_the_recogniser_wrote_once_does_not_teach_the_recogniser():
    phrases = ac.memory_phrases(ROWS, 20)
    assert "goat fife" not in phrases                     # begins its sentence, written nowhere else
    assert "zach" not in phrases                          # the user's words, once
    once = ROWS + [M(vm.TURN, 20, "user: is Zach coming\nJARVIS: I don't know where Zach is.")]
    assert "zach" not in ac.memory_phrases(once, 20)       # "Zach I'm" above is another run: still once
    again = once + [M(vm.TURN, 10, "user: did Zach call\nJARVIS: No.")]
    assert "zach" in ac.memory_phrases(again, 20)         # the user wrote it the same way in two turns


def test_a_capital_that_only_begins_a_sentence_or_a_title_word_is_not_a_name():
    phrases = ac.memory_phrases(ROWS, 20)
    for ordinary in ("open", "done", "sent", "how", "my", "code", "safari", "terminal"):
        assert ordinary not in phrases, ordinary


def test_the_list_is_bounded_by_the_policy_and_can_be_switched_off(monkeypatch):
    from backend.core import policy_file

    many = ROWS + [M(vm.FACT, 45, "My sister is called Ada Lovelace.")]
    assert ac.memory_phrases(many, 1) == ["ghost five"]
    assert ac.memory_phrases(many, 0) == [] and ac.memory_phrases([], 5) == []
    real = policy_file.section
    said = dict(real("asr_bias"))

    def section(name):
        return dict(said) if name == "asr_bias" else real(name)
    monkeypatch.setattr(policy_file, "section", section)
    said["memory_phrases"] = 1
    assert ac.memory_phrases(many) == ["ghost five"]
    said["memory_phrases"] = 0
    assert asyncio.run(ac.remembered_phrases()) == []      # off: the memory is not even read
    said.pop("memory_phrases")
    assert ac.memory_phrase_limit() == 0                   # missing from the policy: none, and said


def _registry(remembered: List[str]):
    sent: List[List[str]] = []

    async def send(phrases, digest):
        sent.append(list(phrases))
        return True

    async def inventory():
        return [ac.InstalledApp("Notes", "/Applications/Notes.app")], []

    async def memory():
        return list(remembered)

    reg = ac.AsrContextRegistry(send, inventory=inventory, agents=lambda: ["JARVIS"], aliases=lambda: [],
                                memory=memory)
    return reg, sent


def test_remembered_names_rank_after_running_apps_and_before_installed_ones():
    async def go():
        remembered = ["ghost five"]
        reg, sent = _registry(remembered)
        await reg.handle("status", {"asr_context": {"max_phrases": 16, "digest": None}})
        await reg.handle("apps_running", {"apps": [{"name": "Safari", "active": True}]})
        await reg.wait_idle()
        assert sent[-1] == ["jarvis", "safari", "ghost five", "notes"]
        # The memory kept something new: read again and sent, with no daemon event.
        remembered.append("zach miller")
        reg.note_memory_changed(vm.TURN)
        await reg.wait_idle()
        assert sent[-1] == ["jarvis", "safari", "ghost five", "zach miller", "notes"]
        sends = reg.sends
        await reg.handle("status", {"asr_context": {"max_phrases": 16, "digest": reg.sent_digest}})   # the daemon holds it
        reg.note_memory_changed(vm.ACTIVITY)                 # nothing new in it: nothing is sent
        await reg.wait_idle()
        assert reg.sends == sends and reg.status()["remembered"] == 2
    asyncio.run(go())


def test_a_registry_without_a_memory_is_the_one_it_always_was():
    async def go():
        sent: List[List[str]] = []

        async def send(phrases, digest):
            sent.append(list(phrases))
            return True

        async def inventory():
            return [], []
        reg = ac.AsrContextRegistry(send, inventory=inventory, agents=lambda: ["JARVIS"], aliases=lambda: [])
        await reg.handle("status", {"asr_context": {"max_phrases": 8, "digest": None}})
        reg.note_memory_changed()
        await reg.wait_idle()
        assert sent == [["jarvis"]]
    asyncio.run(go())


def test_a_memory_that_cannot_be_read_costs_the_list_nothing():
    async def go():
        sent: List[List[str]] = []

        async def send(phrases, digest):
            sent.append(list(phrases))
            return True

        async def inventory():
            return [], []

        async def broken():
            raise RuntimeError("the file is locked")
        reg = ac.AsrContextRegistry(send, inventory=inventory, agents=lambda: ["JARVIS"], aliases=lambda: [],
                                    memory=broken)
        await reg.handle("status", {"asr_context": {"max_phrases": 8, "digest": None}})
        await reg.wait_idle()
        assert sent == [["jarvis"]]
    asyncio.run(go())


def test_the_memory_says_when_it_kept_something(tmp_path, monkeypatch):
    """Turns, activities and facts each announce themselves -- once written --
    and the names the USER gave are then what ``remembered_phrases`` returns:
    the fact's, never the window title's nor JARVIS's reply's."""
    monkeypatch.setenv(vm.PATH_ENV, str(tmp_path / "memory.db"))
    vm.reset_for_tests()

    async def go():
        memory = vm.VoiceMemory(tmp_path / "memory.db", embed=lambda texts: [[1.0, 0.0] for _ in texts], model="t")
        monkeypatch.setattr(vm, "get_voice_memory", lambda: memory)
        kept: List[str] = []
        memory.subscribe(kept.append)
        memory.subscribe(kept.append)                         # the same listener is told once
        memory.record_activity(10.0, 70.0, "Code", "Ghost Five — notes.md")
        memory.record_turn("where is the review", "It is in Ghost Five.", at=20.0)
        memory.record_turn("", "nothing was asked", at=30.0)   # not kept: not announced
        await memory.settle()
        await memory.remember("my dentist is Doctor Okafor")
        await memory.remember("my dentist is Doctor Okafor")   # already known: nothing new
        await asyncio.sleep(0)
        assert sorted(kept) == sorted([vm.ACTIVITY, vm.TURN, vm.FACT])
        phrases = await ac.remembered_phrases()
        await memory.close()
        return phrases
    assert asyncio.run(go()) == ["doctor okafor"]
