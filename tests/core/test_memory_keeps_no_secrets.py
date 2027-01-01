"""Nothing this process keeps of what was said holds a secret.

One seam (``voice_memory.scrub``) over one redactor, on every path that
keeps words: the file's turns (open, settled, amended), activities, facts
and plans; the turn memory and the conversation in RAM. A turn a secret was
taken out of is marked and read by nothing. A file kept under an older
scrubber is scrubbed again and compacted, so what was removed is not left
in its word index, its write-ahead log or its free pages.
"""
from __future__ import annotations

import ast
import asyncio
import json
import re
import sqlite3
import time
from pathlib import Path

import pytest

from backend.core import voice_memory as vm
from backend.core.ouroboros.governance import spoken_secrets as ss
from backend.core.ouroboros.governance.egress_redactor import REDACTED as R
from backend.core.ouroboros.governance.semantic_index import _StdlibHashingEmbedder
from tests.support import fake_credentials as fake

REPO = Path(__file__).resolve().parents[2]
CARD = "4111" + " 1111" * 3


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


def sql(path, statement, *args):
    db = sqlite3.connect(str(path))
    try:
        return db.execute(statement, args).fetchall()
    finally:
        db.close()


def bytes_of(path) -> bytes:
    raw = b""
    for name in (path, Path(f"{path}-wal"), Path(f"{path}-shm")):
        if name.exists():
            raw += name.read_bytes()
    return raw


# ------------------------------------------------------------------ the seam
def test_the_seam_takes_out_spoken_and_token_secrets_and_counts_them():
    assert vm.scrub("my pin is 4391") == (f"my pin is {R}", 1)
    assert vm.scrub(f"the key is {fake.ANTHROPIC_KEY} and my password is hunter2")[1] == 2
    assert vm.scrub("flight 4391 leaves at nine") == ("flight 4391 leaves at nine", 0)
    assert vm.scrub("") == ("", 0)


def test_what_the_seam_cannot_read_is_not_kept(monkeypatch):
    def broken(_text):
        raise RuntimeError("the reader failed")
    monkeypatch.setattr(ss, "spans", broken)
    assert vm.scrub("anything at all") == ("", 1)


def test_actions_are_read_as_structure_and_as_speech():
    acts, found = vm.scrub_actions([
        {"name": "fill_form", "arguments": {"password": "hunter2", "code": "439182", "pin": 4391,
                                            "flight": 4391, "to": "Priya"},
         "outcome": ["typed it", "your verification code is 439182", f"charged {CARD}"]}])
    args = acts[0]["arguments"]
    assert args["password"] == R and args["code"] == R and args["pin"] == R
    assert args["flight"] == 4391 and args["to"] == "Priya"
    assert acts[0]["outcome"] == ["typed it", f"your verification code is {R}", f"charged {R}"]
    assert found >= 5 and acts[0]["name"] == "fill_form"
    assert vm.scrub_actions([{"name": "open_app", "arguments": {"app": "Notes"}, "outcome": ["opened"]}]) == (
        [{"name": "open_app", "arguments": {"app": "Notes"}, "outcome": ["opened"]}], 0)
    assert vm.scrub_actions(None) == ([], 0)


# ------------------------------------------------------------------ turns
def test_a_turn_a_secret_was_taken_out_of_is_marked_and_read_by_nothing(store, path):
    async def run():
        memory = store()
        memory.record_turn("my bank verification code is 4 3 9 1 8 2, enter it", "Entered it for the bank.",
                           [{"name": "type_text", "arguments": {"text": "439182"}, "outcome": ["typed 439182"]}],
                           command_id="c1")
        memory.record_turn("what is the bank's phone number", "It is 415 555 0123.", command_id="c2")
        await memory.settle()
        found = [m.text for m in await memory.recall("bank verification code", kinds=(vm.TURN,))]
        latest = [m.text for m in await memory.recall("", kinds=(vm.TURN,))]
        await memory.close()
        return found, latest
    found, latest = go(run())
    assert all("verification" not in text for text in found + latest) and len(latest) == 1
    marked = sql(path, "SELECT command_id, request, actions, secrets_redacted FROM turns ORDER BY id")
    # The request named it; the action's argument and outcome repeated it with nothing calling it a code.
    assert marked[0] == ("c1", f"my bank verification code is {R}, enter it",
                         json.dumps([{"name": "type_text", "arguments": {"text": R}, "outcome": [f"typed {R}"]}]), 3)
    assert marked[1][3] == 0
    assert sql(path, "SELECT ref FROM memory_text WHERE kind = 'turn'") == [(2,)]
    assert sql(path, "SELECT ref FROM vectors WHERE kind = 'turn'") == [(2,)]
    raw = bytes_of(path)
    assert b"4 3 9 1 8 2" not in raw and b"439182" not in raw


def test_a_reply_cut_later_is_read_knowing_what_its_turn_named(store, path):
    async def run():
        memory = store()
        memory.record_turn("my code is 7 7 4 1 9 3, read it back", "Sure. It is 7 7 4 1 9 3, shall I enter it?",
                           command_id="c1", open=True)
        memory.amend_turn("c1", "Sure. It is 7 7 4", interrupted="barge_in")      # cut inside the code
        await memory.settle()
        await memory.close()
    go(run())
    assert sql(path, "SELECT reply, interrupted, secrets_redacted > 0 FROM turns") == [
        (f"Sure. It is {R}", "barge_in", 1)]
    assert b"7 7 4" not in bytes_of(path)


def test_a_cut_of_a_marked_turn_whose_secret_is_no_longer_known_keeps_no_reply(store, path):
    async def first():
        memory = store()
        memory.record_turn("my code is 7 7 4 1 9 3, read it back", "Sure. It is 7 7 4 1 9 3.", command_id="c1")
        await memory.settle()
        await memory.close()
    go(first())

    async def another_process():                                       # it never saw what the turn named
        memory = store()
        memory.amend_turn("c1", "Sure. It is 7 7 4", interrupted="barge_in")
        await memory.settle()
        await memory.close()
    go(another_process())
    assert sql(path, "SELECT reply, interrupted FROM turns") == [("", "barge_in")]
    assert b"7 7 4" not in bytes_of(path)


def test_an_open_turn_with_a_secret_stays_unread_when_it_settles_and_when_it_is_cut(store, path):
    async def run():
        memory = store()
        memory.record_turn("my pin is 4391", "Got it, it's saved in the form.", command_id="c1", open=True)
        memory.record_turn("read me the confirmation", "Your login code is 9 9 0 1 2 3 and it expires soon.",
                           command_id="c2", open=True)
        memory.settle_turn("c1")
        memory.amend_turn("c2", "Your login code is 9 9 0 1 2 3", interrupted="barge_in")
        await memory.settle()
        latest = await memory.recall("", kinds=(vm.TURN,))
        await memory.close()
        return latest
    assert go(run()) == []
    rows = sql(path, "SELECT command_id, reply, secrets_redacted, settled_at IS NOT NULL FROM turns ORDER BY id")
    assert rows[0] == ("c1", "Got it, it's saved in the form.", 1, 1)
    assert rows[1][1] == f"Your login code is {R}" and rows[1][2] >= 1 and rows[1][3] == 1
    assert sql(path, "SELECT count(*) FROM memory_text") == [(0,)] and sql(path, "SELECT count(*) FROM vectors") == [(0,)]
    assert b"9 9 0 1 2 3" not in bytes_of(path) and b"4391" not in bytes_of(path)


def test_a_fact_holding_a_secret_is_not_kept_and_says_so(store, path):
    async def run():
        memory = store()
        refused = await memory.remember("my garage code is 2468")
        kept = await memory.remember("my garage is painted green")
        await memory.close()
        return refused, kept
    refused, kept = go(run())
    assert refused == {"remembered": "", "replaced": "", "refused": "secret"}
    assert kept["remembered"] == "my garage is painted green"
    assert sql(path, "SELECT text FROM facts") == [("my garage is painted green",)]
    assert b"2468" not in bytes_of(path)


def test_an_activity_keeps_its_window_with_the_secret_out(store, path):
    async def run():
        memory = store()
        memory.record_activity(time.time() - 60, time.time(), "Notes", "Wifi password is tangerine44")
        await memory.settle()
        await memory.close()
    go(run())
    assert sql(path, "SELECT app, window, text FROM activity") == [
        ("Notes", f"Wifi password is {R}", f"Notes: Wifi password is {R}")]
    assert b"tangerine44" not in bytes_of(path)


def test_a_plan_holding_a_secret_is_not_kept(store):
    async def run():
        memory = store()
        kept = await memory.keep_plan("ax", "k1", app="Bank", goal="log in", steps=["click Login", "type the code is 439182"])
        fine = await memory.keep_plan("ax", "k2", app="Notes", goal="new note", steps=["click New Note"])
        await memory.close()
        return kept, fine
    assert go(run()) == (False, True)


# ------------------------------------------------------------------ in RAM
def test_the_turn_memory_keeps_no_secret_for_the_next_turn():
    from backend.core import voice_two_brain as vtb
    memory = vtb.TurnMemory()
    memory.note_interrupted("enter my code, it is 4 3 9 1 8 2", "Your code is 4 3 9 1", ["typed code 439182 is done"],
                            unsaid="8 2, and your password is hunter2.", resay="Your code is 4 3 9 1 8 2.")
    notes = memory.context_notes()
    assert "4 3 9 1" not in notes and "hunter2" not in notes
    assert memory.interrupted.resay == ""                             # a line with a secret is not said again
    memory.note_interrupted("open mail", "Opening", [], unsaid="Mail now.", resay="Opening Mail now.")
    assert memory.interrupted.resay == "Opening Mail now." and "Mail now." in memory.context_notes()


def test_the_conversation_the_next_command_follows_keeps_no_secret():
    from backend.api import unified_command_processor as ucp
    context = ucp.UnifiedContext(conversation_history=[])
    context.record_turn("user", "my verification code is 439182, type it in", command_id="c1")
    context.record_turn("assistant", "Typed it. Your code 439182 was accepted.",
                        [{"name": "type_text", "arguments": {"code": "439182"}, "outcome": ["typed"]}], command_id="c1")
    context.record_turn("user", "book flight 4391", command_id="c2")
    seen = json.dumps(context.recent_turns())
    assert "439182" not in seen and "flight 4391" in seen
    # A reply that repeats the code without calling it one, and is then cut inside it.
    named = vm.secret_values("my code is 7 7 4 1 9 3", "Entering 7 7 4 1 9 3 now.")
    context.record_turn("user", "my code is 7 7 4 1 9 3", command_id="c4", named=named)
    context.record_turn("assistant", "Entering 7 7 4 1 9 3 now.", command_id="c4", named=named)
    assert "7 7 4" not in json.dumps(context.recent_turns())
    context.amend_reply("c4", "Entering 7 7 4", "barge_in")
    assert "7 7 4" not in json.dumps(context.recent_turns()) and "_named" not in json.dumps(context.recent_turns())
    context.record_turn("assistant", "Here is the long answer.", command_id="c3")
    context.amend_reply("c3", "my pin is 4391", "barge_in")
    assert "4391\"" not in json.dumps([t for t in context.conversation_history if t.get("command_id") == "c3"])


# ------------------------------------------------------------------ a file kept under an older scrubber
_OLD_SCHEMA = """
    CREATE TABLE turns (id INTEGER PRIMARY KEY, at REAL NOT NULL, request TEXT NOT NULL,
                        reply TEXT NOT NULL, actions TEXT NOT NULL, text TEXT NOT NULL);
    CREATE TABLE facts (id INTEGER PRIMARY KEY, at REAL NOT NULL, text TEXT NOT NULL,
                        forgotten_at REAL, replaced_by INTEGER);
    CREATE TABLE vectors (kind TEXT NOT NULL, ref INTEGER NOT NULL, model TEXT NOT NULL,
                          vec BLOB NOT NULL, PRIMARY KEY (kind, ref));
    CREATE VIRTUAL TABLE memory_text USING fts5(text, kind UNINDEXED, ref UNINDEXED);
    CREATE TABLE activity (id INTEGER PRIMARY KEY, at REAL NOT NULL, until REAL NOT NULL,
                           app TEXT NOT NULL, window TEXT NOT NULL, text TEXT NOT NULL);
    CREATE TABLE plans (namespace TEXT NOT NULL, key TEXT NOT NULL, app TEXT NOT NULL,
                        goal TEXT NOT NULL, steps TEXT NOT NULL, stored_at REAL NOT NULL,
                        verified_at REAL NOT NULL, verified_runs INTEGER NOT NULL,
                        PRIMARY KEY (namespace, key));
"""
SECRETS = (b"tangerine44", b"7 7 4 1 9 3", b"774193", b"6 6 0 2", b"correct horse battery", b"3141 5926")


def _an_old_file(path, *, wal: bool = True):
    """A file as it was kept before: secrets in every table, in the word
    index, in the write-ahead log, and in pages since freed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path))
    if wal:
        db.execute("PRAGMA journal_mode=WAL")
    db.executescript(_OLD_SCHEMA)
    now = time.time()
    turns = [
        ("what is the weather", "Sunny and mild.", "[]"),
        ("my bank verification code is 7 7 4 1 9 3", "Entered 7 7 4 1 9 3 for you.",
         json.dumps([{"name": "type_text", "arguments": {"code": "774193"}, "outcome": ["typed"]}])),
        ("book flight 4391 to Lisbon", "Booked flight 4391.", "[]"),
        ("the wifi password is tangerine44", "Noted.", "[]"),
    ]
    for n, (request, reply, actions) in enumerate(turns):
        text = f"user: {request}\nJARVIS: {reply}"
        db.execute("INSERT INTO turns(at, request, reply, actions, text) VALUES (?, ?, ?, ?, ?)",
                   (now - 500 + n, request, reply, actions, text))
        db.execute("INSERT INTO memory_text(text, kind, ref) VALUES (?, 'turn', ?)", (text, n + 1))
        db.execute("INSERT INTO vectors(kind, ref, model, vec) VALUES ('turn', ?, 'an-older-model', ?)", (n + 1, b"\x00" * 8))
    db.execute("INSERT INTO facts(at, text) VALUES (?, ?)", (now, "my test project is called Ghost Five"))
    db.execute("INSERT INTO facts(at, text) VALUES (?, ?)", (now, "the door code is 6 6 0 2"))
    for n, text in enumerate(("my test project is called Ghost Five", "the door code is 6 6 0 2")):
        db.execute("INSERT INTO memory_text(text, kind, ref) VALUES (?, 'fact', ?)", (text, n + 1))
        db.execute("INSERT INTO vectors(kind, ref, model, vec) VALUES ('fact', ?, 'an-older-model', ?)", (n + 1, b"\x00" * 8))
    for n, (app, window) in enumerate((("Safari", "Lisbon hotels"), ("Notes", "passphrase: correct horse battery"))):
        db.execute("INSERT INTO activity(at, until, app, window, text) VALUES (?, ?, ?, ?, ?)",
                   (now - 90, now - 30, app, window, f"{app}: {window}"))
        db.execute("INSERT INTO memory_text(text, kind, ref) VALUES (?, 'activity', ?)", (f"{app}: {window}", n + 1))
    db.execute("INSERT INTO plans VALUES ('ax', 'k1', 'Bank', 'log in', ?, ?, ?, 1)",
               (json.dumps(["click Login", "type my card number is 3141 5926 5358 9793"]), now, now))
    db.execute("INSERT INTO plans VALUES ('ax', 'k2', 'Notes', 'new note', ?, ?, ?, 1)",
               (json.dumps(["click New Note"]), now, now))
    db.commit()
    # Rows written and deleted: their text is in pages since freed -- more
    # of them than anything written afterwards will happen to reuse.
    for _ in range(80):
        db.execute("INSERT INTO turns(at, request, reply, actions, text) VALUES (?, 'x', 'y', '[]', ?)",
                   (now, "my old code was 7 7 4 1 9 3 " * 120))
    db.commit()
    db.execute("DELETE FROM turns WHERE request = 'x'")
    db.commit()
    assert db.execute("PRAGMA freelist_count").fetchone()[0] > 20
    db.close()


def test_the_old_file_really_holds_what_the_scrub_must_remove(path):
    _an_old_file(path)
    raw = bytes_of(path)
    assert all(secret in raw for secret in SECRETS if secret != b"774193") and b"774193" in raw


def test_a_file_kept_before_is_scrubbed_whole_and_nothing_removed_is_left_in_it(store, path):
    _an_old_file(path)

    async def run():
        memory = store()
        found = [m.text for m in await memory.recall("", kinds=(vm.TURN,), k=10)]
        facts = [m.text for m in await memory.recall("door code project", kinds=(vm.FACT,), k=10)]
        report = dict(memory.last_scrub or {})
        marks = (await memory.meta(vm.SCRUBBED_WITH), await memory.meta(vm.COMPACTED_AFTER))
        await memory.close()
        return found, facts, report, marks
    found, facts, report, marks = go(run())

    raw = bytes_of(path)
    assert [secret for secret in SECRETS if secret in raw] == []          # not in a row, an index, the log or a free page
    assert marks == (ss.RULES_VERSION, ss.RULES_VERSION)
    assert report["integrity"] == "ok" and report["still_in_file"] == 0 and report["removed_strings"] >= 4
    assert (report["turns"], report["turns_changed"], report["turns_marked"]) == (4, 2, 2)
    assert (report["activities_changed"], report["facts_forgotten"], report["plans_dropped"]) == (1, 1, 1)
    # What held no secret is as it was, and still recalled.
    assert sorted(t.split("\n")[0] for t in found) == ["user: book flight 4391 to Lisbon", "user: what is the weather"]
    assert facts == ["my test project is called Ghost Five"]
    assert sql(path, "SELECT request, reply, actions FROM turns WHERE id = 2") == [
        (f"my bank verification code is {R}", f"Entered {R} for you.",
         json.dumps([{"name": "type_text", "arguments": {"code": R}, "outcome": ["typed"]}]))]
    assert sql(path, "SELECT request, secrets_redacted FROM turns WHERE id = 4") == [(f"the wifi password is {R}", 1)]
    assert sql(path, "SELECT secrets_redacted > 0 FROM turns ORDER BY id") == [(0,), (1,), (0,), (1,)]
    assert sql(path, "SELECT text, forgotten_at IS NOT NULL FROM facts ORDER BY id") == [
        ("my test project is called Ghost Five", 0), (f"the door code is {R}", 1)]
    assert sql(path, "SELECT window FROM activity ORDER BY id") == [("Lisbon hotels",), (f"passphrase: {R}",)]
    assert sql(path, "SELECT key FROM plans") == [("k2",)]
    # The word index was rebuilt from what is read; its own copy of each text holds no secret.
    assert sql(path, "SELECT kind, count(*) FROM memory_text GROUP BY kind ORDER BY kind") == [
        ("activity", 2), ("fact", 1), ("turn", 2)]
    assert all(R in c0 or not any(s.decode() in c0 for s in SECRETS)
               for (c0,) in sql(path, "SELECT c0 FROM memory_text_content"))
    assert sql(path, "SELECT kind, ref FROM vectors WHERE kind != 'activity' ORDER BY kind, ref") == [
        ("fact", 1), ("turn", 1), ("turn", 3)]
    assert sql(path, "PRAGMA integrity_check") == [("ok",)]
    assert sorted(p.name for p in path.parent.iterdir() if not p.name.startswith("memory.db")) == []   # no copy left beside it


def test_a_file_already_scrubbed_is_not_scrubbed_again_until_the_rules_change(store, path, monkeypatch):
    _an_old_file(path)

    async def open_once():
        memory = store()
        await memory.recall("anything")
        report = memory.last_scrub
        await memory.close()
        return report
    assert go(open_once()) is not None
    assert go(open_once()) is None
    # A secret the older rules could not see, kept meanwhile: the new rules find it at the next open.
    db = sqlite3.connect(str(path))
    db.execute("INSERT INTO turns(at, request, reply, actions, text, settled_at) VALUES (?, ?, 'ok', '[]', ?, ?)",
               (time.time(), "my pin is 5 5 0 1", "user: my pin is 5 5 0 1\nJARVIS: ok", time.time()))
    db.commit()
    db.close()
    assert go(open_once()) is None and b"5 5 0 1" in bytes_of(path)
    monkeypatch.setattr(ss, "RULES_VERSION", ss.RULES_VERSION + "+test")
    report = go(open_once())
    assert report is not None and report["turns_changed"] == 1 and b"5 5 0 1" not in bytes_of(path)


def test_a_file_another_connection_holds_is_scrubbed_now_and_compacted_at_the_next_open(store, path):
    _an_old_file(path)
    reader = sqlite3.connect(str(path))
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM turns").fetchall()              # a read held open: the log cannot be cut

    async def open_once():
        memory = store()
        await memory.recall("anything")
        marks = (await memory.meta(vm.SCRUBBED_WITH), await memory.meta(vm.COMPACTED_AFTER))
        await memory.close()
        return marks
    try:
        assert go(open_once()) == (ss.RULES_VERSION, None)               # rows scrubbed; the file not yet compacted
        assert sql(path, "SELECT request FROM turns WHERE id = 4") == [(f"the wifi password is {R}",)]
    finally:
        reader.close()
    assert go(open_once()) == (ss.RULES_VERSION, ss.RULES_VERSION)
    assert [secret for secret in SECRETS if secret in bytes_of(path)] == []


def test_a_new_file_has_nothing_to_scrub_and_deletes_securely(store, path):
    async def run():
        memory = store()
        memory.record_turn("remember the milk", "I will.", command_id="c1", open=True)
        memory.amend_turn("c1", "I", interrupted="barge_in")
        await memory.settle()
        marks = (memory.last_scrub, await memory.meta(vm.SCRUBBED_WITH), await memory.meta(vm.COMPACTED_AFTER))
        await memory.close()
        return marks
    assert go(run()) == (None, ss.RULES_VERSION, ss.RULES_VERSION)
    assert sql(path, "SELECT v FROM memory_text_config WHERE k = 'secure-delete'") == [(1,)]


def test_what_is_overwritten_or_taken_out_of_recall_is_not_left_in_the_file(store, path):
    """Not a secret, but not said either: the rest of a reply the user cut
    off. Overwritten, its bytes are zeroed in the page (``secure_delete``)
    and in the word index (FTS5's own ``secure-delete``), not left in free
    space until something happens to reuse it."""
    unsaid = "Zanzibarquettes"

    async def run():
        memory = store()
        for n in range(12):                                            # other rows share the page
            memory.record_turn(f"filler request number {n}", "A filler reply. " * 3, command_id=f"f{n}")
        memory.record_turn("tell me about the trip", f"It starts in Lisbon. Then on to the {unsaid} for a week, "
                           + "with a long tail of words that were never said. " * 4, command_id="c1")
        await memory.settle()
        assert unsaid.encode() in bytes_of(path) and unsaid.lower().encode() in bytes_of(path)
        memory.amend_turn("c1", "It starts in Lisbon.", interrupted="barge_in")
        await memory.settle()
        await memory.close()                                           # the last connection: the log is folded in
    go(run())
    raw = bytes_of(path)
    assert unsaid.encode() not in raw and unsaid.lower().encode() not in raw
    assert sql(path, "SELECT reply FROM turns WHERE command_id = 'c1'") == [("It starts in Lisbon.",)]


# ------------------------------------------------------------------ no write path goes round the seam
_KEPT_TEXT = {"request", "reply", "actions", "text", "value", "app", "window", "goal", "steps"}
_WRITE = re.compile(r"\b(INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE)\s+(turns|facts|activity|plans|memory_text)\b(.*)",
                    re.IGNORECASE | re.DOTALL)
_SCRUBBERS = {"scrub", "scrub_actions"}


def _writes_kept_text(statement: str) -> bool:
    """Does this SQL put a value into a column that keeps words?"""
    m = _WRITE.search(statement)
    if not m:
        return False
    verb, _table, rest = m.group(1).upper(), m.group(2), m.group(3)
    if verb.startswith("INSERT"):
        if re.match(r"\s*\([^)]*\)\s*SELECT\b", rest, re.IGNORECASE):
            return False                                 # a copy of rows already kept (the index rebuilt)
        columns = re.match(r"\s*\(([^)]*)\)", rest)
        named = {c.strip().lower() for c in columns.group(1).split(",")} if columns else _KEPT_TEXT
        return bool(named & _KEPT_TEXT)
    assigned = re.search(r"\bSET\b(.*?)(?:\bWHERE\b|$)", rest, re.IGNORECASE | re.DOTALL)
    names = {part.split("=")[0].strip().lower() for part in (assigned.group(1) if assigned else "").split(",")}
    literal_only = all(re.match(r"\s*\w+\s*=\s*''", part) for part in (assigned.group(1) if assigned else "").split(",")
                       if part.split("=")[0].strip().lower() in _KEPT_TEXT)
    return bool(names & _KEPT_TEXT) and not literal_only


def _calls(fn: ast.AST):
    return {(n.func.id if isinstance(n.func, ast.Name) else getattr(n.func, "attr", ""))
            for n in ast.walk(fn) if isinstance(n, ast.Call)}


def _strings(fn: ast.AST):
    out = []
    for node in ast.walk(fn):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            out.append(node.value)
        elif isinstance(node, ast.JoinedStr):
            out.append("".join(v.value for v in node.values if isinstance(v, ast.Constant) and isinstance(v.value, str)))
    return out


def unscrubbed_writers(source: str):
    """Functions that put words into the memory file without the scrubber."""
    tree = ast.parse(source)
    found = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        # String constants next to each other in the source are one statement.
        text = " ".join(_strings(fn))
        writes = [m.group(0)[:60] for m in re.finditer(
            r"\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE)\s+(?:turns|facts|activity|plans|memory_text)\b.*?(?=\b(?:INSERT\s+(?:OR\s+\w+\s+)?INTO|UPDATE|SELECT\s+\w+\s+FROM|DELETE)\b|$)",
            text, re.IGNORECASE | re.DOTALL) if _writes_kept_text(m.group(0))]
        if writes and not (_calls(fn) & _SCRUBBERS):
            found.append(f"{fn.name}: {writes[0]}")
    return found


def test_every_write_of_words_into_the_memory_file_passes_the_scrubber():
    source = (REPO / "backend/core/voice_memory.py").read_text(encoding="utf-8")
    assert unscrubbed_writers(source) == []
    # ...and the reading is not blind: these are the writers it sees and finds scrubbed.
    tree = ast.parse(source)
    seen = {fn.name for fn in ast.walk(tree) if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
            and (_calls(fn) & _SCRUBBERS)}
    assert {"_record_turn", "_amend_turn", "_settle_orphans", "_record_activity", "_keep_plan", "_remember",
            "_index", "_scrub_turns", "_scrub_activities", "_scrub_facts", "_scrub_plans", "_scrub_tasks",
            "_apply_fact"} <= seen


def test_every_write_of_a_tasks_words_passes_the_gate_that_scrubs():
    """One function writes the ``tasks`` table; whatever calls it asks ``refused``, which scrubs."""
    tree = ast.parse((REPO / "backend/core/task_memory.py").read_text(encoding="utf-8"))
    functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    writers = {fn.name for fn in functions if "INSERT INTO tasks" in " ".join(_strings(fn))}
    callers = {fn.name: _calls(fn) for fn in functions if "_put" in _calls(fn)}
    assert writers == {"_put"} and set(callers) >= {"_keep", "_finish"}
    assert [name for name, calls in callers.items() if "refused" not in calls and name != "change"] == []
    assert "scrub" in next(_calls(fn) for fn in functions if fn.name == "refused")


def test_the_reading_sees_a_write_that_goes_round_the_scrubber():
    assert unscrubbed_writers('''
def _note(self, text):
    self._conn().execute("INSERT INTO facts(at, text) VALUES (?, ?)", (1.0, text))
''') == ["_note: INSERT INTO facts(at, text) VALUES (?, ?)"]
    assert unscrubbed_writers('''
def _retitle(self, ref, window):
    db.execute("UPDATE activity SET window = ?, "
               "text = ? WHERE id = ?", (window, window, ref))
''') != []
    assert unscrubbed_writers('''
def _settle(self, ref, at):
    db.execute("UPDATE turns SET settled_at = ?, open_by = NULL WHERE id = ?", (at, ref))
def _blank(self, ref):
    db.execute("UPDATE turns SET reply = '' WHERE id = ?", (ref,))
def _rebuild(self):
    db.execute("INSERT INTO memory_text(text, kind, ref) SELECT text, ?, id FROM activity", ("activity",))
''') == []


def test_nothing_else_opens_the_memory_file():
    import subprocess
    listed = subprocess.run(["git", "ls-files", "backend/*.py"], cwd=REPO, capture_output=True, text=True,
                            check=True).stdout.split("\n")
    offenders = []
    for rel in listed:
        if not rel or rel.startswith(("backend/venv/", "backend/tests/")) or rel == "backend/core/voice_memory.py":
            continue
        try:
            text = (REPO / rel).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "memory_path(" in text or re.search(r"voice_memory[/\\\\]memory\.db['\"]\s*\)", text):
            if "sqlite3.connect" in text or "aiosqlite" in text:
                offenders.append(rel)
    assert offenders == []


def test_what_is_kept_in_ram_passes_the_same_seam():
    for rel, owner, method in (("backend/core/voice_two_brain.py", "TurnMemory", "note_interrupted"),
                               ("backend/api/unified_command_processor.py", "UnifiedContext", "scrubbed_turn"),
                               ("backend/api/unified_command_processor.py", "UnifiedContext", "amend_reply")):
        tree = ast.parse((REPO / rel).read_text(encoding="utf-8"))
        cls = next(n for n in ast.walk(tree) if isinstance(n, ast.ClassDef) and n.name == owner)
        fn = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == method)
        assert _calls(fn) & _SCRUBBERS, f"{owner}.{method} keeps words without the scrubber"


def test_the_conversation_has_one_writer_and_it_is_given_only_scrubbed_turns():
    """``conversation_history`` is appended to in one place, and that place
    is reached only with what ``scrubbed_turn`` built."""
    tree = ast.parse((REPO / "backend/api/unified_command_processor.py").read_text(encoding="utf-8"))
    appenders, callers = [], {}
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                target = node.func.value
                if node.func.attr in ("append", "insert", "extend") and isinstance(target, ast.Attribute) \
                        and target.attr == "conversation_history":
                    appenders.append(fn.name)
                if node.func.attr == "_append_turn":
                    callers.setdefault(fn.name, set()).update(_calls(fn))
    assert appenders == ["_append_turn"]
    assert set(callers) == {"record_turn", "process_command"}
    assert all("scrubbed_turn" in called or "kept" in called for called in callers.values())


def test_the_processor_reads_an_exchange_for_secrets_off_the_event_loop(monkeypatch, path):
    import threading
    from backend.api import unified_command_processor as ucp

    monkeypatch.setenv(vm.PATH_ENV, str(path))
    monkeypatch.setenv("JARVIS_MEMORY_ENABLED", "false")               # this is about the conversation in RAM
    proc = ucp.UnifiedCommandProcessor.__new__(ucp.UnifiedCommandProcessor)
    proc._dedup_cache, proc._dedup_inflight = {}, {}
    proc._dedup_ttl, proc._dedup_max = 60.0, 10
    proc.context = ucp.UnifiedContext(conversation_history=[])

    async def pipeline(text, **_kw):
        return {"success": True, "response": "Entered 7 7 4 1 9 3 for you.",
                "actions": [{"name": "type_text", "arguments": {"text": "774193"}, "outcome": ["typed 774193"]}]}
    monkeypatch.setattr(proc, "_execute_command_pipeline", pipeline)
    where = []
    real = vm.scrub

    def watched(text, known=frozenset()):
        where.append(threading.current_thread() is threading.main_thread())
        return real(text, known)
    monkeypatch.setattr(vm, "scrub", watched)
    go(proc.process_command("my code is 7 7 4 1 9 3, enter it", request_id="c1"))
    assert where and not any(where)                                    # never on the loop's thread
    kept = json.dumps(proc.context.recent_turns())
    assert "7 7 4" not in kept and "774193" not in kept and kept.count(R) >= 4
