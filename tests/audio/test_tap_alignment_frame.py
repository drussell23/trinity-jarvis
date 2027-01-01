"""The raw feed's health, as the backend hears of it (the judgements are
JARVIS-Apple ``RawFeed.swift``'s).

* Every number under ``audio_frontend.raw_feed`` reaches the daemon by a name
  its config reads, and none is left in the policy unread.
* ``tap_alignment`` and ``raw_feed`` are events the voice loop handles (numbers
  only); a malformed one never faults the loop.
* A turn whose raw audio never came, or held only the room, says why.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest

from backend.audio import mac_audio_daemon as mad
from backend.audio import mac_voice_loop as mvl

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/AudioDaemonConfig.swift"


RAW_FEED = REPO / "JARVIS-Apple/JARVISKit/Sources/JARVISAudio/RawFeed.swift"


def _numbers(section: dict, before: str = "") -> dict:
    """The section's numbers by their dotted names."""
    out: dict = {}
    for key, value in section.items():
        out.update(_numbers(value, f"{before}{key}.") if isinstance(value, dict) else {before + key: value})
    return out


def test_every_raw_feed_number_reaches_the_daemon() -> None:
    from backend.core import policy_file
    asked = _numbers(policy_file.section("audio_frontend")["raw_feed"], "raw_feed.")
    assert len(asked) == 16
    env = mad.frontend_env()
    for name, value in asked.items():
        assert float(env[mad.FRONTEND_ENV[name]]) == value, name


def test_the_daemon_reads_exactly_the_names_it_is_sent() -> None:
    swift, config = RAW_FEED.read_text(encoding="utf-8"), CONFIG.read_text(encoding="utf-8")
    kinds = re.search(r"var transportMaxMs: .*= \[(.*)\]", swift)
    assert kinds is not None
    read = {f"JARVIS_AUDIOD_RAW_FEED_{name}" for name in re.findall(r'\("([A-Z_]+)", \\\.', swift)}
    read |= {f"JARVIS_AUDIOD_RAW_FEED_MAX_{kind.upper()}_MS" for kind in re.findall(r'"(\w+)":', kinds.group(1))}
    assert read == {env for name, env in mad.FRONTEND_ENV.items() if name.startswith("raw_feed.")} and len(read) == 16
    assert r'"JARVIS_AUDIOD_RAW_FEED_\(name)"' in config and r'"JARVIS_AUDIOD_RAW_FEED_MAX_\(name.uppercased())_MS"' in config
    assert '"JARVIS_AUDIOD_TAP_ALIGNMENT_MIN_PSR"' in config


def test_the_reports_are_events_the_loop_handles() -> None:
    assert {"tap_alignment", "raw_feed", "raw_feed_step", "echo_arrival", "audio_restart_ask"} <= set(mvl.EVENTS)


CLOCK = {"deliveries": 900, "frames": 480, "age_ms": 85.5, "oldest_ms": 149.25, "queued_frames": 4104, "missing_frames": 7}
FRAME = {"type": "tap_alignment", "route": "uid-in|bluetooth|uid-out|bluetooth|24000|24000", "alignment_ms": 43.25,
         "baseline_ms": -20.75, "residual_ms": 64.0, "psr": 77.2, "prior_ms": 4.5, "raw": CLOCK,
         "processed": dict(CLOCK, age_ms=10.0, queued_frames=480)}
FAULT = {"type": "raw_feed", "state": "restarting", "reason": "drifted", "lag_ms": 107.25, "baseline_ms": -20.75,
         "limit_ms": 120.0}


def test_a_measurement_says_where_the_delay_builds_up(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=mvl.logger.name):
        mvl._log_tap_alignment(FRAME)
    said = caplog.records[-1].getMessage()
    for part in ("43.250 ms behind", "started at -20.750", "moved it 64.000 ms at PSR 77.200",
                 "raw waited 85.500 ms (most 149.250), 4104 frames queued, 7 missing of 900 deliveries",
                 "processed waited 10.000 ms"):
        assert part in said, part


@pytest.mark.parametrize("frame, said", [
    (FAULT, "raw feed restarting (drifted): lag_ms 107.250, baseline_ms -20.750, limit_ms 120.000"),
    ({"state": "degraded", "reason": "stalled", "silent_ms": None, "retry_in_ms": 540000.0},
     "raw feed degraded (stalled): retry_in_ms 540000.000"),
    ({"state": "waiting", "reason": "stalled"}, "raw feed waiting (stalled): -")])
def test_a_raw_feed_fault_is_a_warning_with_its_numbers(frame: dict, said: str, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=mvl.logger.name):
        mvl._log_raw_feed(frame)
    assert caplog.records[-1].getMessage().endswith(said)


@pytest.mark.parametrize("reason, words", [("raw_wait_timeout", "too far behind to wait for"),
                                           ("slice_misaligned", "holds the room, not the speech"),
                                           ("sample_faint", "too faint over the room")])
def test_a_turn_without_its_raw_audio_says_why(reason: str, words: str) -> None:
    assert words in mvl._MISSING_REASONS[reason]


def test_a_malformed_report_never_faults_the_loop(caplog: pytest.LogCaptureFixture) -> None:
    class Bad(dict):
        def get(self, *_a, **_k):
            raise RuntimeError("bad")
    for log in (mvl._log_tap_alignment, mvl._log_raw_feed):
        log(Bad())                                                                  # no raise
        log({})
    with caplog.at_level(logging.INFO, logger=mvl.logger.name):
        mvl._log_tap_alignment({"alignment_ms": 1.0})                               # an older daemon: no clocks
    assert "1.000 ms behind" in caplog.records[-1].getMessage()


def test_a_whole_number_reaches_the_daemon_as_one(monkeypatch: pytest.MonkeyPatch) -> None:
    """The daemon parses a count with Int("..."): "3.0" was rejected for its default."""
    from backend.core import policy_file
    monkeypatch.setattr(policy_file, "section", lambda name: {"raw_feed": {"restart_max_per_window": 4}, "vad_margin": 0.25,
                                                              "boundary_ms": 30.0, "near_field_db": True})
    env = mad.frontend_env()
    assert env["JARVIS_AUDIOD_RAW_FEED_RESTART_MAX_PER_WINDOW"] == "4" and env["JARVIS_AUDIOD_VAD_MARGIN"] == "0.25"
    assert env["JARVIS_AUDIOD_BOUNDARY_MS"] == "30.0" and "JARVIS_AUDIOD_NEARFIELD_DB" not in env


def test_the_voice_loop_says_the_frame_it_is_sent(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    import asyncio
    from tests.audio.test_every_turn_judged import Proc, Voice, world

    async def go() -> None:
        vl, _ = world(monkeypatch, Voice("verified", 0.95), Proc())
        with caplog.at_level(logging.INFO, logger=mvl.logger.name):
            await vl.handle("tap_alignment", dict(FRAME))
            await vl.handle("raw_feed", dict(FAULT))
    asyncio.run(go())
    said = [r.getMessage() for r in caplog.records]
    assert any("raw feed is 43.250 ms behind" in s for s in said) and any("raw feed restarting (drifted)" in s for s in said)


@pytest.mark.parametrize("mode", ["observe", "enforce"])
@pytest.mark.parametrize("reason", ["raw_wait_timeout", "slice_misaligned", "sample_faint"])
def test_a_turn_without_its_raw_audio_never_acts(reason: str, mode: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """Even from a voice that would pass: there was nothing to check it by."""
    import asyncio
    from backend.core import voice_gate as vg
    from tests.audio.test_every_turn_judged import Proc, Voice, settle, turn, world
    monkeypatch.setenv("JARVIS_VOICE_GATE_MODE", mode)

    async def go() -> None:
        proc = Proc(acts=True)
        vl, _ = world(monkeypatch, Voice("verified", 0.95), proc)
        await vl.handle("voice_sample_missing", {"utterance_id": "u1", "reason": reason, "raw_behind_ms": 900.0})
        await turn(vl, "u1", "jarvis open my messages", audio=False)
        await settle()
        assert proc.acted == [] and vl.turns[-1]["audio_missing"] == reason
        assert [s["utt"].audio for s in proc.seen] in ([], [None])
    asyncio.run(go())
    vg.reset_voice_gate()


def _sample_lines(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, reason: str, words: str) -> list:
    """(level, message) of each line said of a turn that ended with *words* and no voice sample."""
    import asyncio
    from tests.audio.test_every_turn_judged import Proc, Voice, settle, turn, world

    async def go() -> None:
        vl, _ = world(monkeypatch, Voice("verified", 0.95), Proc())
        await vl.handle("voice_sample_missing", {"utterance_id": "u1", "reason": reason})
        await turn(vl, "u1", words, audio=False)
        await settle()
    with caplog.at_level(logging.INFO, logger=mvl.logger.name):
        asyncio.run(go())
    return [(r.levelno, r.getMessage()) for r in caplog.records if "has no voice sample" in r.getMessage()]


@pytest.mark.parametrize("reason", ["slice_misaligned", "sample_faint"])
def test_a_sound_without_words_is_no_warning(reason: str, monkeypatch: pytest.MonkeyPatch,
                                             caplog: pytest.LogCaptureFixture) -> None:
    """Live 2026-12-31: eleven warnings in seven minutes, not one of them a turn with words."""
    lines = _sample_lines(monkeypatch, caplog, reason, "  ")
    assert [level for level, _ in lines] == [logging.INFO] and reason in lines[0][1]


@pytest.mark.parametrize("reason", ["slice_misaligned", "sample_faint"])
def test_words_nobody_could_be_checked_by_are_a_warning(reason: str, monkeypatch: pytest.MonkeyPatch,
                                                        caplog: pytest.LogCaptureFixture) -> None:
    lines = _sample_lines(monkeypatch, caplog, reason, "jarvis open my messages")
    assert [level for level, _ in lines] == [logging.INFO, logging.WARNING] and "u1" in lines[1][1]


@pytest.mark.parametrize("words", ["", "jarvis open my messages"])
def test_a_tap_that_failed_is_a_warning_at_once_and_once(words: str, monkeypatch: pytest.MonkeyPatch,
                                                        caplog: pytest.LogCaptureFixture) -> None:
    lines = _sample_lines(monkeypatch, caplog, "raw_tap_silent", words)
    assert [level for level, _ in lines] == [logging.WARNING]


def test_a_turn_the_daemon_said_nothing_of_ends_as_any_other(monkeypatch: pytest.MonkeyPatch,
                                                            caplog: pytest.LogCaptureFixture) -> None:
    import asyncio
    from tests.audio.test_every_turn_judged import Proc, Voice, settle, turn, world

    async def go() -> None:
        vl, _ = world(monkeypatch, Voice("verified", 0.95), Proc())
        await turn(vl, "u2", "jarvis open my messages", audio=False)
        await settle()
        assert [t["utterance_id"] for t in vl.turns] == ["u2"]
    with caplog.at_level(logging.INFO, logger=mvl.logger.name):
        asyncio.run(go())
    assert not any("no voice sample" in r.getMessage() for r in caplog.records)
