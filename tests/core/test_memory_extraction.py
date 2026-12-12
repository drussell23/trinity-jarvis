"""Facts found in what was said, when nobody is talking.

JARVIS kept every turn and knew almost nothing: one fact in 81 turns, the one
time the user said "remember that". These tests hold the machine that reads
settled conversations for facts -- and above all what it may NOT do: read a
turn that is not settled, quiet, honest and free of secrets; talk over a
voice session; keep what a model wrote without checking it; let a guess
overrule what the user said; or write the result of reading a turn that
changed while it was being read.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from typing import Any, Dict, List, Optional, Tuple

import pytest

from backend.core import memory_extraction as mx
from backend.core import voice_activity
from backend.core import voice_brain_lane as lane
from backend.core import voice_memory as vm
from backend.core.ouroboros.governance.semantic_index import _StdlibHashingEmbedder

T0 = 1_700_000_000.0          # when the turns of these tests were said (the past: retention is switched off)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "mem" / "memory.db"


@pytest.fixture
def store(path, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_RECALL_MIN_SIMILARITY", "0.2")
    monkeypatch.setenv("JARVIS_MEMORY_TURN_RETENTION_DAYS", "0")
    hashing = _StdlibHashingEmbedder()
    return lambda: vm.VoiceMemory(path, embed=hashing.embed, model="hashing")


def go(coro):
    return asyncio.run(coro)


def sql(path, statement, *args):
    db = sqlite3.connect(str(path))
    try:
        return db.execute(statement, args).fetchall()
    finally:
        db.close()


CAPS = dict(quiet_s=60.0, idle_s=600.0, max_turns=12, max_chars=6000, turn_chars=600, context_turns=2)


async def keep(memory, request, reply="Okay.", *, command_id, at, actions=None, open=False):
    memory.record_turn(request, reply, actions, command_id=command_id, at=at, open=open)
    await memory.settle()


def fact(key, value, turn, *, source=vm.EXPLICIT, confidence=0.9, op="set", expires_at=None, replaces=None, text=None):
    return {"op": op, "key": key, "value": value, "text": text or f"{key}: {value}", "source": source,
            "confidence": confidence, "source_turn_id": turn, "expires_at": expires_at, "replaces": replaces}


def snap(batch):
    return {t["id"]: t["revision"] for t in batch["turns"]}


# ------------------------------------------------------------------ which turns are read
def test_only_settled_quiet_turns_kept_as_heard_are_offered(store, path):
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(str(path))                                    # a file from before: its turns are not read
    db.executescript("""CREATE TABLE turns (id INTEGER PRIMARY KEY, at REAL NOT NULL, request TEXT NOT NULL,
                        reply TEXT NOT NULL, actions TEXT NOT NULL, text TEXT NOT NULL);""")
    db.execute("INSERT INTO turns(at, request, reply, actions, text) VALUES (?, 'I live in Porto', 'ok', '[]', 'x')",
               (T0 - 50,))                                             # moments before: the same conversation
    db.commit()
    db.close()

    async def run():
        memory = store()
        nothing = await memory.extraction_batch(now=T0, **CAPS)
        await keep(memory, "I just moved to Lisbon", command_id="c1", at=T0)
        too_soon = await memory.extraction_batch(now=T0 + 30, **CAPS)
        due = await memory.extraction_batch(now=T0 + 61, **CAPS)
        mark = await memory.meta(vm.HONEST_AFTER)
        await memory.close()
        return nothing, too_soon, due, mark
    nothing, too_soon, due, mark = go(run())
    assert mark == "1" and nothing["turns"] == [] and nothing["due_at"] is None
    assert too_soon["turns"] == [] and too_soon["due_at"] == pytest.approx(T0 + 60, abs=1.0)
    # ...and the turn from before is not even sent as context: its reply may never have been heard.
    assert [(t["request"], t["part"], t["ledger"]) for t in due["turns"]] == [
        ("I just moved to Lisbon", vm.MINABLE, vm.PENDING)]


def test_a_conversation_with_a_reply_still_open_waits_for_its_voice(store):
    async def run():
        memory = store()
        await keep(memory, "I prefer metric units", command_id="c1", at=T0)
        await keep(memory, "and my sister is called Ana", "Noted, Ana.", command_id="c2", at=T0 + 20, open=True)
        waiting = await memory.extraction_batch(now=T0 + 500, **CAPS)
        memory.settle_turn("c2", at=T0 + 25)
        await memory.settle()
        quiet_from_the_last = await memory.extraction_batch(now=T0 + 80, **CAPS)
        due = await memory.extraction_batch(now=T0 + 86, **CAPS)
        await memory.close()
        return waiting, quiet_from_the_last, due
    waiting, soon, due = go(run())
    assert waiting["turns"] == [] and waiting["due_at"] is None and waiting["unsettled"] == 1
    assert soon["turns"] == [] and soon["due_at"] == pytest.approx(T0 + 85, abs=1.0)
    assert [t["request"] for t in due["turns"]] == ["I prefer metric units", "and my sister is called Ana"]


def test_a_batch_is_one_conversation_with_what_gives_it_meaning_and_no_words_of_a_secret_turn(store):
    async def run():
        memory = store()
        await keep(memory, "I work at the harbour office", command_id="a1", at=T0)
        await keep(memory, "my manager is Tomas", command_id="a2", at=T0 + 30)
        batch = await memory.extraction_batch(now=T0 + 200, **CAPS)
        await memory.commit_extraction(snap(batch), [t["id"] for t in batch["turns"]], [], served_by="test")
        # the same conversation goes on
        await keep(memory, "my door code is 2 4 6 8", command_id="a3", at=T0 + 300)
        await keep(memory, "he moved me to the night shift", command_id="a4", at=T0 + 330)
        memory.record_turn("watch Mail for a reply", "Watching.", at=T0 + 340)       # not a user's command
        await memory.settle()
        # another conversation, an hour later
        await keep(memory, "I am learning Portuguese", command_id="b1", at=T0 + 4000)
        first = await memory.extraction_batch(now=T0 + 4100, **CAPS)
        await memory.close()
        return first
    batch = go(run())
    assert [(t["request"], t["part"]) for t in batch["turns"]] == [
        ("I work at the harbour office", vm.CONTEXT), ("my manager is Tomas", vm.CONTEXT),
        ("", vm.OMITTED), ("he moved me to the night shift", vm.MINABLE), ("watch Mail for a reply", vm.CONTEXT)]
    assert batch["turns"][2]["reply"] == "" and batch["turns"][2]["did"] == []


def test_a_long_session_is_read_in_pieces(store):
    async def run():
        memory = store()
        for n in range(9):
            await keep(memory, f"I visited city number {n} " + "and it was lovely " * 6, command_id=f"c{n}", at=T0 + n * 10)
        await keep(memory, "I wrote a very long note " + "word " * 400, "A long reply. " * 100, command_id="long", at=T0 + 95)
        caps = dict(CAPS, max_turns=4)
        one = await memory.extraction_batch(now=T0 + 500, **caps)
        await memory.commit_extraction(snap(one), [t["id"] for t in one["turns"]], [], served_by="test")
        two = await memory.extraction_batch(now=T0 + 500, **caps)
        small = await memory.extraction_batch(now=T0 + 500, **dict(CAPS, max_chars=400))
        await memory.close()
        return one, two, small
    one, two, small = go(run())
    assert [t["id"] for t in one["turns"]] == [1, 2, 3, 4] and one["more"] is True
    assert [(t["id"], t["part"]) for t in two["turns"]] == [(3, vm.CONTEXT), (4, vm.CONTEXT), (5, vm.MINABLE),
                                                           (6, vm.MINABLE), (7, vm.MINABLE), (8, vm.MINABLE)]
    assert len([t for t in small["turns"] if t["part"] == vm.MINABLE]) < 4 and small["more"] is True
    return_all = go(_whole_session(store))
    long = return_all[-1]
    assert long["request"].startswith("I wrote a very long note") and len(long["request"]) == CAPS["turn_chars"]
    assert len(long["reply"]) == CAPS["turn_chars"]


async def _whole_session(store):
    memory = store()
    batch = await memory.extraction_batch(now=T0 + 500, **dict(CAPS, max_turns=50, max_chars=10 ** 6))
    await memory.close()
    return batch["turns"]


def test_a_secret_marked_in_flight_is_refused_even_where_the_revision_did_not_move(store, path):
    """The revision is raised by a trigger, and the commit also looks at the
    mark itself: a file whose trigger is gone still does not have a secret
    turn's reading written."""
    async def run():
        memory = store()
        await keep(memory, "I just moved to Lisbon", command_id="c1", at=T0)
        batch = await memory.extraction_batch(now=T0 + 100, **CAPS)
        other = sqlite3.connect(str(path))
        other.execute("DROP TRIGGER turns_revised")
        other.execute("UPDATE turns SET secrets_redacted = 1")
        other.commit()
        moved = other.execute("SELECT revision FROM turns").fetchone()[0] != batch["turns"][0]["revision"]
        other.close()
        out = await memory.commit_extraction(snap(batch), [1], [fact("profile.home_city", "Lisbon", 1)], served_by="x")
        await memory.close()
        return moved, out
    moved, out = go(run())
    assert moved is False and out["stale"] == [1] and sql(path, "SELECT count(*) FROM facts") == [(0,)]


# ------------------------------------------------------------------ what is kept, and what a change in flight does
def test_a_found_fact_is_kept_with_where_it_came_from(store, path):
    async def run():
        memory = store()
        await keep(memory, "I just moved to Lisbon", command_id="c1", at=T0)
        batch = await memory.extraction_batch(now=T0 + 100, **CAPS)
        out = await memory.commit_extraction(snap(batch), [1], [fact("profile.home_city", "Lisbon", 1,
                                             text="The user lives in Lisbon.")], served_by="local")
        recalled = [m.text for m in await memory.recall("where does the user live Lisbon", kinds=(vm.FACT,))]
        counts = await memory.extraction_counts()
        again = await memory.extraction_batch(now=T0 + 100, **CAPS)
        await memory.close()
        return out, recalled, counts, again
    out, recalled, counts, again = go(run())
    assert (out["stale"], out["added"]) == ([], 1) and recalled == ["The user lives in Lisbon."]
    assert sql(path, "SELECT key, value, source, confidence, source_turn_id, expires_at, ended FROM facts") == [
        ("profile.home_city", "Lisbon", "explicit", 0.9, 1, None, "")]
    assert sql(path, "SELECT turn_id, state, served_by FROM extractions") == [(1, vm.EXTRACTED, "local")]
    assert counts == {vm.EXTRACTED: 1, vm.PENDING: 0} and again["turns"] == []


@pytest.mark.parametrize("change", ["cut", "secret"])
def test_a_turn_changed_while_it_was_being_read_leaves_nothing_written_and_is_read_again(store, path, change):
    async def run():
        memory = store()
        await keep(memory, "I just moved to Lisbon", "Lovely. Lisbon has great weather and I have set it as home.",
                   command_id="c1", at=T0)
        await keep(memory, "and my office is in Belem", command_id="c2", at=T0 + 10)
        batch = await memory.extraction_batch(now=T0 + 100, **CAPS)
        snapshot = snap(batch)
        # ...the brain is answering; meanwhile the page reports a barge-in on the first reply.
        heard = "Lovely." if change == "cut" else "my pin is 4 3 9 1"
        memory.amend_turn("c1", heard, interrupted="barge_in", at=T0 + 101)
        await memory.settle()
        out = await memory.commit_extraction(snapshot, [1, 2], [fact("profile.home_city", "Lisbon", 1),
                                                                 fact("profile.office", "Belem", 2)], served_by="x")
        after = await memory.extraction_batch(now=T0 + 400, **CAPS)
        await memory.close()
        return out, after
    out, after = go(run())
    assert out["stale"] == [1] and out["added"] == 0
    assert sql(path, "SELECT count(*) FROM facts") == [(0,)] and sql(path, "SELECT count(*) FROM extractions") == [(0,)]
    parts = [(t["id"], t["part"]) for t in after["turns"]]
    assert parts == ([(1, vm.MINABLE), (2, vm.MINABLE)] if change == "cut" else [(1, vm.OMITTED), (2, vm.MINABLE)])


def test_a_turn_changed_after_it_was_read_loses_what_was_found_in_it(store, path):
    async def run():
        memory = store()
        await keep(memory, "I just moved to Lisbon", "Lovely, noted. Anything else about the move?", command_id="c1", at=T0)
        await keep(memory, "my office is in Belem", command_id="c2", at=T0 + 10)
        batch = await memory.extraction_batch(now=T0 + 100, **CAPS)
        await memory.commit_extraction(snap(batch), [1, 2], [fact("profile.home_city", "Lisbon", 1),
                                                              fact("profile.office", "Belem", 2)], served_by="x")
        memory.amend_turn("c1", "Lovely,", interrupted="barge_in", at=T0 + 150)     # a late barge-in report
        memory.amend_turn("c2", "my password is hunter2", interrupted="barge_in", at=T0 + 150)
        await memory.settle()
        again = await memory.extraction_batch(now=T0 + 400, **CAPS)
        active = await memory.active_facts()
        await memory.close()
        return again, active
    again, active = go(run())
    assert active == []                                               # read from words that are no longer the turns'
    assert sql(path, "SELECT key, ended FROM facts ORDER BY id") == [("profile.home_city", "turn_changed"),
                                                                      ("profile.office", "turn_changed")]
    assert [(t["id"], t["part"]) for t in again["turns"]] == [(1, vm.MINABLE), (2, vm.OMITTED)]
    assert sql(path, "SELECT turn_id, state FROM extractions") == [(2, vm.BLOCKED_SECRET)]


def test_every_change_to_a_turn_raises_its_revision_whoever_makes_it(store, path):
    async def run():
        memory = store()
        await keep(memory, "I like tea", "Noted. Green or black?", command_id="c1", at=T0, open=True)
        r0 = sql(path, "SELECT revision FROM turns")[0][0]
        memory.settle_turn("c1", at=T0 + 5)
        await memory.settle()
        r1 = sql(path, "SELECT revision FROM turns")[0][0]
        memory.amend_turn("c1", "Noted.", interrupted="barge_in", at=T0 + 6)
        await memory.settle()
        r2 = sql(path, "SELECT revision FROM turns")[0][0]
        await memory.close()
        return r0, r1, r2
    r0, r1, r2 = go(run())
    assert r0 < r1 < r2
    db = sqlite3.connect(str(path))                                    # ...and by a hand that is not this module's
    db.execute("UPDATE turns SET reply = 'something else'")
    db.commit()
    assert db.execute("SELECT revision FROM turns").fetchone()[0] > r2
    db.close()


# ------------------------------------------------------------------ supersede, retract, expire; explicit stands
def test_a_new_value_supersedes_the_old_and_the_same_value_changes_nothing(store, path):
    async def run():
        memory = store()
        for n, city in enumerate(("Porto", "Lisbon", "Lisbon")):
            await keep(memory, f"I live in {city} now", command_id=f"c{n}", at=T0 + n * 2000)
            batch = await memory.extraction_batch(now=T0 + n * 2000 + 100, **CAPS)
            turn = batch["turns"][-1]["id"]
            out = await memory.commit_extraction(snap(batch), [turn], [fact(
                "profile.home_city", city, turn, source=vm.INFERRED if n < 2 else vm.EXPLICIT,
                confidence=0.8 if n < 2 else 0.95)], served_by="x")
        active = await memory.active_facts()
        recalled = [m.text for m in await memory.recall("home city", kinds=(vm.FACT,))]
        await memory.close()
        return out, active, recalled
    out, active, recalled = go(run())
    assert out["unchanged"] == 1 and len(active) == 1 and recalled == ["profile.home_city: Lisbon"]
    assert sql(path, "SELECT value, source, confidence, forgotten_at IS NULL, replaced_by, ended FROM facts ORDER BY id") == [
        ("Porto", "inferred", 0.8, 0, 2, "superseded"),
        ("Lisbon", "explicit", 0.95, 1, None, "")]                     # said again, in the user's words: now explicit


def test_a_guess_never_overrules_what_the_user_said(store, path):
    async def run():
        memory = store()
        await keep(memory, "I live in Lisbon", command_id="c1", at=T0)
        batch = await memory.extraction_batch(now=T0 + 100, **CAPS)
        await memory.commit_extraction(snap(batch), [1], [fact("profile.home_city", "Lisbon", 1)], served_by="x")
        await keep(memory, "I was in Madrid all week for the conference", command_id="c2", at=T0 + 5000)
        batch = await memory.extraction_batch(now=T0 + 5100, **CAPS)
        guess = await memory.commit_extraction(snap(batch), [2], [
            fact("profile.home_city", "Madrid", 2, source=vm.INFERRED),
            fact("profile.home_city", "", 2, source=vm.INFERRED, op="retract")], served_by="x")
        await keep(memory, "I don't live in Lisbon any more, I moved to Madrid", command_id="c3", at=T0 + 9000)
        batch = await memory.extraction_batch(now=T0 + 9100, **CAPS)
        said = await memory.commit_extraction(snap(batch), [3], [fact("profile.home_city", "Madrid", 3)], served_by="x")
        active = await memory.active_facts()
        await memory.close()
        return guess, said, active
    guess, said, active = go(run())
    assert guess["explicit_stands"] == 2 and guess["added"] == guess["superseded"] == guess["retracted"] == 0
    assert said["superseded"] == 1 and [(f["value"], f["source"]) for f in active] == [("Madrid", "explicit")]
    # ...and the table refuses it whoever asks: not this module's code, the file's own rule.
    db = sqlite3.connect(str(path))
    with pytest.raises(sqlite3.DatabaseError, match="explicit fact stands"):
        db.execute("INSERT INTO facts(at, text, key, value, source) VALUES (?, 'x', 'profile.home_city', 'Rome', 'inferred')",
                   (time.time(),))
    with pytest.raises(sqlite3.DatabaseError, match="explicit or inferred"):
        db.execute("INSERT INTO facts(at, text, key, value, source) VALUES (?, 'x', 'profile.pet', 'cat', 'certain')",
                   (time.time(),))
    db.close()


def test_a_retraction_ends_a_fact_and_a_fact_past_its_end_is_not_brought_back(store, path):
    async def run():
        memory = store()
        await keep(memory, "I have a dentist appointment on Friday and I own a boat", command_id="c1", at=T0)
        batch = await memory.extraction_batch(now=T0 + 100, **CAPS)
        soon = time.time() + 3600
        await memory.commit_extraction(snap(batch), [1], [
            fact("schedule.dentist", "Friday", 1, expires_at=soon, text="Dentist appointment on Friday."),
            fact("schedule.old_trip", "last week", 1, expires_at=time.time() - 60, text="A trip that is over."),
            fact("profile.owns_boat", "yes", 1, text="The user owns a boat.")], served_by="x")
        standing = sorted(f["key"] for f in await memory.active_facts())
        recalled = sorted(m.text for m in await memory.recall("dentist trip boat", kinds=(vm.FACT,), k=10))
        await keep(memory, "I sold the boat", command_id="c2", at=T0 + 5000)
        batch = await memory.extraction_batch(now=T0 + 5100, **CAPS)
        out = await memory.commit_extraction(snap(batch), [2], [
            fact("profile.owns_boat", "", 2, op="retract"), fact("profile.owns_plane", "", 2, op="retract")], served_by="x")
        after = sorted(f["key"] for f in await memory.active_facts())
        await memory.close()
        return standing, recalled, out, after
    standing, recalled, out, after = go(run())
    assert standing == ["profile.owns_boat", "schedule.dentist"]       # the trip that is over does not stand
    assert recalled == ["Dentist appointment on Friday.", "The user owns a boat."]
    assert (out["retracted"], out["nothing_to_retract"]) == (1, 1) and after == ["schedule.dentist"]
    assert sql(path, "SELECT ended FROM facts WHERE key = 'profile.owns_boat'") == [("retracted",)]


def test_a_fact_told_in_free_words_is_replaced_only_by_what_the_user_said(store, path):
    async def run():
        memory = store()
        told = await memory.remember("my test project is called Ghost Five")
        await keep(memory, "we renamed the test project to Ghost Six", command_id="c1", at=T0)
        batch = await memory.extraction_batch(now=T0 + 100, **CAPS)
        guess = await memory.commit_extraction(snap(batch), [1], [fact(
            "project.test_name", "Ghost Six", 1, source=vm.INFERRED, replaces=1)], served_by="x")
        kept_after_guess = len(await memory.active_facts())
        said = await memory.commit_extraction(snap(batch), [1], [fact(
            "project.test_name", "Ghost Six", 1, source=vm.EXPLICIT, replaces=1)], served_by="x")
        active = await memory.active_facts()
        await memory.close()
        return told, guess, kept_after_guess, said, active
    told, guess, kept_after_guess, said, active = go(run())
    assert told["remembered"] and guess["added"] == 1 and kept_after_guess == 2      # the told fact stood beside the guess
    assert said["unchanged"] == 1                                      # the same value: now explicit, nothing replaced twice
    assert sql(path, "SELECT key, source, forgotten_at IS NULL FROM facts ORDER BY id") == [
        (None, "explicit", 1), ("project.test_name", "explicit", 1)]


def test_what_the_scrubber_would_take_out_is_not_kept_as_a_fact(store, path):
    async def run():
        memory = store()
        await keep(memory, "I bank with the harbour credit union", command_id="c1", at=T0)
        batch = await memory.extraction_batch(now=T0 + 100, **CAPS)
        out = await memory.commit_extraction(snap(batch), [1], [
            fact("profile.bank_pin", "4391", 1, text="The user's PIN is 4391."),
            fact("profile.bank", "harbour credit union", 1)], served_by="x")
        await memory.close()
        return out
    out = go(run())
    assert (out["refused_secret"], out["added"]) == (1, 1)
    assert sql(path, "SELECT key FROM facts") == [("profile.bank",)]


def test_a_fact_from_a_turn_that_was_not_sent_to_be_read_is_not_written(store, path):
    async def run():
        memory = store()
        await keep(memory, "I live in Lisbon", command_id="c1", at=T0)
        await keep(memory, "what time is it", command_id="c2", at=T0 + 5)
        batch = await memory.extraction_batch(now=T0 + 100, **CAPS)
        out = await memory.commit_extraction(snap(batch), [1], [fact("profile.x", "y", 2), fact("profile.z", "w", 99)],
                                             served_by="x")
        await memory.close()
        return out
    assert go(run())["added"] == 0 and sql(path, "SELECT count(*) FROM facts") == [(0,)]


# ------------------------------------------------------------------ the ledger
def test_a_failed_reading_is_tried_again_later_each_time_and_no_sooner(store, path):
    async def run():
        memory = store()
        await keep(memory, "I live in Lisbon", command_id="c1", at=T0)
        batch = await memory.extraction_batch(now=T0 + 100, **CAPS)
        waits = []
        for _ in range(5):
            before = time.time()
            again = await memory.fail_extraction(snap(batch), [1], "server: 503", first_s=30, most_s=200)
            waits.append(round(again - before))
        held_back = await memory.extraction_batch(now=time.time() + 5, **CAPS)
        due = await memory.extraction_batch(now=time.time() + 500, **CAPS)
        marked = await memory.mark_extractions([(1, due["turns"][0]["revision"] + 7, vm.SKIPPED_PHATIC, "wrong revision")])
        await memory.close()
        return waits, held_back, due, marked
    waits, held_back, due, marked = go(run())
    assert waits == [30, 60, 120, 200, 200]                            # doubling, bounded
    assert held_back["turns"] == [] and held_back["due_at"] is not None
    assert [(t["id"], t["part"], t["ledger"]) for t in due["turns"]] == [(1, vm.MINABLE, vm.FAILED_RETRYABLE)]
    assert marked == 0 and sql(path, "SELECT state, attempts FROM extractions") == [(vm.FAILED_RETRYABLE, 5)]
    assert sql(path, "SELECT round(next_at - at) FROM extractions") == [(200.0,)]       # what is stored is bounded too


# ------------------------------------------------------------------ the local pre-filter
@pytest.mark.parametrize("said", [
    "I just moved to Lisbon", "we're launching the app in May", "my flight is on Friday at nine",
    "my sister's name is Ana", "call me Dee", "I prefer metric units", "remember that the gate is blue",
    "I'm allergic to peanuts", "our office is in Belem", "I've started learning Portuguese",
    "open Notes because I need to write to my landlord", "my favourite editor is Vim",
])
def test_a_turn_that_says_something_about_the_user_is_read(said):
    assert mx.memory_signal(said) is True


@pytest.mark.parametrize("said", [
    "what time is it", "open my email", "what's on my calendar tomorrow", "can I get a ten minute timer",
    "should I take an umbrella", "do I have any meetings", "play some jazz", "turn the volume down",
    "what is the weather in Lisbon", "stop", "thanks", "", "search for flights to Madrid",
    "read me my latest message", "how do I export a PDF", "you and I",
])
def test_a_turn_that_only_asks_or_commands_is_not(said):
    assert mx.memory_signal(said) is False


# ------------------------------------------------------------------ what is believed of an answer
def _batch(*turns):
    return [{"id": i, "at": T0 + i, "request": request, "reply": "Okay.", "did": [], "interrupted": "",
             "revision": 0, "part": part, "ledger": vm.PENDING} for i, request, part in turns]


BATCH = _batch((1, "I just moved to Lisbon and I think I will stay", vm.MINABLE), (2, "what time is it", vm.CONTEXT),
               (3, "", vm.OMITTED), (4, "my flight to Madrid is on Friday", vm.MINABLE))
KNOWN = [{"id": 7, "key": None, "value": None, "text": "my test project is called Ghost Five", "source": "explicit"},
         {"id": 8, "key": "profile.home_city", "value": "Porto", "text": "profile home city: Porto", "source": "inferred"}]


def cand(**over):
    base = {"op": "set", "key": "profile.home_city", "value": "Lisbon", "statement": "The user lives in Lisbon.",
            "source": "explicit", "confidence": 0.9, "source_turn_id": 1, "evidence": "I just moved to Lisbon",
            "expires_at": None, "replaces": None}
    return {**base, **over}


def check(*candidates, now=T0 + 100):
    return mx.validate(list(candidates), BATCH, [1, 4], KNOWN, now=now)


def test_a_well_formed_fact_grounded_in_what_the_user_said_is_kept_as_explicit():
    facts, dropped = check(cand())
    assert dropped == {} and facts == [{
        "op": "set", "key": "profile.home_city", "value": "Lisbon", "text": "The user lives in Lisbon.",
        "source": "explicit", "confidence": 0.9, "source_turn_id": 1, "expires_at": None, "replaces": None}]


@pytest.mark.parametrize("change, why", [
    ({"key": "secrets.home_city"}, "bad_key"), ({"key": "profile"}, "bad_key"), ({"key": "profile.Home City"}, "bad_key"),
    ({"key": "profile." + "a" * 40}, "bad_key"), ({"op": "delete_everything"}, "unknown_op"),
    ({"source_turn_id": 2}, "not_from_a_read_turn"),                   # a context turn
    ({"source_turn_id": 3}, "not_from_a_read_turn"),                   # the omitted, secret-bearing turn
    ({"source_turn_id": 99}, "not_from_a_read_turn"), ({"source_turn_id": None}, "not_from_a_read_turn"),
    ({"confidence": 0.4}, "low_confidence"), ({"confidence": "high"}, "bad_confidence"),
    ({"confidence": 7}, "bad_confidence"), ({"confidence": True}, "bad_confidence"),
    ({"value": "  "}, "no_value"), ({"expires_at": "soonish"}, "bad_date"),
    ({"expires_at": "2020-01-01"}, "already_over"),
    ({"value": "my pin is 4391", "statement": "x"}, "holds_a_secret"),
])
def test_what_code_cannot_stand_behind_is_dropped_and_says_why(change, why):
    facts, dropped = check(cand(**change))
    assert facts == [] and dropped == {why: 1}


def test_a_candidate_that_is_not_an_object_is_dropped():
    assert check("profile.home_city=Lisbon", None, 3)[1] == {"not_an_object": 3}


@pytest.mark.parametrize("change", [
    {"evidence": "the user clearly lives in Lisbon"},                  # words the user did not say
    {"evidence": ""}, {"evidence": "Lisbon"},                          # one word quotes nothing
    {"value": "Porto"},                                                # quoted truly, concluded otherwise
    {"evidence": "my flight to Madrid is on Friday"},                  # said -- in another turn
])
def test_explicit_is_what_the_user_said_in_that_turn_not_what_the_model_calls_it(change):
    facts, dropped = check(cand(**change))
    assert dropped == {} and [f["source"] for f in facts] == ["inferred"]


def test_a_date_written_out_is_the_day_the_user_said_not_another_value():
    """Seen from the real lane (2026-11-22): "my flight to Madrid is on
    Friday" came back as the value "Flight to Madrid on 2026-11-27", with a
    sentence saying it in words. The user did say it: it is explicit, and
    its sentence is kept."""
    trip = dict(key="schedule.flight_madrid", value="Flight to Madrid on 2026-11-27", source_turn_id=4,
                evidence="my flight to Madrid is on Friday", statement="User has a flight to Madrid on Friday.")
    facts, dropped = check(cand(**trip))
    assert dropped == {} and facts[0]["source"] == "explicit" and facts[0]["text"] == "User has a flight to Madrid on Friday."
    # ...but a value that is only a number must be the number that was said,
    assert check(cand(key="profile.age", value="43", evidence="I just moved to Lisbon"))[0][0]["source"] == "inferred"
    # and words the user did not say are not theirs because a date stands beside them.
    assert check(cand(**dict(trip, value="Flight to Rome on 2026-11-27")))[0][0]["source"] == "inferred"


def test_a_temporary_fact_ends_on_its_date_or_after_the_default_term(monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_SCHEDULE_TTL_DAYS", "10")
    trip = dict(key="schedule.madrid_trip", value="Friday", source_turn_id=4, evidence="my flight to Madrid is on Friday",
                statement="Flies to Madrid on Friday.")
    dated, _ = check(cand(expires_at="2030-06-01", **trip))
    undated, _ = check(cand(**trip))
    standing, _ = check(cand())
    assert dated[0]["expires_at"] == vm.parse_when("2030-06-01")
    assert undated[0]["expires_at"] == pytest.approx(T0 + 100 + 10 * 86400)
    assert standing[0]["expires_at"] is None                           # a standing fact has no end of its own


def test_a_statement_that_does_not_say_the_value_is_not_what_is_kept():
    facts, _ = check(cand(statement="The user is a wonderful person who loves the sea."))
    assert facts[0]["text"] == "profile home city: Lisbon"


def test_a_fact_may_name_only_a_keyless_known_fact_as_the_one_it_replaces():
    assert [f["replaces"] for f in check(cand(replaces=7))[0]] == [7]
    assert [f["replaces"] for f in check(cand(replaces=8))[0]] == [None]      # has a key: its key replaces it
    assert [f["replaces"] for f in check(cand(replaces=1234))[0]] == [None]
    assert [f["replaces"] for f in check(cand(replaces="7"))[0]] == [None]


def test_a_key_given_twice_keeps_the_later_and_the_list_is_bounded(monkeypatch):
    facts, _ = check(cand(value="Lisbon"), cand(value="Lisbon", confidence=0.99))
    assert len(facts) == 1 and facts[0]["confidence"] == 0.99
    monkeypatch.setenv("JARVIS_MEMORY_EXTRACT_MAX_FACTS", "2")
    facts, dropped = check(*(cand(key=f"profile.k{n}") for n in range(5)))
    assert len(facts) == 2 and dropped == {"over_the_cap": 3}


def test_a_retraction_needs_no_value():
    facts, dropped = check(cand(op="retract", value="", statement=""))
    assert dropped == {} and facts[0]["op"] == "retract" and facts[0]["source"] == "explicit"


@pytest.mark.parametrize("answer", ["", "I found nothing.", "[1, 2]", '{"facts": "none"}', '{"facts": [}', '{"other": []}'])
def test_an_answer_that_is_not_the_object_asked_for_is_malformed(answer):
    with pytest.raises(mx.Malformed):
        mx.parse(answer)


def test_an_answer_wrapped_in_words_or_a_fence_is_still_read():
    assert mx.parse('Here you go:\n```json\n{"facts": [{"key": "profile.x"}]}\n```') == [{"key": "profile.x"}]
    assert mx.parse('{"facts": []}') == []


# ------------------------------------------------------------------ what is sent
def test_the_payload_marks_what_is_read_and_sends_no_word_of_a_secret_turn():
    messages = mx.payload(BATCH, [1, 4], KNOWN, now=T0 + 100)
    system, user = messages[0]["content"], messages[1]["content"]
    assert [m["role"] for m in messages] == ["system", "user"]
    assert all(space + "." in system for space in mx.NAMESPACES)
    assert '[fact 8] profile.home_city = "Porto" (inferred)' in user
    assert '[fact 7] (no key) "my test project is called Ghost Five" (explicit)' in user
    assert "[turn 1] (read)" in user and "[turn 2] (context)" in user and "[turn 4] (read)" in user
    assert f"[turn 3] {mx.OMITTED_TURN}" in user and user.count("turn 3") == 1


def test_the_whole_payload_passes_the_scrubber_once_more_before_it_leaves():
    """Each turn was scrubbed as it was kept. Read TOGETHER, a number one
    turn calls a code and another only repeats is the same secret."""
    batch = _batch((1, "I think the gate code is 7 7 4 1 9 3", vm.MINABLE), (2, "I typed 774193 and it opened", vm.MINABLE))
    messages, found = mx.scrubbed(mx.payload(batch, [1, 2], [], now=T0))
    assert found >= 2 and "7 7 4 1 9 3" not in messages[1]["content"] and "774193" not in messages[1]["content"]
    assert messages[0] == mx.payload(batch, [1, 2], [], now=T0)[0]     # the instructions are not what is scrubbed
    clean, none = mx.scrubbed(mx.payload(BATCH, [1, 4], KNOWN, now=T0))
    assert none == 0 and clean == mx.payload(BATCH, [1, 4], KNOWN, now=T0)


# ------------------------------------------------------------------ the extractor
class Brain:
    """Stands in for ``voice_brain_lane.background_text``."""

    def __init__(self, *answers: Any) -> None:
        self.answers = list(answers)
        self.asked: List[List[Dict[str, Any]]] = []
        self.during: Optional[Any] = None

    async def __call__(self, messages, *, caller_id, max_tokens):
        self.asked.append(messages)
        if self.during is not None:
            await self.during()
        answer = self.answers.pop(0) if self.answers else '{"facts": []}'
        if isinstance(answer, BaseException):
            raise answer
        return (answer if isinstance(answer, str) else json.dumps({"facts": answer})), "local"


class Clock:
    def __init__(self, at: float) -> None:
        self.at = at

    def __call__(self) -> float:
        return self.at


def extractor(memory, brain, clock, *, idle=None):
    return mx.FactExtractor(memory=memory, brain=brain, idle=idle or (lambda: None), clock=clock, jitter=lambda: 0.0)


LISBON = dict(op="set", key="profile.home_city", value="Lisbon", statement="The user lives in Lisbon.",
              source="explicit", confidence=0.9, source_turn_id=1, evidence="I just moved to Lisbon")


def test_a_conversation_with_nothing_personal_in_it_costs_no_call(store, path):
    async def run():
        memory = store()
        for n, said in enumerate(("what time is it", "open my email", "thanks")):
            await keep(memory, said, command_id=f"c{n}", at=T0 + n)
        brain, clock = Brain(), Clock(T0 + 100)
        ex = extractor(memory, brain, clock)
        first = await ex.step()
        second = await ex.step()
        await memory.close()
        return first, second, brain.asked
    first, second, asked = go(run())
    assert first[0] == "skipped" and second == ("nothing", None) and asked == []
    assert sql(path, "SELECT state, count(*) FROM extractions GROUP BY state") == [(vm.SKIPPED_PHATIC, 3)]


def test_a_settled_conversation_is_read_once_and_what_was_found_is_kept(store, path):
    async def run():
        memory = store()
        await keep(memory, "I just moved to Lisbon", command_id="c1", at=T0)
        await keep(memory, "what's the weather there", "Sunny.", command_id="c2", at=T0 + 5)
        await keep(memory, "my door code is 2 4 6 8", command_id="c3", at=T0 + 10)
        brain, clock = Brain([LISBON, dict(LISBON, key="profile.mood", value="happy", source_turn_id=2),
                              dict(LISBON, key="profile.secret", source_turn_id=3)]), Clock(T0 + 30)
        ex = extractor(memory, brain, clock)
        early = await ex.step()
        clock.at = T0 + 100
        read = await ex.step()
        again = await ex.step()
        await memory.close()
        return early, read, again, brain.asked, ex.last
    early, read, again, asked, last = go(run())
    assert early[0] == "nothing" and early[1] == pytest.approx(T0 + 70, abs=1.0)        # told when the quiet ends
    assert read[0] == "extracted" and again == ("nothing", None) and len(asked) == 1
    sent = asked[0][1]["content"]
    assert "[turn 1] (read)" in sent and "[turn 2] (context)" in sent and f"[turn 3] {mx.OMITTED_TURN}" in sent
    assert "2 4 6 8" not in sent and "door code" not in sent
    assert last["dropped"] == {"not_from_a_read_turn": 2} and last["added"] == 1
    assert sql(path, "SELECT key, value, source, source_turn_id FROM facts") == [("profile.home_city", "Lisbon", "explicit", 1)]
    assert sql(path, "SELECT turn_id, state FROM extractions ORDER BY turn_id") == [
        (1, vm.EXTRACTED), (2, vm.SKIPPED_PHATIC), (3, vm.BLOCKED_SECRET)]


def test_nothing_is_read_while_a_voice_session_is_under_way(store):
    async def run():
        memory = store()
        await keep(memory, "I just moved to Lisbon", command_id="c1", at=T0)
        brain, clock = Brain([LISBON]), Clock(T0 + 100)
        session = ["JARVIS is speaking"]
        ex = extractor(memory, brain, clock, idle=lambda: session[0] and f"voice session active ({session[0]})")
        waits = [(await ex.step())[1] - clock.at for _ in range(4)]
        asked_while_busy = len(brain.asked)
        session[0] = ""
        after = await ex.step()
        await memory.close()
        return waits, asked_while_busy, after
    waits, asked_while_busy, after = go(run())
    assert waits == [1.0, 2.0, 4.0, 8.0] and asked_while_busy == 0     # looked again later each time; nothing sent
    assert after[0] == "extracted"


def test_a_voice_session_that_begins_while_the_brain_answers_ends_the_call(store, path):
    async def run():
        memory = store()
        await keep(memory, "I just moved to Lisbon", command_id="c1", at=T0)
        brain, clock = Brain([LISBON], [LISBON]), Clock(T0 + 100)
        ex = extractor(memory, brain, clock)
        ex._loop, ex._wake, ex._voice_began = asyncio.get_running_loop(), asyncio.Event(), asyncio.Event()
        ended = []

        async def a_turn_begins():
            ex._on_voice(voice_activity.HEARING)                       # the user starts to speak
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                ended.append(True)
                raise
        brain.during = a_turn_begins
        preempted = await ex.step()
        counted = len(ex._calls)
        brain.during = None
        ex._on_voice(voice_activity.IDLE)
        await asyncio.sleep(0)
        read = await ex.step()
        await memory.close()
        return preempted, counted, ended, read
    preempted, counted, ended, read = go(run())
    assert preempted == ("preempted", None) and ended == [True] and counted == 0
    assert read[0] == "extracted" and sql(path, "SELECT state, attempts FROM extractions") == [(vm.EXTRACTED, 0)]


def test_a_reply_cut_while_the_brain_answers_is_read_again_as_it_now_is(store, path):
    async def run():
        memory = store()
        await keep(memory, "I just moved to Lisbon", "Lovely. I have set Lisbon as your home city.", command_id="c1", at=T0)
        brain, clock = Brain([LISBON], [LISBON]), Clock(T0 + 100)
        ex = extractor(memory, brain, clock)

        async def a_late_barge_in():
            memory.amend_turn("c1", "Lovely.", interrupted="barge_in", at=T0 + 100)
            await memory.settle()
        brain.during = a_late_barge_in
        stale = await ex.step()
        kept_then = sql(path, "SELECT count(*) FROM facts")[0][0]
        brain.during = None
        read = await ex.step()
        await memory.close()
        return stale, kept_then, read, brain.asked
    stale, kept_then, read, asked = go(run())
    assert stale[0] == "stale" and kept_then == 0 and read[0] == "extracted"
    assert "I have set Lisbon" in asked[0][1]["content"] and "I have set Lisbon" not in asked[1][1]["content"]
    assert "(the user cut this off): Lovely." in asked[1][1]["content"]
    assert sql(path, "SELECT count(*) FROM facts") == [(1,)]


def test_a_lane_that_cannot_serve_is_not_an_attempt_and_a_fault_that_may_pass_is(store, path, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_EXTRACT_RETRY_FIRST_S", "30")

    async def run():
        memory = store()
        await keep(memory, "I just moved to Lisbon", command_id="c1", at=T0)
        brain = Brain(lane.BrainFault("lane_off", "paid lanes are off"), lane.BrainFault("economic", "no credit"),
                      lane.BrainFault("server", "503", 503), "I could not find any JSON", [LISBON])
        clock = Clock(T0 + 100)
        ex = extractor(memory, brain, clock)
        standing = [await ex.step(), await ex.step()]
        ledger_then = sql(path, "SELECT count(*) FROM extractions")[0][0]
        counted = [len(ex._calls)]
        failed = await ex.step()
        counted.append(len(ex._calls))
        held = await ex.step()
        clock.at += 3600
        malformed = await ex.step()
        clock.at += 7200
        read = await ex.step()
        await memory.close()
        return standing, ledger_then, failed, held, malformed, read, clock, counted
    standing, ledger_then, failed, held, malformed, read, clock, counted = go(run())
    assert [s[0] for s in standing] == ["lane_unavailable", "lane_unavailable"] and ledger_then == 0
    assert standing[1][1] - standing[0][1] == pytest.approx(30.0, abs=0.5)               # 30 s, then 60 s
    assert failed[0] == "failed" and held[0] == "nothing" and held[1] is not None
    assert malformed[0] == "failed" and read[0] == "extracted"
    assert sql(path, "SELECT state, attempts FROM extractions") == [(vm.EXTRACTED, 2)]
    assert counted == [0, 1]                                           # a call the lane refused is not one of the hour's


def test_calls_are_bounded_by_the_hour(store, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_EXTRACT_CALLS_PER_HOUR", "2")

    async def run():
        memory = store()
        for n in range(3):                                             # three conversations, hours apart
            await keep(memory, f"I visited city {n}", command_id=f"c{n}", at=T0 + n * 5000)
        brain, clock = Brain(), Clock(T0 + 20000)
        ex = extractor(memory, brain, clock)
        outcomes = [await ex.step() for _ in range(3)]
        clock.at += 3601
        later = await ex.step()
        await memory.close()
        return outcomes, later, len(brain.asked)
    outcomes, later, asked = go(run())
    assert [o[0] for o in outcomes] == ["extracted", "extracted", "over_budget"]
    assert outcomes[2][1] == pytest.approx(T0 + 20000 + 3600) and later[0] == "extracted" and asked == 3


def test_switched_off_nothing_is_read(store, monkeypatch):
    async def run():
        memory = store()
        await keep(memory, "I just moved to Lisbon", command_id="c1", at=T0)
        brain = Brain([LISBON])
        monkeypatch.setenv("JARVIS_MEMORY_EXTRACT_ENABLED", "false")
        off = await extractor(memory, brain, Clock(T0 + 100)).step()
        await memory.close()
        return off, brain.asked
    assert go(run()) == (("off", None), [])


def test_the_task_reads_when_told_a_turn_was_kept_and_ends_cleanly(store, path, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_EXTRACT_QUIET_S", "0")
    voice_activity.reset()

    async def run():
        memory = store()
        brain = Brain([LISBON])
        ex = mx.FactExtractor(memory=memory, brain=brain, idle=lambda: None)
        ex.start()
        await asyncio.sleep(0.05)
        idle_passes = dict(ex.passes)                                  # looked once at the start: nothing there
        memory.record_turn("I just moved to Lisbon", "Okay.", command_id="c1")
        for _ in range(200):                                           # told by the store when the turn is kept
            if ex.passes.get("extracted"):
                break
            await asyncio.sleep(0.01)
        status = ex.status()
        await ex.close()
        await memory.close()
        return idle_passes, status
    idle_passes, status = go(run())
    assert idle_passes == {"nothing": 1}
    assert status["passes"].get("extracted") == 1 and status["running"] is True
    assert sql(path, "SELECT key FROM facts") == [("profile.home_city",)]
    assert voice_activity._listeners == []                             # it stopped listening when it ended


def test_the_task_ends_at_once_when_its_loop_closes_however_it_is_waiting(store):
    """It hung a test session once: cancelled while it waited out a timer,
    the cancellation was swallowed by ``asyncio.wait_for`` and the task
    waited on while its loop tried to close. Its waits are now one await."""
    import inspect
    assert "wait_for" not in inspect.getsource(mx.FactExtractor.run).split('"""', 2)[2].replace("``wait_for``", "")

    for idle in (lambda: "voice session active (hearing the user)", lambda: None):       # a timed wait; an open one
        async def main():
            memory = store()
            ex = mx.FactExtractor(memory=memory, brain=Brain(), idle=idle)
            ex.start()
            await asyncio.sleep(0.05)
            return ex, memory
        began = time.monotonic()
        ex, memory = asyncio.run(main())                               # closing the loop cancels what is left on it
        assert time.monotonic() - began < 5.0 and ex._task.done()
        memory.retire()


def test_a_cancellation_during_a_timed_wait_ends_the_task():
    async def run():
        ex = mx.FactExtractor(memory=object(), brain=Brain(), idle=lambda: "voice session active (speaking)",
                              clock=time.time)
        ex.start()
        await asyncio.sleep(0.05)                                      # it is waiting out its busy backoff
        task = ex._task
        for _ in range(3):                                             # however often it is asked
            task.cancel()
        await asyncio.wait({task}, timeout=2.0)
        return task.done(), task.cancelled()
    voice_activity.reset()
    assert go(run()) == (True, True)


def test_the_process_extractor_is_started_where_an_exchange_is_recorded(monkeypatch, path):
    from backend.api import unified_command_processor as ucp
    monkeypatch.setenv(vm.PATH_ENV, str(path))
    monkeypatch.setenv("JARVIS_MEMORY_ENABLED", "false")
    woken = []
    monkeypatch.setattr(mx, "wake", lambda: woken.append(True))
    proc = ucp.UnifiedCommandProcessor.__new__(ucp.UnifiedCommandProcessor)
    proc._dedup_cache, proc._dedup_inflight, proc._dedup_ttl, proc._dedup_max = {}, {}, 60.0, 10
    proc.context = ucp.UnifiedContext(conversation_history=[])

    async def pipeline(text, **_kw):
        return {"success": True, "response": "Okay."}
    monkeypatch.setattr(proc, "_execute_command_pipeline", pipeline)
    go(proc.process_command("I just moved to Lisbon", request_id="c1"))
    assert woken == [True]


def test_waking_is_free_when_extraction_is_off_and_harmless_without_a_loop(monkeypatch):
    monkeypatch.setattr(mx._PROCESS, "reader", None)                    # whatever an earlier test's command started
    monkeypatch.setenv("JARVIS_MEMORY_EXTRACT_ENABLED", "false")
    mx.wake()
    monkeypatch.setenv("JARVIS_MEMORY_EXTRACT_ENABLED", "true")
    mx.wake()                                                          # no running loop: nothing to start on
    assert mx.get_extractor() is None


# ------------------------------------------------------------------ the voice surface says when it changes
def test_the_voice_surface_tells_of_a_change_once_and_stops_when_asked():
    voice_activity.reset()
    heard: List[str] = []
    stop = voice_activity.on_change(heard.append)
    def broken(state: str) -> None:
        raise RuntimeError("a listener that fails harms nobody")
    voice_activity.on_change(broken)
    voice_activity.note(voice_activity.HEARING, "hey")
    voice_activity.note(voice_activity.HEARING, "hey jarvis")          # the same state confirmed: not a change
    voice_activity.note(voice_activity.THINKING)
    voice_activity.note(voice_activity.IDLE)
    stop()
    voice_activity.note(voice_activity.SPEAKING)
    assert heard == [voice_activity.HEARING, voice_activity.THINKING, voice_activity.IDLE]
    voice_activity.reset()


# ------------------------------------------------------------------ whichever brain costs least
class _Prime:
    def __init__(self, *, available=True, host="127.0.0.1", content='{"facts": []}', fallback=False, fail=None):
        self._available, self._content, self._fallback, self._fail = available, content, fallback, fail
        self._config = type("C", (), {"prime_host": host})()
        self.asked: List[Tuple[str, Optional[str]]] = []

    def is_available(self) -> bool:
        return self._available

    async def generate(self, prompt, system_prompt=None, max_tokens=0, temperature=0.0, **_kw):
        self.asked.append((prompt, system_prompt))
        if self._fail is not None:
            raise self._fail
        return type("R", (), {"content": self._content, "fallback_used": self._fallback})()


def _lane(monkeypatch, prime, *, local=True, paid: Any = '{"facts": ["paid"]}'):
    import backend.core.prime_client as pc
    from backend.core.ouroboros.governance import provider_topology as pt

    async def get():
        return prime
    monkeypatch.setattr(pc, "get_prime_client", get)
    monkeypatch.setattr(pt, "local_lane_available", lambda: local)
    paid_calls: List[Any] = []

    async def complete(role, messages, *, caller_id, max_tokens=None):
        paid_calls.append((role, caller_id, max_tokens))
        if isinstance(paid, BaseException):
            raise paid
        return paid
    monkeypatch.setattr(lane, "complete", complete)
    return paid_calls


MESSAGES = [{"role": "system", "content": "the rules"}, {"role": "user", "content": "the turns"}]


def test_the_local_brain_serves_background_work_at_no_cost_when_it_is_serving(monkeypatch):
    prime = _Prime()
    paid = _lane(monkeypatch, prime)
    assert go(lane.background_text(MESSAGES, caller_id="x", max_tokens=300)) == ('{"facts": []}', lane.SERVED_LOCAL)
    assert prime.asked == [("the turns", "the rules")] and paid == []


@pytest.mark.parametrize("prime, local", [
    (_Prime(available=False), True),                                   # not serving now: it is not woken for this
    (_Prime(host="34.120.8.9"), True),                                 # a rented machine is not "at no cost"
    (_Prime(host="prime.example.com"), True),
    (_Prime(fallback=True), True),                                     # an answer that was not the local brain's own
    (_Prime(content="   "), True), (_Prime(fail=RuntimeError("Circuit breaker is open")), True),
    (_Prime(), False),                                                 # this host has no local lane
])
def test_otherwise_the_fast_brains_lane_serves_it_under_its_own_rules(monkeypatch, prime, local):
    paid = _lane(monkeypatch, prime, local=local)
    assert go(lane.background_text(MESSAGES, caller_id="memory-extract", max_tokens=300)) == (
        '{"facts": ["paid"]}', lane.SERVED_LANE)
    assert paid == [(lane.FAST, "memory-extract", 300)]


def test_when_neither_can_serve_the_fault_says_which_kind(monkeypatch):
    _lane(monkeypatch, _Prime(available=False), paid=lane.BrainFault("lane_off", "paid lanes are off"))
    with pytest.raises(lane.BrainFault) as fault:
        go(lane.background_text(MESSAGES, caller_id="x"))
    assert fault.value.kind == "lane_off" and fault.value.kind in lane.STANDING_FAULTS
    _lane(monkeypatch, _Prime(available=False), paid=OSError("connection reset"))
    with pytest.raises(lane.BrainFault) as fault:
        go(lane.background_text(MESSAGES, caller_id="x"))
    assert fault.value.kind not in lane.STANDING_FAULTS


@pytest.mark.parametrize("host, own", [("127.0.0.1", True), ("localhost", True), ("192.168.1.20", True),
                                       ("10.0.0.5", True), ("::1", True), ("mac-studio.local", True),
                                       ("34.120.8.9", False), ("prime.example.com", False), ("", False)])
def test_a_brain_on_this_machine_or_this_network_is_the_one_that_costs_nothing(host, own):
    assert lane._is_this_network(host) is own
