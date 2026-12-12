"""A voice check's audio and words are never kept (live 2026-11-28: the legacy
sample store held 1,064 clips -- 171 MB of every voice check, whoever was in
the room, with the command spoken -- in a world-readable database, and the
verifier can read that store back into the print).

* ``learning_database.kept_voice_sample``: a sample's audio and words are
  written only for an enrollment the operator started (``keep_audio``); every
  other caller keeps the numbers.
* The verifier records each check as numbers (``_record_sample_metrics``) --
  no audio, no words, nothing toward a voiceprint.
* Only the enrollment modules ask to keep audio (an AST guard).
* The turn trace keeps no words of a turn whose speaker was not let through.
"""
from __future__ import annotations

import ast
import asyncio
import subprocess
import types
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.intelligence import learning_database as ld

REPO = Path(__file__).resolve().parents[2]
AUDIO = b"RIFF" + b"\x01\x02" * 400
WORDS = "private room words"


# -- what is kept --------------------------------------------------------------------------------------------

def test_only_an_enrollment_keeps_audio_and_words():
    assert ld.kept_voice_sample(AUDIO, WORDS, keep_audio=True) == (AUDIO, WORDS)
    assert ld.kept_voice_sample(AUDIO, WORDS, keep_audio=False) == (None, None)


class _Cursor:
    def __init__(self, sink, row=(1,)):
        self.sink, self.row, self.lastrowid = sink, row, 41

    async def execute(self, sql, params=()):
        self.sink.append((" ".join(sql.split()), params))

    async def fetchone(self):
        return self.row

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class _DB:
    """A local (SQLite-shaped) handle: records every statement and its parameters."""

    def __init__(self):
        self.sent: List[Any] = []

    def execute(self, sql, params=()):
        self.sent.append((" ".join(sql.split()), params))
        return _Cursor(self.sent)

    def cursor(self):
        return _Cursor(self.sent)

    async def commit(self):
        return None


def _store_self(cloud: bool = False):
    s = ld.JARVISLearningDatabase.__new__(ld.JARVISLearningDatabase)
    s.__dict__.update(cloud_adapter=None, db=_DB())
    return s


def _inserted(db: _DB) -> List[tuple]:
    return [p for sql, p in db.sent if sql.startswith("INSERT INTO voice_samples")]


@pytest.mark.parametrize("cloud", [False, True])
@pytest.mark.parametrize("keep", [False, True])
def test_a_stored_sample_keeps_audio_command_and_words_only_for_an_enrollment(monkeypatch, cloud, keep):
    # The handle's schema is a property of the handle (``_is_cloud_db``): set as the cloud's or the local's.
    monkeypatch.setattr(ld.JARVISLearningDatabase, "_is_cloud_db", property(lambda self: cloud))
    s = _store_self(cloud)
    asyncio.run(ld.JARVISLearningDatabase.store_voice_sample(
        s, speaker_name="Owner", audio_data=AUDIO, confidence=0.1, verified=False, command="unlock_screen",
        transcription=WORDS, metadata={"duration_ms": 900}, keep_audio=keep))
    (params,) = _inserted(s.db)
    assert (AUDIO in params) is keep and (WORDS in params) is keep
    if cloud:
        assert ("unlock_screen" in params) is keep
    else:
        assert any(isinstance(p, str) and len(p) == 64 for p in params)          # the hash is always kept


def test_a_stored_sample_keeps_nothing_by_default():
    s = _store_self()
    asyncio.run(ld.JARVISLearningDatabase.store_voice_sample(s, speaker_name="Owner", audio_data=AUDIO,
                                                       transcription=WORDS))
    (params,) = _inserted(s.db)
    assert AUDIO not in params and WORDS not in params


@pytest.mark.parametrize("keep", [False, True])
def test_a_recorded_sample_keeps_audio_and_words_only_for_an_enrollment(monkeypatch, keep):
    s = ld.JARVISLearningDatabase.__new__(ld.JARVISLearningDatabase)
    s.__dict__.update(db=_DB())

    async def speaker(name):
        return 1
    s.get_or_create_speaker_profile = speaker
    import builtins
    real_import = builtins.__import__

    def no_librosa(name, *a, **k):
        if name == "librosa":
            raise ImportError("not here")
        return real_import(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", no_librosa)
    asyncio.run(ld.JARVISLearningDatabase.record_voice_sample(s, "Owner", AUDIO, WORDS, 900.0, keep_audio=keep))
    (params,) = _inserted(s.db)
    assert (AUDIO in params) is keep and (WORDS in params) is keep
    assert params[1] and len(params[1]) == 16                                     # the hash is always kept


# -- the verifier --------------------------------------------------------------------------------------------

def test_a_voice_check_is_recorded_as_numbers_only(monkeypatch):
    from backend.voice import speaker_verification_service as svs
    seen: Dict[str, Any] = {}

    class Metrics:
        async def record_voice_sample(self, **kw):
            seen.update(kw)
    import sys
    fake = types.ModuleType("voice_unlock.metrics_database")
    fake.get_metrics_database = lambda: Metrics()
    monkeypatch.setitem(sys.modules, "voice_unlock.metrics_database", fake)
    s = svs.SpeakerVerificationService.__new__(svs.SpeakerVerificationService)

    async def quality(_audio):
        return 0.8
    s._calculate_audio_quality = quality
    s._estimate_snr = lambda _a: 21.0
    asyncio.run(s._record_sample_metrics("Owner", b"\x00\x01" * 400, 0.12, False, "quiet"))
    assert seen["confidence"] == 0.12 and seen["was_verified"] is False and seen["snr_db"] == 21.0
    assert seen["added_to_profile"] is False and seen["rejection_reason"] == "low_confidence"
    assert not any(isinstance(v, (bytes, bytearray)) for v in seen.values())       # no audio
    asyncio.run(s._record_sample_metrics("Owner", b"\x00\x01" * 400, 0.9, True))
    assert seen["rejection_reason"] is None and seen["environment_type"] == "unknown"
    assert seen["added_to_profile"] is False                                       # a passing check adds nothing either


def test_a_check_with_no_audio_reports_no_measured_snr(monkeypatch):
    from backend.voice import speaker_verification_service as svs
    seen: Dict[str, Any] = {}

    class Metrics:
        async def record_voice_sample(self, **kw):
            seen.update(kw)
    import sys
    fake = types.ModuleType("voice_unlock.metrics_database")
    fake.get_metrics_database = lambda: Metrics()
    monkeypatch.setitem(sys.modules, "voice_unlock.metrics_database", fake)
    s = svs.SpeakerVerificationService.__new__(svs.SpeakerVerificationService)

    async def q(_audio):
        return 0.0
    s._calculate_audio_quality = q

    def measured(_a):
        raise AssertionError("an SNR measured from no audio")
    s._estimate_snr = measured
    asyncio.run(s._record_sample_metrics("Owner", b"", 0.0, False))
    assert seen["snr_db"] == 15.0


def test_a_metrics_fault_never_reaches_the_check(monkeypatch):
    from backend.voice import speaker_verification_service as svs
    s = svs.SpeakerVerificationService.__new__(svs.SpeakerVerificationService)

    async def broken(_audio):
        raise RuntimeError("no quality")
    s._calculate_audio_quality = broken
    asyncio.run(s._record_sample_metrics("Owner", b"", 0.5, True))                # no raise


@pytest.mark.parametrize("quality,confidence,reason", [(0.3, 0.9, "low_quality"), (0.9, 0.3, "low_confidence"),
                                                       (0.9, 0.7, "not_verified")])
def test_why_a_check_did_not_verify_is_said(monkeypatch, quality, confidence, reason):
    from backend.voice import speaker_verification_service as svs
    seen: Dict[str, Any] = {}

    class Metrics:
        async def record_voice_sample(self, **kw):
            seen.update(kw)
    import sys
    fake = types.ModuleType("voice_unlock.metrics_database")
    fake.get_metrics_database = lambda: Metrics()
    monkeypatch.setitem(sys.modules, "voice_unlock.metrics_database", fake)
    s = svs.SpeakerVerificationService.__new__(svs.SpeakerVerificationService)

    async def q(_audio):
        return quality
    s._calculate_audio_quality = q
    s._estimate_snr = lambda _a: 10.0
    asyncio.run(s._record_sample_metrics("Owner", b"\x00\x01" * 10, confidence, False))
    assert seen["rejection_reason"] == reason


def test_the_check_records_metrics_and_never_stores_its_sample():
    source = (REPO / "backend/voice/speaker_verification_service.py").read_text(encoding="utf-8")
    assert "self._record_sample_metrics(" in source
    assert "store_voice_sample(" not in source and "_store_voice_sample_async" not in source


# -- only an enrollment keeps audio ------------------------------------------------------------------------

#: The modules that may ask to keep a voice sample's audio: an enrollment the
#: operator starts, whose samples are the owner's own.
ENROLLMENTS = {"backend/voice/voiceprint_enrollment.py", "backend/voice/enroll_voice.py"}


def _tracked_python() -> List[str]:
    out = subprocess.run(["git", "ls-files", "-z", "backend"], cwd=REPO, capture_output=True, check=True)
    return [p for p in out.stdout.decode().split("\0") if p.endswith(".py")]


def test_only_an_enrollment_asks_to_keep_a_samples_audio():
    found = []
    for rel in _tracked_python():
        try:
            tree = ast.parse((REPO / rel).read_text(encoding="utf-8", errors="replace"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            called = getattr(getattr(node, "func", None), "attr", "") if isinstance(node, ast.Call) else ""
            if called in ("store_voice_sample", "record_voice_sample"):
                for kw in node.keywords:
                    if kw.arg == "keep_audio" and not (isinstance(kw.value, ast.Constant) and kw.value.value is False):
                        found.append(rel)
    assert set(found) == ENROLLMENTS, sorted(set(found))


# -- the trace -------------------------------------------------------------------------------------------------

def test_a_turn_whose_speaker_was_not_let_through_keeps_no_words():
    from backend.core import turn_trace as tt
    entry = tt._Turn(turn_id="t1", text="jarvis do it", started=0.0, wall=0.0)
    for action in ("ask_again", "drop"):
        entry.outcome = tt.speaker_not_admitted(action)
        assert entry.outcome == f"speaker_{action}" and tt.as_record(entry)["text"] == ""
    for outcome in ("answered", "interrupted", "cancelled", "failed: X", ""):
        entry.outcome = outcome
        assert tt.as_record(entry)["text"] == "jarvis do it"
    assert tt.words_kept(None) and not tt.words_kept("speaker_drop")


def test_the_voice_loop_names_its_not_admitted_outcome_through_the_trace():
    source = (REPO / "backend/audio/mac_voice_loop.py").read_text(encoding="utf-8")
    assert "turn_trace.set_outcome(turn_trace.speaker_not_admitted(action))" in source
