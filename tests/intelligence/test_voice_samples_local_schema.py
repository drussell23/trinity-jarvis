"""The local voice-sample reader reads the LOCAL schema (2026-11-14: it reused
the cloud column list and failed on every turn -- "no such column:
embedding" -- as the writer had until 2026-08-06)."""
from __future__ import annotations

import asyncio

import aiosqlite

from backend.intelligence.learning_database import JARVISLearningDatabase

_LOCAL_SCHEMA = """
CREATE TABLE speaker_profiles (speaker_id INTEGER PRIMARY KEY, speaker_name TEXT);
CREATE TABLE voice_samples (
    sample_id INTEGER PRIMARY KEY AUTOINCREMENT, speaker_id INTEGER NOT NULL, audio_hash TEXT NOT NULL,
    audio_data BLOB, audio_fingerprint BLOB, mfcc_features BLOB, duration_ms REAL NOT NULL,
    transcription TEXT, pitch_mean REAL, pitch_std REAL, energy_mean REAL,
    recording_timestamp TIMESTAMP NOT NULL, quality_score REAL, background_noise REAL,
    used_for_training BOOLEAN DEFAULT 1);
"""


def test_samples_are_read_from_the_local_schema(tmp_path):
    async def scenario():
        db = await aiosqlite.connect(str(tmp_path / "learning.db"))
        try:
            await db.executescript(_LOCAL_SCHEMA)
            await db.execute("INSERT INTO speaker_profiles VALUES (1, 'speaker_primary'), (2, 'Someone')")
            for sid, when, verified in ((1, "2026-11-14T07:00", 1), (1, "2026-11-14T08:00", 0), (2, "2026-11-14T09:00", 1)):
                await db.execute("INSERT INTO voice_samples (speaker_id, audio_hash, audio_data, duration_ms, "
                                 "recording_timestamp, quality_score, used_for_training) VALUES (?, 'h', ?, 1.0, ?, 0.9, ?)",
                                 (sid, b"wav", when, verified))
            await db.commit()
            ldb = JARVISLearningDatabase.__new__(JARVISLearningDatabase)
            ldb.db = db                                   # a plain SQLite connection: the local schema
            return await ldb.get_voice_samples_for_training("speaker_primary", limit=10)
        finally:
            await db.close()
    samples = asyncio.run(scenario())
    assert [s["timestamp"] for s in samples] == ["2026-11-14T08:00", "2026-11-14T07:00"]      # newest first, his only
    assert [s["verified"] for s in samples] == [False, True]
    assert all(s["embedding"] is None and s["confidence"] is None and s["audio_data"] == b"wav" for s in samples)
