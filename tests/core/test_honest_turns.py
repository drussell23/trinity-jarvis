"""A kept turn's reply is what the user HEARD.

Before 2026-11-22 a command's whole reply was written to memory the moment
the command returned -- and a command returns when its lines are QUEUED to
the voice. A barge-in after that reached only the RAM note for the next turn:
the stored row, and the conversation the next command follows on from, kept
the unsaid rest as if it had been said, with nothing marking the cut; and
what a stopped command had already done was not kept at all.

Now a turn whose voice reports back is kept OPEN until the voice says how the
reply ended, and the row is settled as said, or cut back to what was heard.
"""
from __future__ import annotations

import asyncio
import json
import os
import sqlite3
import time

import pytest

from backend.core import command_cancel as cc
from backend.core import voice_memory as vm
from backend.core.command_identity import command_scope, voice_reports_end, voice_scope
from backend.core.ouroboros.governance.semantic_index import _StdlibHashingEmbedder


@pytest.fixture
def path(tmp_path):
    return tmp_path / "mem" / "memory.db"


@pytest.fixture
def store(path, monkeypatch):
    monkeypatch.setenv("JARVIS_MEMORY_RECALL_MIN_SIMILARITY", "0.2")
    hashing = _StdlibHashingEmbedder()
    return lambda: vm.VoiceMemory(path, embed=hashing.embed, model="hashing")


def go(coro):
    return asyncio.run(coro)


def rows(path, sql="SELECT command_id, reply, interrupted, settled_at IS NOT NULL, open_by, text FROM turns ORDER BY id"):
    db = sqlite3.connect(str(path))
    try:
        return db.execute(sql).fetchall()
    finally:
        db.close()


def indexed(path):
    db = sqlite3.connect(str(path))
    try:
        return (db.execute("SELECT count(*) FROM memory_text WHERE kind='turn'").fetchone()[0],
                db.execute("SELECT count(*) FROM vectors WHERE kind='turn'").fetchone()[0])
    finally:
        db.close()


async def texts(memory, query):
    return [m.text for m in await memory.recall(query, kinds=(vm.TURN,))]


# ------------------------------------------------------------------ open, then settled
def test_an_open_turn_is_read_by_nothing_until_its_voice_says_it_ended(store, path):
    async def run():
        memory = store()
        memory.record_turn("where is the pharmacy", "It is on Elm Street, open until nine.", command_id="c1",
                           open=True)
        await memory.settle()
        latest = await memory.recall("", kinds=(vm.TURN,))          # "the most recent turns": not this one
        before = await texts(memory, "pharmacy elm street") + latest, indexed(path), rows(path)[0][3]
        memory.settle_turn("c1")
        await memory.settle()
        after = await texts(memory, "pharmacy elm street"), indexed(path), rows(path)[0]
        await memory.close()
        return before, after
    before, after = go(run())
    assert before == ([], (0, 0), 0)
    found, counts, row = after
    assert len(found) == 1 and "JARVIS: It is on Elm Street, open until nine." in found[0]
    assert counts == (1, 1)
    assert row[1:5] == ("It is on Elm Street, open until nine.", "", 1, None)


def test_a_turn_with_no_reporting_voice_is_settled_as_it_is_written(store, path):
    async def run():
        memory = store()
        memory.record_turn("what is two plus two", "Four.", command_id="c1")
        await memory.settle()
        found = await texts(memory, "two plus two")
        await memory.close()
        return found
    assert len(go(run())) == 1
    assert rows(path)[0][2:5] == ("", 1, None)


# ------------------------------------------------------------------ cut
def test_a_reply_cut_after_the_command_returned_keeps_only_what_was_heard(store, path):
    async def run():
        memory = store()
        memory.record_turn("tell me about the pharmacy",
                           "It is on Elm Street. It closes at nine and the pharmacist is called Marguerite.",
                           [{"name": "lookup", "outcome": ["found the pharmacy"]}], command_id="c1", open=True)
        # The barge-in arrives at once: its write is queued behind the turn's own.
        memory.amend_turn("c1", "It is on Elm Street.", interrupted=cc.REASON_BARGE_IN)
        await memory.settle()
        heard = await texts(memory, "elm street")
        by_words = await memory.recall("Marguerite pharmacist", kinds=(vm.TURN,), floor=0.99, need_meaning=False)
        await memory.close()
        return heard, [m.text for m in by_words]
    heard, unsaid = go(run())
    assert unsaid == []                                              # the unsaid words find nothing
    assert len(heard) == 1
    assert "JARVIS (interrupted): It is on Elm Street." in heard[0]
    assert "did: lookup -> found the pharmacy" in heard[0]          # what it did is kept
    command, reply, why, settled, owner, text = rows(path)[0]
    assert (reply, why, settled, owner) == ("It is on Elm Street.", "barge_in", 1, None)
    assert "Marguerite" not in text
    assert indexed(path) == (1, 1)
    assert "Marguerite" not in rows(path, "SELECT group_concat(text) FROM memory_text")[0][0]


def test_a_page_reports_a_barge_in_on_a_reply_already_settled(store, path):
    async def run():
        memory = store()
        memory.record_turn("read me the forecast", "Sunny today. Rain on Thursday and Friday.", command_id="c1")
        await memory.settle()
        memory.amend_turn("c1", "Sunny today.", interrupted=cc.REASON_BARGE_IN)
        await memory.settle()
        by_words = await memory.recall("rain thursday friday", kinds=(vm.TURN,), floor=0.99, need_meaning=False)
        found = [m.text for m in by_words], await texts(memory, "sunny today")
        await memory.close()
        return found
    unsaid, heard = go(run())
    assert unsaid == [] and len(heard) == 1
    assert rows(path)[0][1:4] == ("Sunny today.", "barge_in", 1)
    assert indexed(path) == (1, 1)


def test_nothing_heard_is_kept_as_nothing_heard(store, path):
    async def run():
        memory = store()
        memory.record_turn("explain the tax form", "Certainly. The form has four parts.", command_id="c1", open=True)
        memory.amend_turn("c1", "", interrupted=cc.REASON_BARGE_IN)
        await memory.settle()
        found = await texts(memory, "tax form")
        await memory.close()
        return found
    found = go(run())
    assert len(found) == 1 and found[0].endswith("JARVIS was interrupted before any reply was heard.")
    assert "four parts" not in found[0]


def test_a_stop_before_the_turn_was_kept_changes_nothing_and_the_turn_stands(store, path):
    """A command stopped while it RUNS records what was heard itself as it
    returns; the voice's report came first and found nothing to change."""
    async def run():
        memory = store()
        memory.amend_turn("c1", "It is", interrupted=cc.REASON_BARGE_IN)
        memory.record_turn("where is it", "It is", command_id="c1", interrupted=cc.REASON_BARGE_IN)
        await memory.settle()
        await memory.close()
    go(run())
    assert rows(path)[0][:4] == ("c1", "It is", "barge_in", 1)


def test_the_first_cause_of_a_cut_stands(store, path):
    async def run():
        memory = store()
        memory.record_turn("book the flight", "Booking now. It leaves at", command_id="c1", open=True,
                           interrupted="superseded_by_continuation")
        memory.amend_turn("c1", "Booking now.", interrupted=cc.REASON_VOICE_LOST)
        await memory.settle()
        await memory.close()
    go(run())
    assert rows(path)[0][1:4] == ("Booking now.", "superseded_by_continuation", 1)


def test_a_command_is_kept_once_however_often_it_is_reported(store, path):
    async def run():
        memory = store()
        for _ in range(3):
            memory.record_turn("open the garage", "Opening.", command_id="c1")
        memory.record_turn("something with no command", "Fine.")
        memory.record_turn("something else with no command", "Fine.")
        await memory.settle()
        memory.amend_turn("c1", "Opening.", interrupted="")          # told again, the same: nothing to do
        await memory.settle()
        await memory.close()
    go(run())
    assert [r[0] for r in rows(path)] == ["c1", None, None]


def test_listeners_hear_of_a_turn_when_it_enters_recall_not_while_it_is_open(store):
    async def run():
        memory = store()
        heard = []
        memory.subscribe(heard.append)
        memory.record_turn("where is the pharmacy", "On Elm Street.", command_id="c1", open=True)
        await memory.settle()
        await asyncio.sleep(0)
        while_open = list(heard)
        memory.settle_turn("c1")
        await memory.settle()
        await asyncio.sleep(0)
        await memory.close()
        return while_open, heard
    while_open, heard = go(run())
    assert while_open == [] and heard == [vm.TURN]


# ------------------------------------------------------------------ a process that is gone
def _open_row_owned_by(path, owner, command_id="dead1"):
    db = sqlite3.connect(str(path))
    db.execute("INSERT INTO turns(at, request, reply, actions, text, command_id, interrupted, settled_at, open_by) "
               "VALUES (?, ?, ?, ?, ?, ?, '', NULL, ?)",
               (time.time(), "send the report to Priya", "I have sent it. I also noticed three typos in section two.",
                json.dumps([{"name": "send_mail", "outcome": ["sent to Priya"]}]), "unused", command_id,
                json.dumps(owner) if owner is not None else None))
    db.commit()
    db.close()


def _a_dead_pid() -> int:
    import subprocess
    import sys
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait()
    return child.pid


def test_a_turn_left_open_by_a_process_that_is_gone_is_settled_at_the_next_open(store, path):
    async def first():
        memory = store()
        memory.record_turn("hello", "Hello.", command_id="alive1", open=True)
        await memory.settle()
        await memory.close()
    go(first())
    _open_row_owned_by(path, {"pid": _a_dead_pid(), "started_at": time.time() - 5})
    # "alive1" was opened by THIS process (the test's): it is not an orphan.
    async def later():
        memory = store()
        found = await texts(memory, "report Priya typos")
        again = await memory.settle_orphans()
        await memory.close()
        return found, again
    found, again = go(later())
    by_id = {r[0]: r for r in rows(path)}
    assert by_id["dead1"][1:5] == ("", vm.ORPHANED, 1, None)
    assert len(found) == 1 and "typos" not in found[0]               # nothing says any of it was heard
    assert "did: send_mail -> sent to Priya" in found[0]             # what it did stays
    assert by_id["alive1"][3] == 0 and json.loads(by_id["alive1"][4])["pid"] == os.getpid()
    assert again == 0


def test_the_same_pid_with_another_start_time_is_another_process(store, path):
    async def first():
        memory = store()
        await memory.settle_orphans()
        await memory.close()
    go(first())
    _open_row_owned_by(path, {"pid": os.getpid(), "started_at": 1.0})   # this pid, recycled
    _open_row_owned_by(path, None, command_id="nobody")                 # no owner on record at all
    async def later():
        memory = store()
        await memory.settle_orphans()
        await memory.close()
    go(later())
    assert {r[0]: r[2] for r in rows(path)} == {"dead1": vm.ORPHANED, "nobody": vm.ORPHANED}


def test_a_turn_another_live_process_opened_is_left_to_it(store, path):
    """A second JARVIS on the same file (an ``ov link`` Engine, say) is still
    speaking its reply: only when it is gone is its turn an orphan."""
    import subprocess
    import sys
    from backend.core.process_identity import process_started_at

    async def first():
        memory = store()
        await memory.settle_orphans()
        await memory.close()
    go(first())
    other = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"], stdin=subprocess.PIPE)
    try:
        _open_row_owned_by(path, {"pid": other.pid, "started_at": process_started_at(other.pid)})

        async def while_it_lives():
            memory = store()
            settled = await memory.settle_orphans()
            await memory.close()
            return settled
        assert go(while_it_lives()) == 0
        assert rows(path)[0][2:4] == ("", 0)
    finally:
        other.stdin.close()                                          # its stdin ends: it exits by itself
        other.wait(timeout=30)

    async def after():
        memory = store()
        await memory.recall("anything")                              # the file is opened: orphans are settled
        await memory.close()
    go(after())
    assert rows(path)[0][2:4] == (vm.ORPHANED, 1)


# ------------------------------------------------------------------ a file from before
_OLD_SCHEMA = """
    CREATE TABLE turns (id INTEGER PRIMARY KEY, at REAL NOT NULL, request TEXT NOT NULL,
                        reply TEXT NOT NULL, actions TEXT NOT NULL, text TEXT NOT NULL);
    CREATE TABLE facts (id INTEGER PRIMARY KEY, at REAL NOT NULL, text TEXT NOT NULL,
                        forgotten_at REAL, replaced_by INTEGER);
    CREATE TABLE vectors (kind TEXT NOT NULL, ref INTEGER NOT NULL, model TEXT NOT NULL,
                          vec BLOB NOT NULL, PRIMARY KEY (kind, ref));
    CREATE VIRTUAL TABLE memory_text USING fts5(text, kind UNINDEXED, ref UNINDEXED);
"""


def test_a_file_from_before_is_upgraded_whole_and_its_last_old_turn_is_marked(store, path):
    path.parent.mkdir(parents=True)
    db = sqlite3.connect(str(path))
    db.executescript(_OLD_SCHEMA)
    for n in range(3):
        db.execute("INSERT INTO turns(at, request, reply, actions, text) VALUES (?, ?, ?, '[]', ?)",
                   (time.time() - 3600 + n, f"old request {n}", f"old reply {n}",
                    f"user: old request {n}\nJARVIS: old reply {n}"))
        db.execute("INSERT INTO memory_text(text, kind, ref) VALUES (?, 'turn', ?)",
                   (f"user: old request {n}\nJARVIS: old reply {n}", n + 1))
    db.commit()
    db.close()

    async def run():
        memory = store()
        old = await texts(memory, "old request")
        mark = await memory.meta(vm.HONEST_AFTER)
        memory.record_turn("a new request", "A new reply.", command_id="new1")
        await memory.settle()
        await memory.close()
        return old, mark
    old, mark = go(run())
    assert len(old) == 3                                             # still recalled
    assert mark == "3"
    assert rows(path, "SELECT id, settled_at = at, interrupted FROM turns WHERE id <= 3") == [
        (1, 1, ""), (2, 1, ""), (3, 1, "")]
    assert rows(path, "SELECT id, command_id FROM turns WHERE id > 3") == [(4, "new1")]

    async def again():                                               # a second open changes nothing
        memory = store()
        mark = await memory.meta(vm.HONEST_AFTER)
        await memory.close()
        return mark
    assert go(again()) == "3"


def test_a_new_file_trusts_every_turn(store):
    async def run():
        memory = store()
        mark = await memory.meta(vm.HONEST_AFTER)
        await memory.close()
        return mark
    assert go(run()) == "0"


# ------------------------------------------------------------------ the voice's word
def test_whoever_keeps_the_exchange_is_told_how_the_voice_ended():
    class Keeper:
        def __init__(self):
            self.told = []

        def ended(self, request_id, heard):
            self.told.append((request_id, None if heard is None else (heard.text, heard.reason, heard.unsaid)))

    keeper = Keeper()
    cc.on_voice_end(keeper.ended)

    def broken(_request_id, _heard):
        raise RuntimeError("a listener that fails")
    cc.on_voice_end(broken)

    cc.note_said("c1")
    cc.note_heard("c2", "It is on", unsaid="Elm Street.")
    cc.note_heard("c3", "", reason=cc.REASON_VOICE_LOST)
    cc.note_said("")
    assert keeper.told == [("c1", None), ("c2", ("It is on", "barge_in", "Elm Street.")),
                           ("c3", ("", "voice_lost", ""))]
    assert cc.heard_record("c2").reason == cc.REASON_BARGE_IN

    told = keeper.told
    del keeper                                                       # held weakly: gone with its owner
    import gc
    gc.collect()
    cc.note_said("c4")
    assert len(told) == 3


def test_only_a_voice_that_reports_makes_a_command_wait_for_it():
    async def sink(text, source=""):
        return True
    assert voice_reports_end() is False
    with voice_scope(sink):
        assert voice_reports_end() is False                          # a page: it plays what it is sent
    with voice_scope(sink, reports_end=True):
        assert voice_reports_end() is True
    with voice_scope(None, reports_end=True):
        assert voice_reports_end() is False                          # no voice: nobody to report
    assert voice_reports_end() is False


# ------------------------------------------------------------------ the one place an exchange is kept
def _processor(monkeypatch, path, reply, *, actions=None, cancel_after=None):
    from backend.api import unified_command_processor as ucp

    monkeypatch.setenv(vm.PATH_ENV, str(path))
    hashing = _StdlibHashingEmbedder()
    monkeypatch.setattr(vm.VoiceMemory, "_vectors_of", lambda self, t: None if not t else [
        __import__("numpy").asarray(v, dtype="float32") for v in hashing.embed(t)])
    monkeypatch.setattr(vm.VoiceMemory, "_model", lambda self: "hashing")
    vm.reset_for_tests()
    proc = ucp.UnifiedCommandProcessor.__new__(ucp.UnifiedCommandProcessor)
    proc._dedup_cache, proc._dedup_inflight = {}, {}
    proc._dedup_ttl, proc._dedup_max = 60.0, 10
    proc.context = ucp.UnifiedContext(conversation_history=[])
    cc.on_voice_end(proc._voice_ended)

    async def pipeline(text, **_kw):
        result = {"success": True, "response": reply}
        if actions:
            result["actions"] = actions
        if cancel_after is not None:
            cc.note_heard(cancel_after[0], cancel_after[1])
            cc.cancel_command(cancel_after[0], cc.REASON_BARGE_IN)
        return result

    monkeypatch.setattr(proc, "_execute_command_pipeline", pipeline)
    return proc


async def _sink(text, source=""):
    return True


def test_a_spoken_command_is_kept_open_and_settled_when_its_voice_says_so(monkeypatch, path):
    proc = _processor(monkeypatch, path, "It is on Elm Street.")

    async def run():
        with command_scope("c1"), voice_scope(_sink, reports_end=True):
            await proc.process_command("where is the pharmacy", request_id="c1")
        memory = vm.get_voice_memory()
        await memory.settle()
        open_then = rows(path)[0][3]
        cc.note_said("c1")
        await memory.settle()
        await vm.close_voice_memory()
        return open_then
    assert go(run()) == 0
    assert rows(path)[0][:4] == ("c1", "It is on Elm Street.", "", 1)


def test_a_barge_in_after_the_command_returned_cuts_the_exchange_here_and_in_memory(monkeypatch, path):
    acts = [{"name": "lookup", "arguments": {}, "outcome": ["found it"]}]
    proc = _processor(monkeypatch, path, "It is on Elm Street. It closes at nine.", actions=acts)

    async def run():
        with command_scope("c1"), voice_scope(_sink, reports_end=True):
            await proc.process_command("where is the pharmacy", request_id="c1")
        cc.note_heard("c1", "It is on Elm Street.", unsaid="It closes at nine.")
        memory = vm.get_voice_memory()
        await memory.settle()
        await vm.close_voice_memory()
    go(run())
    assert rows(path)[0][:4] == ("c1", "It is on Elm Street.", "barge_in", 1)
    said = [t for t in proc.context.conversation_history if t["role"] == "assistant"]
    assert [(t["content"], t["interrupted"], t["actions"][0]["name"]) for t in said] == [
        ("It is on Elm Street.", "barge_in", "lookup")]
    assert "nine" not in json.dumps(proc.context.recent_turns())


def test_a_command_stopped_while_it_ran_keeps_what_was_heard_and_what_it_did(monkeypatch, path):
    acts = [{"name": "send_mail", "arguments": {"to": "Priya"}, "outcome": ["sent"]}]
    proc = _processor(monkeypatch, path, "I have sent it. I also noticed three typos.", actions=acts,
                      cancel_after=("c1", "I have sent it."))

    async def run():
        with command_scope("c1"), voice_scope(_sink, reports_end=True):
            result = await proc.process_command("send the report to Priya", request_id="c1")
        memory = vm.get_voice_memory()
        await memory.settle()
        await vm.close_voice_memory()
        return result
    result = go(run())
    assert result["interrupted"] is True and result["actions"] == acts
    command, reply, why, settled, owner, text = rows(path)[0]
    # The voice had said, word for word, where it was cut: nothing more is waited for.
    assert (reply, why, settled, owner) == ("I have sent it.", "barge_in", 1, None)
    assert "did: send_mail -> sent" in text and "typos" not in text


def test_a_barge_in_that_arrives_while_the_exchange_is_being_kept_is_not_lost(monkeypatch, path):
    """Keeping an exchange reads it for secrets off the event loop, so the
    loop runs on meanwhile: a barge-in in that moment finds nothing kept to
    cut back, and must still be what the record says."""
    proc = _processor(monkeypatch, path, "It is on Elm Street. It closes at nine.")
    built = proc.context.scrubbed_turn

    def interrupted_meanwhile(role, content, actions=None, **kw):
        if role == "assistant":
            cc.note_heard("c1", "It is on Elm Street.", unsaid="It closes at nine.")
        return built(role, content, actions, **kw)
    monkeypatch.setattr(proc.context, "scrubbed_turn", interrupted_meanwhile)

    async def run():
        with command_scope("c1"), voice_scope(_sink, reports_end=True):
            await proc.process_command("where is the pharmacy", request_id="c1")
        await vm.get_voice_memory().settle()
        await vm.close_voice_memory()
    go(run())
    assert rows(path)[0][:4] == ("c1", "It is on Elm Street.", "barge_in", 1)
    said = [t for t in proc.context.conversation_history if t["role"] == "assistant"]
    assert [(t["content"], t["interrupted"]) for t in said] == [("It is on Elm Street.", "barge_in")]


def test_a_typed_command_is_settled_as_it_returns(monkeypatch, path):
    proc = _processor(monkeypatch, path, "Four.")

    async def run():
        await proc.process_command("what is two plus two", request_id="c1")
        await vm.get_voice_memory().settle()
        await vm.close_voice_memory()
    go(run())
    assert rows(path)[0][:4] == ("c1", "Four.", "", 1)


def test_a_reply_of_which_nothing_was_heard_leaves_the_exchange():
    from backend.api import unified_command_processor as ucp
    context = ucp.UnifiedContext(conversation_history=[])
    context.record_turn("user", "explain the form", command_id="c1")
    context.record_turn("assistant", "Certainly. It has four parts.", command_id="c1")
    assert context.amend_reply("c1", "", "barge_in") is True
    assert [t["role"] for t in context.conversation_history] == ["user"]
    assert context.amend_reply("c1", "anything", "barge_in") is False
