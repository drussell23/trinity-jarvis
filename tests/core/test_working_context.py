"""One working context per command, shared by its brains and its senses.

The fast and deep brains read the turn's notes; sight was handed a goal and
nothing else; and a fact about the user reached a turn only when the request
happened to resemble it -- "I live in Lisbon" was not there when they asked
about the weather. Now what stands about the user is given to every turn,
memory is read once per command, and whatever the command starts reads the
same answer.
"""
from __future__ import annotations

import ast
import asyncio
import inspect
import time
from pathlib import Path
from typing import Any, List

import pytest

from backend.core import voice_memory as vm
from backend.core import working_context as wc
from backend.core.ouroboros.governance.semantic_index import _StdlibHashingEmbedder

REPO = Path(__file__).resolve().parents[2]
T0 = 1_700_000_000.0


@pytest.fixture
def path(tmp_path):
    return tmp_path / "mem" / "memory.db"


@pytest.fixture
def store(path, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_RECALL_MIN_SIMILARITY", "0.2")
    monkeypatch.setenv("JARVIS_MEMORY_TURN_RETENTION_DAYS", "0")
    hashing = _StdlibHashingEmbedder()
    return lambda embed=None: vm.VoiceMemory(path, embed=embed or hashing.embed, model="hashing")


def go(coro):
    return asyncio.run(coro)


def fact(key, value, turn, *, source=vm.EXPLICIT, confidence=0.9, expires_at=None, text=None):
    return {"op": "set", "key": key, "value": value, "text": text or f"{key}: {value}", "source": source,
            "confidence": confidence, "source_turn_id": turn, "expires_at": expires_at, "replaces": None}


async def found(memory, *facts, said="I told you about myself"):
    """Keep one turn and what was found in it."""
    memory.record_turn(said, "Okay.", command_id=f"c{time.monotonic_ns()}", at=T0)
    await memory.settle()
    batch = await memory.extraction_batch(now=T0 + 100, quiet_s=0, idle_s=600, max_turns=12, max_chars=6000,
                                          turn_chars=600, context_turns=0)
    turn = batch["turns"][-1]["id"]
    return await memory.commit_extraction({t["id"]: t["revision"] for t in batch["turns"]}, [turn],
                                          [dict(f, source_turn_id=turn) for f in facts], served_by="test")


# ------------------------------------------------------------------ what stands is given to every turn
def test_what_stands_about_the_user_is_given_whatever_they_ask(store):
    async def run():
        memory = store()
        await found(memory, fact("profile.home_city", "Lisbon", 0, text="The user lives in Lisbon."))
        about, bearing = await memory.context_parts("what is the weather like")
        notes = await memory.context_for("what is the weather like")
        await memory.close()
        return about, bearing, notes
    about, bearing, notes = go(run())
    assert about.startswith("What you know about the user") and "- The user lives in Lisbon. (they said so)" in about
    assert bearing == "" and notes == about                            # nothing else bears on the weather


def test_a_fact_said_again_does_not_reorder_what_stands(store):
    """What stands is a prompt's second tier, held in the provider's cache:
    its text changes only when a fact does. Ordered by recency it changed
    whenever the user repeated one."""
    async def run():
        memory = store()
        await found(memory, fact("profile.coffee", "mocha", 0, text="coffee: mocha"),
                    fact("profile.city", "Lisbon", 0, text="city: Lisbon"),
                    fact("profile.name", "Sam", 0, text="name: Sam"))
        before = (await memory.context_parts(""))[0]
        await found(memory, fact("profile.city", "Lisbon", 0, text="city: Lisbon"), said="as I said, I live in Lisbon")
        again = (await memory.context_parts(""))[0]
        await found(memory, fact("profile.tea", "green", 0, text="tea: green"), said="and I like green tea")
        more = (await memory.context_parts(""))[0]
        await memory.close()
        return before, again, more
    before, again, more = go(run())
    lines = [line for line in before.split("\n") if line.startswith("- ")]
    assert lines == ["- city: Lisbon (they said so)", "- coffee: mocha (they said so)", "- name: Sam (they said so)"]
    assert again == before
    assert [line for line in more.split("\n") if line.startswith("- ")] == lines + ["- tea: green (they said so)"]


def test_the_surest_stand_first_and_only_so_many(store, monkeypatch):
    async def run():
        memory = store()
        await memory.remember("always answer me in metric units")
        await found(memory,
                    fact("profile.guess_low", "a", 0, source=vm.INFERRED, confidence=0.71, text="guess low"),
                    fact("profile.guess_high", "b", 0, source=vm.INFERRED, confidence=0.95, text="guess high"),
                    fact("profile.said", "c", 0, source=vm.EXPLICIT, confidence=0.8, text="said outright"))
        every = (await memory.context_parts(""))[0]
        monkeypatch.setenv("JARVIS_MEMORY_STANDING_FACTS", "2")
        two = (await memory.context_parts(""))[0]
        monkeypatch.setenv("JARVIS_MEMORY_STANDING_FACTS", "0")
        none = (await memory.context_parts(""))[0]
        await memory.close()
        return every, two, none
    every, two, none = go(run())
    lines = [line for line in every.split("\n") if line.startswith("- ")]
    # WHICH facts stand is by sureness (said before worked out, then by
    # confidence); they are READ in the order of their keys, so the text
    # changes only when a fact does (core.prompt_layout's second tier).
    said, worked_out = ["- always answer me in metric units (they said so)", "- said outright (they said so)"], \
        ["- guess high (worked out, not said)", "- guess low (worked out, not said)"]
    assert sorted(lines) == sorted(said + worked_out)
    assert sorted(line for line in two.split("\n") if line.startswith("- ")) == sorted(said) and none == ""
    assert "ask rather than assert" in every


def test_a_fact_past_its_end_or_ended_does_not_stand(store):
    async def run():
        memory = store()
        soon = time.time() + 86400
        await found(memory,
                    fact("schedule.dentist", "Friday", 0, expires_at=soon, text="Dentist on Friday."),
                    fact("schedule.old_trip", "over", 0, expires_at=time.time() - 60, text="A trip that is over."),
                    fact("profile.owns_boat", "yes", 0, text="Owns a boat."))
        await memory.forget("Owns a boat")
        about = (await memory.context_parts("anything"))[0]
        await memory.close()
        return about, soon
    about, soon = go(run())
    assert "A trip that is over." not in about and "Owns a boat." not in about
    until = time.strftime("%Y", time.localtime(soon))
    assert "- Dentist on Friday. (they said so; until " in about and until in about


def test_a_standing_fact_is_not_said_twice_when_the_request_also_resembles_it(store):
    async def run():
        memory = store()
        await found(memory, fact("profile.home_city", "Lisbon", 0, text="The user lives in Lisbon."))
        memory.record_turn("book me a table at the Lisbon harbour restaurant", "Booked for eight.", at=T0 - 9000)
        await memory.settle()
        about, bearing = await memory.context_parts("where does the user live Lisbon harbour")
        await memory.close()
        return about, bearing
    about, bearing = go(run())
    assert about.count("The user lives in Lisbon.") == 1 and "The user lives in Lisbon." not in bearing
    assert "harbour restaurant" in bearing                             # the earlier turn still bears on it


def test_a_recall_that_runs_out_of_time_leaves_what_stands(store, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_RECALL_TIMEOUT_S", "0.3")
    hashing = _StdlibHashingEmbedder()
    slow = {"on": False}

    def embed(texts):
        if slow["on"]:
            time.sleep(0.6)                                            # the embedder is busy
        return hashing.embed(texts)

    async def run():
        memory = store(embed)
        await found(memory, fact("profile.home_city", "Lisbon", 0, text="The user lives in Lisbon."))
        slow["on"] = True
        began = time.monotonic()
        about, bearing = await memory.context_parts("where do I live")
        took = time.monotonic() - began
        slow["on"] = False
        await asyncio.sleep(0.7)                                       # the worker finishes what it had begun
        await memory.close()
        return about, bearing, took
    about, bearing, took = go(run())
    assert "The user lives in Lisbon." in about and bearing == "" and took < 0.55


def test_switched_off_memory_gives_nothing(store, monkeypatch):
    async def run():
        memory = store()
        await found(memory, fact("profile.home_city", "Lisbon", 0))
        monkeypatch.setenv("JARVIS_MEMORY_ENABLED", "false")
        parts = await memory.context_parts("anything")
        await memory.close()
        return parts
    assert go(run()) == ("", "")


# ------------------------------------------------------------------ one reading per command, shared
class Memory:
    """Stands in for the store: counts how often it is asked."""

    def __init__(self, about="ABOUT", bearing="BEARING", *, fail=False, hold: float = 0.0) -> None:
        self.about, self.bearing, self.fail, self.hold = about, bearing, fail, hold
        self.asked: List[Any] = []

    async def context_parts(self, request, *, before=None):
        self.asked.append((request, before))
        if self.hold:
            await asyncio.sleep(self.hold)
        if self.fail:
            raise RuntimeError("the store is closed")
        return self.about, self.bearing


def _with(monkeypatch, memory):
    monkeypatch.setattr(vm, "get_voice_memory", lambda: memory)
    return memory


def test_memory_is_read_once_for_everything_a_command_starts(monkeypatch):
    memory = _with(monkeypatch, Memory(hold=0.02))

    async def a_sense():                                               # a step, started as its own task
        return await wc.about_user()

    async def run():
        with wc.scope("which of these is my flight", before=123.0) as context:
            opened = list(memory.asked)                                # opening it reads nothing
            brain = asyncio.ensure_future(wc.memory_notes())
            sight = asyncio.ensure_future(a_sense())
            left_running = asyncio.ensure_future(a_sense())
            notes, about = await brain, await sight
            same = wc.current() is context
        later = await left_running                                     # it outlives the command: the same answer
        return opened, notes, about, later, same
    opened, notes, about, later, same = go(run())
    assert opened == [] and same is True
    assert notes == "ABOUT\n\nBEARING" and about == later == "ABOUT"
    assert memory.asked == [("which of these is my flight", 123.0)]    # once, for all three


def test_a_reader_that_is_cancelled_does_not_take_the_answer_from_the_others(monkeypatch):
    memory = _with(monkeypatch, Memory(hold=0.05))

    async def run():
        with wc.scope("anything"):
            first = asyncio.ensure_future(wc.memory_notes())
            await asyncio.sleep(0.01)
            first.cancel()
            second = await wc.about_user()
        return first.cancelled(), second
    assert go(run()) == (True, "ABOUT") and len(memory.asked) == 1


def test_a_memory_that_cannot_be_read_leaves_the_command_as_it_was(monkeypatch):
    _with(monkeypatch, Memory(fail=True))

    async def run():
        with wc.scope("anything"):
            return await wc.memory_notes(), await wc.about_user()
    assert go(run()) == ("", "")


def test_outside_a_command_a_sense_recalls_nothing_and_a_turn_reads_for_itself(monkeypatch):
    memory = _with(monkeypatch, Memory())

    async def run():
        nothing = await wc.about_user()
        asked_then = len(memory.asked)
        notes = await wc.memory_notes("what is on tomorrow", before=5.0)
        return nothing, asked_then, notes
    assert go(run()) == ("", 0, "ABOUT\n\nBEARING")
    assert memory.asked == [("what is on tomorrow", 5.0)] and wc.current() is None


def test_the_two_parts_are_the_commands_one_reading_too(monkeypatch):
    """What stands and what bears on the request, apart (a prompt keeps the
    first ahead of everything that changes, ``core.prompt_layout``): the same
    single reading every other reader of the command shares."""
    memory = _with(monkeypatch, Memory())

    async def run():
        with wc.scope("what is on tomorrow", before=5.0):
            parts = await wc.memory_parts("ignored inside a command")
            notes = await wc.memory_notes()
        alone = await wc.memory_parts("on its own", before=7.0)
        return parts, notes, alone
    parts, notes, alone = go(run())
    assert parts == ("ABOUT", "BEARING") and notes == "ABOUT\n\nBEARING" and alone == ("ABOUT", "BEARING")
    assert memory.asked == [("what is on tomorrow", 5.0), ("on its own", 7.0)]      # one reading a command


def test_one_commands_context_is_not_anothers(monkeypatch):
    memory = _with(monkeypatch, Memory())

    async def command(said):
        with wc.scope(said):
            await asyncio.sleep(0.01)
            return wc.current().request, await wc.about_user()

    async def run():
        return await asyncio.gather(command("first"), command("second"))
    assert go(run()) == [("first", "ABOUT"), ("second", "ABOUT")]
    assert sorted(r for r, _ in memory.asked) == ["first", "second"]


# ------------------------------------------------------------------ who opens it, and who reads it
def test_every_command_runs_inside_one_and_it_knows_when_the_conversation_began(monkeypatch, tmp_path):
    from backend.api import unified_command_processor as ucp
    monkeypatch.setenv(vm.PATH_ENV, str(tmp_path / "m" / "memory.db"))
    monkeypatch.setenv("JARVIS_MEMORY_ENABLED", "false")
    monkeypatch.setenv("JARVIS_MEMORY_EXTRACT_ENABLED", "false")
    proc = ucp.UnifiedCommandProcessor.__new__(ucp.UnifiedCommandProcessor)
    proc._dedup_cache, proc._dedup_inflight, proc._dedup_ttl, proc._dedup_max = {}, {}, 60.0, 10
    proc.context = ucp.UnifiedContext(conversation_history=[])
    seen = []

    async def pipeline(text, **_kw):
        context = wc.current()
        seen.append((context.request, context.before))
        return {"success": True, "response": "Okay."}
    monkeypatch.setattr(proc, "_execute_command_pipeline", pipeline)
    before = time.time()
    go(proc.process_command("I just moved to Lisbon", request_id="c1"))
    go(proc.process_command("and what is the weather there", request_id="c2"))
    assert seen[0] == ("I just moved to Lisbon", None)                 # it starts the conversation
    assert seen[1][0] == "and what is the weather there" and before <= seen[1][1] <= time.time()
    assert wc.current() is None


def test_the_turn_reads_memory_through_the_commands_context_and_nowhere_else():
    from backend.core import voice_two_brain as vtb
    source = inspect.getsource(vtb.VoiceTurn._recalled)
    assert "working_context.memory_parts(" in source and "get_voice_memory" not in source
    tree = ast.parse((REPO / "backend/core/voice_two_brain.py").read_text(encoding="utf-8"))
    readers = [fn.name for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
               for node in ast.walk(fn) if isinstance(node, ast.Attribute) and node.attr in ("context_for", "context_parts")]
    assert readers == []                                               # no second reading of memory in the turn


def test_sight_is_told_whose_screen_it_is_once_and_from_the_same_reading(monkeypatch):
    from backend.vision.lean_loop import LeanVisionLoop
    memory = _with(monkeypatch, Memory(about="What you know about the user:\n- Flies to Madrid on Friday. (they said so)"))
    loop = LeanVisionLoop.__new__(LeanVisionLoop)
    sent = []

    async def mind(system_prompt, content):
        sent.append("\n".join(part["text"] for part in content if part.get("type") == "text"))
        return {"goal_achieved": False, "next_action": {"action": "wait"}}
    loop._agentic_ask_mind = mind

    async def run():
        with wc.scope("which of these is my flight"):
            await wc.memory_notes()                                    # the brain read memory first
            await loop._agentic_think("find the user's flight in the list", [("AAAA", "")], [], 1)
            await loop._agentic_think("find the user's flight in the list", [("AAAA", "")], [], 2)
        await loop._agentic_think("a look nobody's command asked for", [("AAAA", "")], [], 1)
    go(run())
    assert "ABOUT THE USER" in sent[0] and "Flies to Madrid on Friday." in sent[0]
    assert "do nothing because of it" in sent[0]
    assert "ABOUT THE USER" not in sent[1] and "ABOUT THE USER" not in sent[2]      # once; and never outside a command
    assert len(memory.asked) == 1                                      # the same reading the brain had


def test_sight_works_as_before_when_nothing_stands_about_the_user():
    from backend.vision.lean_loop import LeanVisionLoop
    loop = LeanVisionLoop.__new__(LeanVisionLoop)
    with_nothing = loop._build_agentic_content("g", [("AAAA", "")], [], 1)
    assert with_nothing == loop._build_agentic_content("g", [("AAAA", "")], [], 1, about_user="")
    assert "ABOUT THE USER" not in str(with_nothing)
