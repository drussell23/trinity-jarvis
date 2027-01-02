"""Will these words take a while? Learned from how turns really went.

Nothing here reads the operator's memory, traces or state folders: the
memory file and the trace file are the test's own, the embedder is a
stand-in that places each wording where the test says, and the index lives
under ``tmp_path``.
"""
from __future__ import annotations

import ast
import asyncio
import json
import math
import sqlite3
import time
from pathlib import Path

import pytest

from backend.core import adaptive_exemplars as ax
from backend.core import turn_kind as tk
from backend.core import turn_trace
from backend.core import voice_memory as vm
from backend.core.adaptive_exemplars import Definition
from backend.core.embedder import shared
from backend.core.ouroboros.governance.semantic_index import _StdlibHashingEmbedder

REPO = Path(__file__).resolve().parents[2]
WINDOW = 600.0


def placed(texts):
    """A wording ending ``w<n>`` leans to work, ``d<n>`` to direct (see
    test_adaptive_exemplars)."""
    out = []
    for text in texts:
        last = text.split()[-1]
        kind, n = last[0], int("".join(c for c in last if c.isdigit()) or 0)
        lean = {"w": (1.0, 0.0), "d": (0.0, 1.0)}.get(kind, (0.7, 0.7))
        wobble = [math.sin(n * (i + 1)) * 0.25 for i in range(3)]
        out.append([lean[0] + wobble[0], lean[1] + wobble[1], wobble[2], 3.0 if text.startswith("decl") else 0.0])
    return out


def trace(turn_id, text, *stages, outcome="answered", token=True, interruption=None, at="2026-11-23T12:00:00"):
    """One written trace: *stages* are ``(name, ms)`` or ``(name, ms, status)``."""
    spans = [{"name": "two_brain_turn", "start_ms": 0.0, "ms": 5000.0, "status": "ok"}]
    for stage in stages:
        spans.append({"name": stage[0], "start_ms": 100.0, "ms": float(stage[1]),
                      "status": stage[2] if len(stage) > 2 else "ok"})
    record = {"schema": "turn_trace.1", "turn_id": turn_id, "text": text, "at": at, "outcome": outcome,
              "milestones": {"fast_first_token": 900.0, "done": 5000.0} if token else {"done": 90.0},
              "spans": spans}
    if interruption:
        record["interruption"] = interruption
    return record


WORKED = (("brain.deep", 1400), ("step.operate_app", 9000))


# ------------------------------------------------------------------ what a turn was
def test_a_turn_is_work_when_planning_and_steps_outlast_the_window():
    assert tk.label_of(trace("a", "open it", *WORKED), WINDOW)[0] == tk.WORK
    assert tk.label_of(trace("a", "open it", *WORKED), WINDOW)[2] == ("operate_app",)
    # A question that made JARVIS look at the screen for seven seconds is work too.
    assert tk.label_of(trace("b", "what is on my screen", ("step.look_at_screen", 7000)), WINDOW)[0] == tk.WORK


def test_planning_alone_is_work():
    """The deep brain was asked and one quick step ran: the user waited for
    the plan, whatever the step took."""
    assert tk.label_of(trace("a", "bring it forward", ("brain.deep", 1400), ("step.switch_to_app", 80)),
                       WINDOW)[0] == tk.WORK
    assert tk.label_of(trace("a", "bring it forward", ("step.switch_to_app", 80)), WINDOW)[0] == tk.DIRECT


def test_a_turn_answered_at_once_is_direct():
    assert tk.label_of(trace("a", "what time is it"), WINDOW)[0] == tk.DIRECT
    # A reflex done in a fifth of a second: nobody waited for it.
    assert tk.label_of(trace("b", "remember i like mocha", ("step.remember_fact", 233)), WINDOW)[0] == tk.DIRECT
    # The window is the acknowledgement's own: a longer one makes more turns direct.
    assert tk.label_of(trace("c", "x", ("step.open_for_user", 900)), 600.0)[0] == tk.WORK
    assert tk.label_of(trace("c", "x", ("step.open_for_user", 900)), 1000.0)[0] == tk.DIRECT


@pytest.mark.parametrize("record, why", [
    (trace("a", "x", *WORKED, outcome="cancelled"), "cancelled"),
    (trace("a", "x", *WORKED, interruption={"reason": "barge_in"}), "interrupted"),
    (trace("a", "x", ("brain.deep", 1400), ("step.operate_app", 26, "error")), "step.operate_app failed"),
    (trace("a", "book me a flight", token=False), "no model and no step"),
])
def test_a_turn_that_did_not_end_cleanly_is_not_one_to_learn_from(record, why):
    label, said, ran = tk.label_of(record, WINDOW)
    assert label is None and why in said and ran == ()


def test_todays_broken_turns_would_not_have_been_learned_from():
    """2026-11-23, as their traces were written: the declined name check, the
    re-planned loop that ended in a shell command, the flight request a
    router answered, the approval that was not given."""
    texas = trace("t92", "in the next line in texas edit right i love dogs", ("brain.deep", 1475),
                  ("step.operate_app", 26, "error"), ("brain.deep", 2209), ("step.operate_app", 21, "error"),
                  ("step.interact_with_app", 19, "error"), ("brain.deep", 1589))
    replaced = trace("t95", "you remove live test one and just replace it with i love dogs", ("brain.deep", 1743),
                     ("step.operate_app", 176, "error"), ("step.run_command", 2053), ("brain.deep", 1990))
    flight = trace("t87", "book me a flight to tokyo", token=False)
    declined = trace("t86", "is my test code is [REDACTED] tip", ("step.remember_fact", 26, "error"))
    for record in (texas, replaced, flight, declined):
        assert tk.label_of(record, WINDOW)[0] is None, record["text"]


def test_step_times_are_of_steps_that_ran_to_their_end():
    record = trace("a", "x", ("step.open_for_user", 3198), ("step.operate_app", 919, "error"),
                   ("step.operate_app", 7873), ("brain.deep", 900))
    assert tk.step_times(record) == {"open_for_user": [3198.0], "operate_app": [7873.0]}


def test_the_wake_phrase_is_not_part_of_what_was_asked():
    from backend.voice.wake_evidence import wake_phrases
    phrases = wake_phrases()
    if not phrases:
        pytest.skip("no wake phrases are registered here")
    longest = max(phrases, key=len)
    assert tk.without_address(f"{longest} open the report") == "open the report"
    assert tk.without_address(f"yeah {longest} open the report") == "open the report"
    assert tk.without_address(longest) == longest             # nothing would be left: the words themselves
    assert tk.without_address("open the report") == "open the report"


# ------------------------------------------------------------------ nothing is written by hand
def _sentence_lists(path: Path):
    """Sequences of four or more multi-word string literals in *path*."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
            phrases = [e.value for e in node.elts
                       if isinstance(e, ast.Constant) and isinstance(e.value, str) and len(e.value.split()) >= 2]
            if len(phrases) >= 4:
                found.append((node.lineno, phrases[:3]))
    return found


def test_the_reader_finds_a_list_of_example_sentences(tmp_path):
    """(The spatial router's lists were what it was first shown: gone since PR 4.)"""
    source = tmp_path / "examples.py"
    source.write_text('EXAMPLES = ("open the door", "what time is it", "play some music", "lock my screen")\n')
    assert _sentence_lists(source), "the reader no longer sees a list of example sentences"


@pytest.mark.parametrize("name", ["turn_kind.py", "adaptive_exemplars.py", "micro_ack.py", "brain_hedge.py",
                                  "spatial/router.py", "spatial/adapter.py"])
def test_no_example_sentences_are_written_into_the_code(name):
    assert _sentence_lists(REPO / "backend" / "core" / name) == []


# ------------------------------------------------------------------ what the system declares
def test_every_plannable_action_is_a_definition_from_its_own_contract():
    from backend.core import agent_bindings as bindings

    found = {d.key: d for d in tk.definitions({}, WINDOW)}
    assert found, "no action declares anything here"
    for name, definition in found.items():
        contract = bindings.resolve_action(name).contract
        assert contract.summary.split()[0] in " ".join(definition.texts)            # its own words
        assert definition.texts[-1].startswith(name.replace("_", " "))              # its name and its arguments
        for argument in contract.arguments:
            assert argument.replace("_", " ") in definition.texts[-1]
        # Declared: what the conversational brain may run itself is taken at its word.
        assert definition.label == (tk.DIRECT if contract.reflex else tk.WORK)
        assert ("reflex" if contract.reflex else "planned") in definition.traits and "declared" in definition.traits
    # Nothing that only "takes the request in the user's own words" describes itself.
    assert all(not getattr(bindings.resolve_action(n).contract, "entry", False) for n in found)


def test_a_measured_action_is_what_it_was_measured_to_be():
    declared = {d.key: d for d in tk.definitions({}, WINDOW)}
    reflex = next((k for k, d in declared.items() if "reflex" in d.traits), None)
    planned = next((k for k, d in declared.items() if "planned" in d.traits), None)
    if reflex is None or planned is None:
        pytest.skip("needs one reflex and one planned action")
    measured = {d.key: d for d in tk.definitions({reflex: 7500.0, planned: 150.0}, WINDOW)}
    assert measured[reflex].label == tk.WORK and "measured" in measured[reflex].traits      # "at once" took 7.5 s
    assert measured[planned].label == tk.DIRECT
    assert measured[reflex].texts == declared[reflex].texts                                  # its text did not change


# ------------------------------------------------------------------ learning, end to end
@pytest.fixture(autouse=True)
def _space(monkeypatch):
    monkeypatch.setattr(shared, "space_digest", lambda: "placed")


@pytest.fixture
def world(tmp_path, monkeypatch):
    """A memory file, a trace file and an index of the test's own."""
    monkeypatch.setattr(ax.AdaptiveExemplarIndex, "_embedded", lambda self, texts, lane: (placed(texts), "placed"))
    monkeypatch.setattr(ax.AdaptiveExemplarIndex, "_dir",
                        lambda self, role: (tmp_path / "index" / role).mkdir(parents=True, exist_ok=True)
                        or tmp_path / "index" / role)
    monkeypatch.setattr(tk, "definitions", lambda typical, window: [
        Definition("operate_app", tk.WORK, ("decl works in an app w1",)),
        Definition("tell_time", tk.DIRECT, ("decl says the time d1",))])
    monkeypatch.setattr(turn_trace, "_WRITTEN", [])
    traces = tmp_path / "logs" / "turn-traces.jsonl"
    traces.parent.mkdir(parents=True)
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(traces))
    hashing = _StdlibHashingEmbedder()
    store = vm.VoiceMemory(tmp_path / "mem" / "memory.db", embed=hashing.embed, model="hashing")
    monkeypatch.setattr(vm, "get_voice_memory", lambda: store)
    tk.reset_for_tests()

    class World:
        memory, path, index_dir = store, traces, tmp_path / "index"

        @staticmethod
        def write(*records):
            with open(traces, "a", encoding="utf-8") as fh:
                for record in records:
                    fh.write(json.dumps(record) + "\n")

        @staticmethod
        async def turn(command_id, text, *, open=False, at=None):
            store.record_turn(text, "ok", command_id=command_id, open=open, at=at)
            await store.settle()

        @staticmethod
        def sql(query):
            db = sqlite3.connect(str(tmp_path / "mem" / "memory.db"))
            try:
                return db.execute(query).fetchall()
            finally:
                db.close()

    yield World
    tk.reset_for_tests()
    store.retire()


async def _history(world, n=30):
    """*n* settled work turns and as many direct, alternating, each with its trace."""
    base = time.time() - 3600
    for i in range(n):
        await world.turn(f"cw{i}", f"open the report w{i}", at=base + 2 * i)
        await world.turn(f"cd{i}", f"what was that d{i}", at=base + 2 * i + 1)
        world.write(trace(f"cw{i}", f"open the report w{i}", *WORKED), trace(f"cd{i}", f"what was that d{i}"))


def test_before_it_is_warm_it_says_not_known_and_touches_nothing(world):
    async def go():
        return await tk.takes_a_while("open the report w1")
    found = asyncio.run(go())
    assert (found.yes, found.why) == (False, "not ready yet")
    assert not world.index_dir.exists()                       # asking read and wrote nothing


def test_warm_learns_the_kept_turns_and_then_tells_new_words_apart(world):
    async def go():
        await _history(world)
        assert await tk.warm() is True
        return (await tk.takes_a_while("print the invoice w500"), await tk.takes_a_while("who said so d500"),
                tk.standing())
    work, direct, standing = asyncio.run(go())
    assert standing["said"] == {tk.WORK: 30, tk.DIRECT: 30}
    assert work.yes and not direct.yes
    kept = b"".join(p.read_bytes() for p in world.index_dir.rglob("*") if p.is_file())
    assert b"report" not in kept and b"cw3" in kept           # vectors and sources, never the words


def test_with_nothing_learned_it_abstains(world):
    async def go():
        assert await tk.warm() is True
        return await tk.takes_a_while("open the report w1")
    found = asyncio.run(go())
    assert not found.yes and "no margin earned yet" in found.why


@pytest.fixture
def embedded(monkeypatch):
    """What was asked of the embedder, which is the shared one; its space is known without it."""
    asked = []
    monkeypatch.setattr(ax.AdaptiveExemplarIndex, "_embedded",
                        lambda self, texts, lane: (asked.append(list(texts)) or placed(texts), "placed"))
    return asked


def test_a_boot_asks_nothing_of_the_embedder_when_nothing_is_new(world, embedded):
    """It is started as the user begins to speak (mac_voice_loop._ready_vectors), not by a boot."""
    async def go():
        await _history(world, n=3)
        await tk.warm()
        tk.reset_for_tests()
        embedded.clear()
        assert await tk.warm() is True
        return tk.standing()["said"]
    assert asyncio.run(go()) == {tk.WORK: 3, tk.DIRECT: 3} and embedded == []


def test_the_last_sessions_last_turns_are_learned_after_the_next_one_and_not_by_the_boot(world, embedded):
    async def go():
        await _history(world, n=3)
        await tk.warm()
        await world.turn("last", "open the report w77")
        world.write(trace("last", "open the report w77", *WORKED))
        tk.reset_for_tests()
        embedded.clear()
        await tk.warm()
        at_boot, known = list(embedded), tk._learner.index.refs()
        assert set(tk._learner.pending) == {"last"}           # what is known is not learned again
        await world.turn("next", "what was that d88")
        await tk.learn(trace("next", "what was that d88"))
        return at_boot, known, tk._learner.index.refs()
    at_boot, known, after = asyncio.run(go())
    assert at_boot == [] and "last" not in known and after == known | {"last", "next"}


def test_no_more_wait_from_the_last_session_than_may_wait_at_all_and_the_newest_do(world, embedded, monkeypatch):
    monkeypatch.setattr(tk, "_PENDING_MOST", 2)

    async def go():
        await _history(world, n=1)
        await tk.warm()
        for n in range(4):
            await world.turn(f"late{n}", f"open the report w{70 + n}")
            world.write(trace(f"late{n}", f"open the report w{70 + n}", *WORKED))
        tk.reset_for_tests()
        await tk.warm()
        return list(tk._learner.pending)
    assert asyncio.run(go()) == ["late2", "late3"]


def test_only_a_turn_memory_vouches_for_is_learned(world):
    async def go():
        now = time.time()
        await world.turn("legacy", "open the old report w1", at=now - 500)
        await world.memory._run(world.memory._set_meta, vm.HONEST_AFTER, "1")       # turn 1 predates honest turns
        await world.turn("clean", "open the report w2", at=now - 400)
        await world.turn("secret", "my door code is 4815 w3", at=now - 300)
        await world.turn("cut", "open the other report w4", at=now - 200)
        world.memory.amend_turn("cut", "open", interrupted="barge_in")
        await world.memory.settle()
        await world.turn("open", "open the last report w5", open=True, at=now - 100)
        world.write(*(trace(c, "whatever the trace says w9", *WORKED)
                      for c in ("legacy", "clean", "secret", "cut", "open", "never-kept")))
        hygiene = await world.memory.turn_hygiene(["legacy", "clean", "secret", "cut", "open", "never-kept"])
        await tk.warm()
        return hygiene, tk._learner.index.refs(), dict(tk._learner.pending)
    hygiene, learned, pending = asyncio.run(go())
    assert {c: (h["clean"], h["why"]) for c, h in hygiene.items()} == {
        "legacy": (False, "kept before turns were kept as heard"),
        "clean": (True, ""),
        "secret": (False, "a secret was taken out of it"),
        "cut": (False, "cut short (barge_in)"),
        "open": (False, "not settled yet")}
    assert all(not h["request"] for c, h in hygiene.items() if c != "clean")         # no words of a turn ruled out
    assert hygiene["clean"]["request"] == "open the report w2"
    assert learned == {"clean"}


def test_why_a_turn_was_not_learned_is_said(world):
    """Not "no words": the reason memory gave."""
    async def go():
        await tk.warm()
        await world.turn("secret", "my door code is 4815 w3")
        await world.turn("cut", "open the other report w4")
        world.memory.amend_turn("cut", "open", interrupted="barge_in")
        await world.memory.settle()
        return (await tk.learn(trace("secret", "x w1", *WORKED)), await tk.learn(trace("cut", "x w2", *WORKED)),
                tk._learner.index.refs(), dict(tk._learner.pending))
    secret, cut, learned, pending = asyncio.run(go())
    assert secret == "a secret was taken out of it" and cut == "cut short (barge_in)"
    assert learned == frozenset() and pending == {}           # ruled out for good: not asked about again


def test_a_turn_is_learned_from_memorys_words_not_the_traces(world):
    async def go():
        await world.turn("c1", "open the report w7")
        world.write(trace("c1", "something else entirely d7", *WORKED))
        await tk.warm()
        index = tk._learner.index
        return index._pool.keys(), ax.wording("open the report w7")
    keys, expected = asyncio.run(go())
    assert list(keys) == [expected]


def test_a_trace_written_later_is_learned_once_its_turn_is_settled(world):
    async def go():
        await tk.warm()
        assert turn_trace._WRITTEN == [tk._on_trace]          # it listens for traces as they are written
        await world.turn("c1", "open the report w1", open=True)
        first = await tk.learn(trace("c1", "open the report w1", *WORKED))
        waiting = set(tk._learner.pending)
        world.memory.settle_turn("c1")
        await world.memory.settle()
        await world.turn("c2", "what was that d1")
        second = await tk.learn(trace("c2", "what was that d1"))
        return first, waiting, second, tk._learner.index.refs(), set(tk._learner.pending)
    first, waiting, second, learned, pending = asyncio.run(go())
    assert (first, waiting) == ("wait", {"c1"})               # its voice had not said how it ended
    assert second == "learned" and learned == {"c1", "c2"} and pending == set()


def test_a_trace_of_a_broken_turn_teaches_nothing_but_its_steps_times(world):
    async def go():
        await tk.warm()
        await world.turn("c1", "open the report w1")
        said = await tk.learn(trace("c1", "open the report w1", ("step.open_for_user", 3000),
                                    ("step.operate_app", 26, "error")))
        return said, tk._learner.index.refs(), tk._learner.typical()
    said, learned, typical = asyncio.run(go())
    assert "step.operate_app failed" in said and learned == frozenset()
    assert typical == {"open_for_user": 3000.0}


def test_an_exemplar_goes_when_its_turn_is_later_found_to_hold_a_secret(world):
    async def go():
        await _history(world, n=3)
        await tk.warm()
        before = tk._learner.index.refs()
        # A later scrub (a new rule) takes a secret out of turn cw1.
        await world.memory._run(lambda: (world.memory._conn().execute(
            "UPDATE turns SET secrets_redacted = 1 WHERE command_id = 'cw1'"), world.memory._conn().commit()))
        tk.reset_for_tests()                                  # the next boot
        await tk.warm()
        return before, tk._learner.index.refs()
    before, after = asyncio.run(go())
    assert "cw1" in before and "cw1" not in after and len(after) == len(before) - 1


def test_warm_never_raises_and_then_nothing_is_acknowledged(world, monkeypatch):
    monkeypatch.setattr(tk, "_read_traces", lambda: (_ for _ in ()).throw(OSError("disk")))

    async def go():
        return await tk.warm(), await tk.takes_a_while("open the report w1")
    warmed, found = asyncio.run(go())
    assert warmed is False and not found.yes


def test_a_written_trace_is_handed_on_as_it_was_written(tmp_path, monkeypatch):
    """What learns from turns is told of each one after its trace is in the
    file: the scrubbed record, on the event loop."""
    written = tmp_path / "turn-traces.jsonl"
    monkeypatch.setenv("JARVIS_TURN_TRACE_PATH", str(written))
    monkeypatch.setenv("JARVIS_TURN_TRACE_LINGER_S", "0")
    monkeypatch.setattr(turn_trace, "_WRITTEN", [])
    turn_trace.reset_for_tests()
    got = []

    def reader(record):
        got.append((record, written.exists() and bool(written.read_text().strip())))

    def broken(record):
        raise RuntimeError("a reader of its own")
    turn_trace.on_written(broken)
    turn_trace.on_written(reader)
    turn_trace.on_written(reader)                             # once, however often it asks

    async def go():
        async with turn_trace.turn("c1", text="my door code is 4815"):
            async with turn_trace.span("step.remember_fact"):
                assert turn_trace.lines_sent() == 0
        for _ in range(100):
            if got:
                return
            await asyncio.sleep(0.02)
    asyncio.run(go())
    turn_trace.reset_for_tests()
    assert len(got) == 1 and got[0][1] is True                # after it was written; a broken reader stops nothing
    record = got[0][0]
    assert record["turn_id"] == "c1" and "4815" not in json.dumps(record)
    assert list(tk.step_times(record)) == ["remember_fact"]


@pytest.mark.parametrize("two_brains, ack_on, warmed", [(True, True, True), (True, False, False),
                                                        (False, True, False)])
def test_it_is_warmed_at_boot_only_where_something_will_ask_it(monkeypatch, two_brains, ack_on, warmed):
    """With the two brains off, or the acknowledgement switched off, nothing
    asks: no agent is imported and no file is read for it."""
    from backend.core import micro_ack, voice_brain_lane as lane, voice_two_brain as vtb

    calls = []

    async def nothing():
        return None

    async def warm():
        calls.append("turn_kind")
        return True
    monkeypatch.setattr(lane, "two_brain_enabled", lambda: two_brains)
    monkeypatch.setattr(lane, "lane_decision", lambda: lane.LaneDecision(False, "test"))
    monkeypatch.setattr(vtb, "abilities", nothing)
    monkeypatch.setattr(vtb, "reflexes", nothing)
    monkeypatch.setattr(vtb, "_ambient_notes", lambda: "")
    monkeypatch.setattr(micro_ack, "policy", lambda: micro_ack.Policy(enabled=ack_on))
    monkeypatch.setattr(tk, "warm", warm)
    asyncio.run(vtb.warm())
    assert calls == (["turn_kind"] if warmed else [])


# ------------------------------------------------------------------ one admission, for every index
def test_a_settled_turn_is_admitted_into_the_index_it_was_given_and_only_one_memory_vouches_for(monkeypatch):
    """The one admission (``admit_into``): another index built on the engine
    (the spatial router's) learns through it -- into ITS index, never this
    module's -- and by the same rule: kept as heard, settled, clean, in
    memory's scrubbed wording, without the words that address JARVIS."""
    import asyncio

    from backend.core import voice_memory

    rows = {"t1": {"settled": True, "clean": True, "request": "Jarvis, any storms around here", "at": 10.0},
            "t2": {"settled": False, "clean": False, "request": "", "at": 11.0},
            "t3": {"settled": True, "clean": False, "why": "a secret was taken out", "request": "", "at": 12.0},
            "t5": {"settled": True, "clean": True, "request": "   ", "at": 13.0}}

    class Memory:
        async def turn_hygiene(self, ids):
            return {i: rows[i] for i in ids if i in rows}
    monkeypatch.setattr(voice_memory, "get_voice_memory", lambda: Memory())

    class Index:
        def __init__(self):
            self.admitted, self.saved = [], 0

        def admit_many(self, exemplars):
            self.admitted.extend(exemplars)

        def save(self):
            self.saved += 1
    theirs, mine = Index(), Index()
    monkeypatch.setattr(tk._learner, "index", mine)
    candidates = {"t1": ("spatial", ("hazards",)), "t2": ("other", ()), "t3": ("other", ()), "t4": ("other", ()),
                  "t5": ("other", ())}
    fate = asyncio.run(tk.admit_into(theirs, candidates))
    assert fate == {"t1": "learned", "t2": "wait", "t3": "a secret was taken out", "t4": "wait", "t5": "no words"}
    [kept] = theirs.admitted
    assert (kept.text, kept.label, kept.ref, kept.traits, kept.at) == ("any storms around here", "spatial", "t1", ("hazards",), 10.0)
    assert theirs.saved == 1 and mine.admitted == [] and mine.saved == 0
    assert asyncio.run(tk.admit_into(None, candidates)) == {} and asyncio.run(tk.admit_into(theirs, {})) == {}
