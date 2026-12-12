"""The boot's voice-profile sweep may never cost the operator their voiceprint.

Operator's requirement (2026-11-15): before the sweep changes the store it
takes an atomic snapshot; the change commits only if every enrolled voiceprint
is intact and valid afterwards, and anything anomalous is undone -- before the
commit by rolling back, after it by restoring the snapshot. Real SQLite files
throughout; nothing here touches the operator's store.
"""
from __future__ import annotations

import asyncio
import os
import sqlite3
import stat
from pathlib import Path

import numpy as np
import pytest

from backend.voice.voice_profile_sanitizer import VoiceProfileSanitizer, sanitize_at_boot

VOICEPRINT = np.linspace(-1.0, 1.0, 192, dtype=np.float32).tobytes()


def _store(path: Path, *, f1: float = 42.91, rate: float = 420.0) -> Path:
    connection = sqlite3.connect(str(path))
    connection.execute("""CREATE TABLE speaker_profiles (
        speaker_id INTEGER PRIMARY KEY, speaker_name TEXT, voiceprint_embedding BLOB,
        pitch_mean_hz REAL, formant_f1_hz REAL, speaking_rate_wpm REAL)""")
    connection.execute("INSERT INTO speaker_profiles VALUES (1, 'Derek J. Russell', ?, 246.85, ?, ?)",
                       (VOICEPRINT, f1, rate))
    connection.commit()
    connection.close()
    return path


def _row(path: Path) -> dict:
    connection = sqlite3.connect(str(path))
    connection.row_factory = sqlite3.Row
    try:
        return dict(connection.execute("SELECT * FROM speaker_profiles").fetchone())
    finally:
        connection.close()


def _tables(path: Path) -> set:
    connection = sqlite3.connect(str(path))
    try:
        return {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        connection.close()


@pytest.fixture(autouse=True)
def _own_snapshot_dir(monkeypatch):
    monkeypatch.delenv("JARVIS_VOICE_PROFILE_SNAPSHOT_DIR", raising=False)
    monkeypatch.delenv("JARVIS_VOICE_PROFILE_PURGE_MODE", raising=False)


def test_a_clean_store_is_neither_snapshotted_nor_written(tmp_path):
    db = _store(tmp_path / "profiles.db", f1=520.0, rate=150.0)
    before = db.stat().st_mtime_ns
    report = VoiceProfileSanitizer(db).run()
    assert not report.changed and report.snapshot is None
    assert db.stat().st_mtime_ns == before
    assert not (tmp_path / "snapshots").exists()


def test_the_impossible_values_go_and_the_voiceprint_stays_byte_for_byte(tmp_path):
    db = _store(tmp_path / "profiles.db")
    report = VoiceProfileSanitizer(db).run()
    assert report.changed and report.rolled_back is None
    row = _row(db)
    assert row["formant_f1_hz"] is None and row["speaking_rate_wpm"] is None
    assert row["pitch_mean_hz"] == pytest.approx(246.85)
    assert bytes(row["voiceprint_embedding"]) == VOICEPRINT


def test_the_snapshot_is_whole_owner_only_and_holds_the_original(tmp_path):
    db = _store(tmp_path / "profiles.db")
    report = VoiceProfileSanitizer(db).run()
    snapshot = Path(report.snapshot)
    assert snapshot.parent == tmp_path / "snapshots"
    assert stat.S_IMODE(snapshot.stat().st_mode) == 0o600
    assert stat.S_IMODE(snapshot.parent.stat().st_mode) == 0o700
    assert not list(snapshot.parent.glob("*.partial"))
    original = _row(snapshot)
    assert original["formant_f1_hz"] == pytest.approx(42.91) and bytes(original["voiceprint_embedding"]) == VOICEPRINT


def test_a_change_that_harms_the_voiceprint_is_rolled_back_before_commit(tmp_path, monkeypatch):
    db = _store(tmp_path / "profiles.db")
    sanitizer = VoiceProfileSanitizer(db)
    real_apply = sanitizer._apply

    def harmful(connection, *args):
        real_apply(connection, *args)
        connection.execute("UPDATE speaker_profiles SET voiceprint_embedding = ? WHERE speaker_id = 1",
                           (np.full(192, np.nan, dtype=np.float32).tobytes(),))

    monkeypatch.setattr(sanitizer, "_apply", harmful)
    report = sanitizer.run()
    assert report.rolled_back and "before commit" in report.rolled_back and not report.changed
    row = _row(db)
    assert row["formant_f1_hz"] == pytest.approx(42.91)                  # nothing changed
    assert bytes(row["voiceprint_embedding"]) == VOICEPRINT
    assert "speaker_profiles_quarantine" not in _tables(db)             # the DDL was undone too


def test_purging_a_usable_voiceprint_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_PROFILE_PURGE_MODE", "row")
    db = _store(tmp_path / "profiles.db")
    report = VoiceProfileSanitizer(db).run()
    assert report.rolled_back and "gone or no longer usable" in report.rolled_back
    assert bytes(_row(db)["voiceprint_embedding"]) == VOICEPRINT


def test_an_anomaly_found_after_commit_restores_the_snapshot(tmp_path, monkeypatch):
    db = _store(tmp_path / "profiles.db")
    sanitizer = VoiceProfileSanitizer(db)
    monkeypatch.setattr(sanitizer, "_verify_committed", lambda before: "the committed file disagrees")
    report = sanitizer.run()
    assert report.rolled_back and "snapshot restored" in report.rolled_back
    row = _row(db)
    assert row["formant_f1_hz"] == pytest.approx(42.91) and row["speaking_rate_wpm"] == pytest.approx(420.0)
    assert bytes(row["voiceprint_embedding"]) == VOICEPRINT


def test_snapshots_are_pruned_to_the_configured_count(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_PROFILE_SNAPSHOTS_KEEP", "2")
    db = _store(tmp_path / "profiles.db")
    directory = tmp_path / "snapshots"
    directory.mkdir()
    for n in range(4):
        old = directory / f"profiles.2026010{n}T000000.1.sqlite"
        old.write_bytes(b"")
        os.utime(old, (n, n))
    VoiceProfileSanitizer(db).run()
    assert len(list(directory.glob("profiles.*.sqlite"))) == 2


def test_the_boot_entry_reports_and_never_raises(tmp_path, monkeypatch):
    monkeypatch.setenv("JARVIS_VOICE_PROFILE_SANITIZE_ENABLED", "true")
    db = _store(tmp_path / "profiles.db")
    report = asyncio.run(sanitize_at_boot(db))
    assert report is not None and report.changed
    assert asyncio.run(sanitize_at_boot(tmp_path / "absent.db")).skipped_reason


def test_the_stores_owner_cleans_it_before_reading_a_profile():
    src = (Path(__file__).resolve().parents[2] / "backend/intelligence/learning_database.py").read_text()
    init = src[src.index("    async def initialize(self, fast_mode: bool = False):"):]
    init = init[:init.index("    async def _initialize_fast_mode(self):")]
    assert init.index("await sanitize_at_boot(self.sqlite_path)") < init.index("await self._initialize_fast_mode()")
