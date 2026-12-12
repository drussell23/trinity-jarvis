"""The learning database holds the voiceprint and nothing else (2026-11-15).

Its 23 other tables -- a goal / pattern / workspace learning system nothing on
the assistant's path read, still written with kernel boot events and
memory-pressure telemetry -- are archived into a cold file (0600), proven
there, then dropped from the live file and compacted, whenever the database
opens. Every test runs on a file in its own temporary directory.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3

import pytest

from backend.intelligence import learning_archive as la


def _legacy(path, *, rows=3):
    """A learning database as the old schema left it: the voiceprint, and
    every retired table with rows (one table with a key to another)."""
    con = sqlite3.connect(str(path))
    con.execute("PRAGMA journal_mode=WAL")                # as the live learning database runs
    con.execute("CREATE TABLE speaker_profiles (speaker_id INTEGER PRIMARY KEY, speaker_name TEXT, "
                "voiceprint_embedding BLOB)")
    con.execute("CREATE TABLE voice_samples (sample_id INTEGER PRIMARY KEY, speaker_id INTEGER, "
                "audio_data BLOB, FOREIGN KEY (speaker_id) REFERENCES speaker_profiles(speaker_id))")
    con.execute("INSERT INTO speaker_profiles VALUES (1, 'Owner', ?)", (os.urandom(768),))
    con.executemany("INSERT INTO voice_samples VALUES (?, 1, ?)", [(i, os.urandom(64)) for i in range(5)])
    for table in la.RETIRED_TABLES:
        fk = ", goal_id TEXT REFERENCES goals(id)" if table == "actions" else ""
        con.execute(f"CREATE TABLE {table} (id TEXT PRIMARY KEY, body TEXT, data BLOB{fk})")
        con.execute(f"CREATE INDEX idx_{table}_body ON {table}(body)")
        con.executemany(f"INSERT INTO {table} (id, body, data) VALUES (?, ?, ?)",
                        [(f"{table}-{i}", "x" * 400, os.urandom(32) if i % 2 else None) for i in range(rows)])
    con.commit()
    con.close()


def _rows(path, table, schema="main"):
    con = sqlite3.connect(str(path))
    try:
        return sorted(con.execute(f"SELECT * FROM {schema}.{table}").fetchall(), key=repr)
    finally:
        con.close()


def _tables(path):
    con = sqlite3.connect(str(path))
    try:
        return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        con.close()


@pytest.fixture
def live(tmp_path, monkeypatch):
    monkeypatch.delenv(la.ARCHIVE_ENV, raising=False)
    path = tmp_path / "learning" / "jarvis_learning.db"
    path.parent.mkdir()
    return path


# ---------------------------------------------------------------- the one move
def test_every_retired_row_is_archived_then_the_live_file_is_voiceprint_only(live):
    _legacy(live)
    voice_before = (_rows(live, "speaker_profiles"), _rows(live, "voice_samples"))
    legacy_before = {t: _rows(live, t) for t in la.RETIRED_TABLES}
    size_before = live.stat().st_size

    done = la.retire(live)

    assert done.done and set(done.dropped) == set(la.RETIRED_TABLES)
    assert done.archived == {t: 3 for t in la.RETIRED_TABLES} and done.compacted
    assert _tables(live) == {"speaker_profiles", "voice_samples"}            # strictly single-purpose
    assert (_rows(live, "speaker_profiles"), _rows(live, "voice_samples")) == voice_before   # untouched
    archive = la.archive_path(live)
    assert archive == live.with_name("jarvis_learning_archive.db")
    assert {t: _rows(archive, t) for t in la.RETIRED_TABLES} == legacy_before   # every row, blobs and NULLs
    assert "speaker_profiles" not in _tables(archive)                          # the biometric never copied
    assert oct(archive.stat().st_mode & 0o777) == "0o600"
    assert live.stat().st_size < size_before                                   # VACUUMed


def test_a_second_open_changes_nothing(live):
    _legacy(live)
    la.retire(live)
    archive = la.archive_path(live)
    before = {t: _rows(archive, t) for t in la.RETIRED_TABLES}
    again = la.retire(live)
    assert again.done and again.dropped == [] and again.archived == {}
    assert {t: _rows(archive, t) for t in la.RETIRED_TABLES} == before


def test_a_writer_holding_the_file_past_the_bound_drops_nothing(live, monkeypatch):
    monkeypatch.setenv("JARVIS_LEARNING_BUSY_TIMEOUT_S", "0.2")
    _legacy(live)
    writer = sqlite3.connect(str(live), isolation_level=None)
    writer.execute("BEGIN IMMEDIATE")                     # another process mid-write
    try:
        done = la.retire(live)
    finally:
        writer.execute("ROLLBACK")
        writer.close()
    assert not done.done and done.dropped == [] and "locked" in done.error
    assert set(la.RETIRED_TABLES) <= _tables(live)
    assert la.retire(live).done and _tables(live) == {"speaker_profiles", "voice_samples"}   # next open


def test_a_restored_snapshot_is_retired_again_without_archiving_a_row_twice(live):
    """The voice-profile sanitizer can restore a whole-file snapshot taken
    before the retirement -- the old tables come back with it."""
    _legacy(live, rows=2)
    la.retire(live)
    con = sqlite3.connect(str(live))                      # the snapshot's table: old rows + one newer
    con.execute("CREATE TABLE conversation_history (id TEXT PRIMARY KEY, body TEXT, data BLOB, extra TEXT)")
    con.executemany("INSERT INTO conversation_history (id, body, data) VALUES (?, ?, ?)",
                    [("conversation_history-0", "x" * 400, None), ("conversation_history-9", "late", None)])
    con.commit()
    con.close()

    done = la.retire(live)

    assert done.done and done.dropped == ["conversation_history"]
    assert done.archived == {"conversation_history": 1}                   # only the row the archive lacked
    archived = _rows(la.archive_path(live), "conversation_history")
    assert [r[0] for r in archived] == ["conversation_history-0", "conversation_history-1",
                                        "conversation_history-9"]
    assert "conversation_history" not in _tables(live)


def test_nothing_is_dropped_unless_every_row_is_proven_in_the_archive(live, monkeypatch):
    _legacy(live)
    monkeypatch.setattr(la, "_all_archived", lambda con, table: table != "actions")
    done = la.retire(live)
    assert not done.done and "actions" in done.error and done.dropped == []
    assert set(la.RETIRED_TABLES) <= _tables(live)                         # all still there
    con = sqlite3.connect(str(la.archive_path(live)))
    try:                                                                   # the archive transaction rolled back
        assert {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")} == set()
    finally:
        con.close()


def test_an_archive_that_cannot_be_written_drops_nothing_and_the_voiceprint_opens(live, monkeypatch, tmp_path):
    _legacy(live)
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    monkeypatch.setenv(la.ARCHIVE_ENV, str(blocker / "archive.db"))
    done = la.retire(live)
    assert not done.done and done.dropped == []
    assert set(la.RETIRED_TABLES) | {"speaker_profiles", "voice_samples"} <= _tables(live)


def test_a_reader_holding_the_file_does_not_stop_the_retirement(live, monkeypatch):
    """The live file runs in WAL: a reader mid-transaction (the voice code
    reading a profile) blocks neither the drop nor the compaction."""
    monkeypatch.setenv("JARVIS_LEARNING_BUSY_TIMEOUT_S", "0.2")
    _legacy(live)
    reader = sqlite3.connect(str(live))
    reader.execute("BEGIN")
    reader.execute("SELECT count(*) FROM voice_samples").fetchone()
    try:
        done = la.retire(live)
    finally:
        reader.close()
    assert done.done and set(done.dropped) == set(la.RETIRED_TABLES) and done.compacted


def test_a_compaction_that_could_not_run_runs_at_the_next_open(live, monkeypatch):
    """A writer arriving between the drop and the VACUUM: the dropped tables'
    pages stay free until the next open compacts them."""
    _legacy(live)
    real = la._compact
    monkeypatch.setattr(la, "_compact", lambda con, path: False)
    first = la.retire(live)
    assert first.done and first.dropped and not first.compacted
    monkeypatch.setattr(la, "_compact", real)
    later = la.retire(live)
    assert later.done and later.dropped == [] and later.compacted
    con = sqlite3.connect(str(live))
    try:
        assert con.execute("PRAGMA freelist_count").fetchone()[0] == 0
    finally:
        con.close()
    assert la.retire(live).compacted is False                 # nothing free: nothing to do


def test_no_live_file_is_nothing_to_do(tmp_path):
    done = la.retire(tmp_path / "absent.db")
    assert done.done and done.archive is None and not (tmp_path / "absent_archive.db").exists()


# ---------------------------------------------------------------- the database itself
def test_the_schema_creates_the_voiceprint_and_no_retired_table(tmp_path):
    import aiosqlite
    from backend.intelligence.learning_database import JARVISLearningDatabase

    async def scenario():
        db = await aiosqlite.connect(str(tmp_path / "fresh.db"))
        try:
            ldb = JARVISLearningDatabase(db_path=tmp_path)
            await ldb._create_full_schema(db=db, reconcile=False)
            async with db.execute("SELECT name FROM sqlite_master WHERE type = 'table'") as cur:
                return {r[0] for r in await cur.fetchall()} - {"sqlite_sequence"}
        finally:
            await db.close()
    assert asyncio.run(scenario()) == {"speaker_profiles", "voice_samples"}


def test_opening_the_database_retires_after_the_sanitizer(tmp_path, monkeypatch):
    """After: the sanitizer may have just restored a snapshot holding the old
    tables. Before the connection opens: VACUUM needs the file to itself."""
    from backend.intelligence import learning_database as ldbm
    from backend.voice import voice_profile_sanitizer as vps

    order = []

    async def sanitize(path):
        order.append(("sanitize", path))
    monkeypatch.setattr(vps, "sanitize_at_boot", sanitize)
    monkeypatch.setattr(la, "retire", lambda path: order.append(("retire", path)))

    async def fast(self):
        order.append(("connect", self.sqlite_path))
        self._initialized = True
    monkeypatch.setattr(ldbm.JARVISLearningDatabase, "_initialize_fast_mode", fast)
    ldb = ldbm.JARVISLearningDatabase(db_path=tmp_path)
    asyncio.run(ldb.initialize(fast_mode=True))
    assert [step for step, _ in order] == ["sanitize", "retire", "connect"]
    assert all(path == ldb.sqlite_path for _, path in order)


def test_the_retired_methods_are_gone_and_the_voiceprint_ones_stay():
    from backend.intelligence.learning_database import JARVISLearningDatabase as L
    for gone in ("store_goal", "store_action", "record_interaction", "get_recent_interactions", "learn_preference",
                 "get_preferences", "store_pattern", "store_workspace_usage", "get_learning_metrics",
                 "record_voice_transcription", "flush_pending", "optimize", "_init_chromadb"):
        assert not hasattr(L, gone), gone
    for kept in ("get_or_create_speaker_profile", "record_voice_sample", "get_all_speaker_profiles",
                 "store_voice_sample", "get_voice_samples_for_training", "update_speaker_embedding", "close"):
        assert callable(getattr(L, kept)), kept


def test_the_retired_set_is_every_table_the_old_schema_made_beside_the_voiceprint():
    """Pinned from ``_create_full_schema`` as it stood before 2026-11-15 (25
    tables: these 23 and the two voiceprint tables). A name missing here would
    leave that table in the live biometric file for good."""
    assert sorted(la.RETIRED_TABLES) == sorted([
        "goals", "actions", "patterns", "user_preferences", "goal_action_mappings", "display_patterns",
        "learning_metrics", "pattern_similarity_cache", "context_embeddings", "workspace_usage",
        "app_usage_patterns", "user_workflows", "space_transitions", "behavioral_patterns", "temporal_patterns",
        "proactive_suggestions", "conversation_history", "interaction_corrections", "conversation_embeddings",
        "voice_transcriptions", "acoustic_adaptations", "misheard_queries", "query_retries"])
    assert len(set(la.RETIRED_TABLES)) == len(la.RETIRED_TABLES) == 23
    assert not {"speaker_profiles", "voice_samples", "speaker_profiles_quarantine", "speaker_profile_flags",
                "_sync_log"} & set(la.RETIRED_TABLES)                    # the voice code's own tables never
