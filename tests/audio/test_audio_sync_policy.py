"""Restarting both microphone copies, as the backend has its part in it (the
judgements are JARVIS-Apple ``AudioSync.swift``'s).

* Every number under ``audio_frontend.audio_sync`` reaches the daemon by a name
  its config reads, and none is left in the policy unread.
* The daemon asks before it restarts; only a loop in which nobody is speaking,
  being checked, answered or about to answer says yes.
* A step of the delay is logged with what happened around it, numbers only.
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.audio import mac_audio_daemon as mad
from backend.audio import mac_audio_link as mal
from backend.audio import mac_voice_loop as mvl
from backend.core import policy_file
from tests.audio.test_every_turn_judged import Proc, Voice, settle, turn, world

REPO = Path(__file__).resolve().parents[2]
SWIFT = REPO / "JARVIS-Apple/JARVISKit/Sources/JARVISAudio"


def test_every_number_reaches_the_daemon() -> None:
    asked = policy_file.section("audio_frontend")["audio_sync"]
    env = mad.frontend_env()
    assert len(asked) == 13
    for name, value in asked.items():
        assert float(env[mad.FRONTEND_ENV[f"audio_sync.{name}"]]) == value, name


def test_the_daemon_reads_exactly_the_names_it_is_sent() -> None:
    swift = (SWIFT / "AudioSync.swift").read_text(encoding="utf-8")
    read = {f"JARVIS_AUDIOD_SYNC_{name}" for name in re.findall(r'\("([A-Z_]+)", \\\.', swift)}
    assert read == {env for name, env in mad.FRONTEND_ENV.items() if name.startswith("audio_sync.")} and len(read) == 13
    assert r'"JARVIS_AUDIOD_SYNC_\(name)"' in (SWIFT / "AudioDaemonConfig.swift").read_text(encoding="utf-8")


def test_the_shipped_wait_covers_the_worst_delay_seen() -> None:
    """555 ms, live 2027-01-01: under the fixed 500 ms bound its voice checks would have been lost."""
    s = policy_file.section("audio_frontend")["audio_sync"]
    assert min(s["turn_wait_hard_cap_ms"], s["turn_wait_base_ms"] + 555.4 + s["turn_wait_margin_ms"]) > 555.4 + s["cleared_tol_ms"]
    assert s["turn_wait_base_ms"] + s["turn_wait_margin_ms"] < s["turn_wait_hard_cap_ms"]


def _asked(monkeypatch: pytest.MonkeyPatch, state: Any, payload: Dict[str, Any]) -> List[tuple]:
    answers: List[tuple] = []

    async def go() -> None:
        vl, _ = world(monkeypatch, Voice("verified", 0.95), Proc())

        async def reply(ask_id: str, quiet: bool, why: str) -> bool:
            answers.append((ask_id, quiet, why))
            return True
        vl.restart_reply = reply
        state(vl)
        await vl.handle("audio_restart_ask", payload)
        await settle(3)
    asyncio.run(go())
    return answers


@pytest.mark.parametrize("state, why", [
    (lambda vl: vl._hearing.update(u1=time.monotonic()), "hearing the user"),
    (lambda vl: vl._running.add("c1"), "a spoken command is running"),
    (lambda vl: vl._speaking.add("c1"), "JARVIS is speaking"),
    (lambda vl: vl._open_followup(), "a reply may follow"),
    (lambda vl: vl._judging.add("u1"), "a turn is being judged"),
])
def test_no_restart_while_anything_is_under_way(state: Any, why: str, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _asked(monkeypatch, state, {"ask_id": "a1"}) == [("a1", False, why)]


def test_a_quiet_loop_says_yes(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _asked(monkeypatch, lambda vl: None, {"ask_id": "a2"}) == [("a2", True, "")]


def test_a_question_without_its_id_is_not_answered(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _asked(monkeypatch, lambda vl: None, {}) == []


def test_a_loop_with_nobody_to_answer_to_does_not_fail(monkeypatch: pytest.MonkeyPatch) -> None:
    async def go() -> None:
        vl, _ = world(monkeypatch, Voice("verified", 0.95), Proc())
        await vl.handle("audio_restart_ask", {"ask_id": "a3"})
    asyncio.run(go())


@pytest.mark.parametrize("fails", [False, True])
def test_a_turn_is_judged_until_its_handling_ends(fails: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """From the turn's end to the command's start nothing else says that a voice is being checked."""
    async def go() -> None:
        vl, _ = world(monkeypatch, Voice("verified", 0.95), Proc())
        release = asyncio.Event()

        async def judged(*_a: Any, **_k: Any) -> None:
            await release.wait()
            if fails:
                raise RuntimeError("a fault in the turn")
        monkeypatch.setattr(vl, "_on_turn", judged)
        await turn(vl, "u1", "jarvis hello", audio=False)
        assert vl.restart_blocked() == "a turn is being judged"
        await settle(2)
        assert vl.restart_blocked() == "a turn is being judged"
        release.set()
        await settle(2)
        assert vl.restart_blocked() == ""
    asyncio.run(go())


def test_the_answer_goes_back_over_the_link() -> None:
    async def go() -> List[Dict[str, Any]]:
        sent: List[Dict[str, Any]] = []
        link = mal.AudioDaemonLink()

        async def send(frame: Dict[str, Any], *_a: Any) -> bool:
            sent.append(frame)
            return True
        link.send = send  # type: ignore[assignment, method-assign]
        assert await link.audio_restart_reply("a1", False, "JARVIS is speaking")
        return sent
    assert asyncio.run(go()) == [{"type": "audio_restart_reply", "ask_id": "a1", "quiet": False,
                                  "why": "JARVIS is speaking"}]


STEP = {"from_ms": 43.4, "to_ms": 107.3, "since_ms": 81000.0, "events": [
    {"kind": "overload", "detail": "input", "ago_ms": 400.0}, {"kind": "echo_arrival", "raw_ms": 91.5, "ago_ms": 9000.0}]}


def test_a_step_is_logged_with_what_happened_around_it(monkeypatch: pytest.MonkeyPatch,
                                                       caplog: pytest.LogCaptureFixture) -> None:
    async def go() -> None:
        vl, _ = world(monkeypatch, Voice("verified", 0.95), Proc())
        await vl.handle("raw_feed_step", dict(STEP))
        await vl.handle("echo_arrival", {"raw_ms": 91.5, "raw_psr": 40.0, "processed_ms": None, "processed_psr": None})
    with caplog.at_level(logging.INFO, logger=mvl.logger.name):
        asyncio.run(go())
    said = [(r.levelno, r.getMessage()) for r in caplog.records]
    step = next(m for level, m in said if level == logging.WARNING and "raw feed moved" in m)
    for part in ("from 43.400 to 107.300 ms", "81000.000 ms", "overload input 400.000 ms before",
                 "echo_arrival raw_ms=91.500 9000.000 ms before"):
        assert part in step, part
    assert any("JARVIS's voice reached the raw feed after 91.500 ms (PSR 40.000)" in m and "processed feed after None ms" in m
               for _, m in said)


def test_a_step_nothing_explains_says_so(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING, logger=mvl.logger.name):
        mvl._log_raw_step({"from_ms": 1, "to_ms": 65, "since_ms": 5, "events": []})
    assert caplog.records[-1].getMessage().endswith("nothing was noted")


def test_a_malformed_report_never_faults_the_loop() -> None:
    for log in (mvl._log_raw_step, mvl._log_echo_arrival):
        for bad in ({}, {"events": 3}, {"events": [None, {"kind": 1}]}, None):
            log(bad)  # type: ignore[arg-type]


def test_a_step_is_logged_with_everything_noted_before_it(caplog: pytest.LogCaptureFixture) -> None:
    """The line a step's cause is read from, whole: each thing noted, its numbers and how long before."""
    with caplog.at_level(logging.INFO, logger=mvl.logger.name):
        mvl._ONLY_LOGGED["raw_feed_step"]({"from_ms": 43.3, "to_ms": 107.3, "since_ms": 9000, "events": [
            {"kind": "overload", "detail": "input", "ago_ms": 4000},
            {"kind": "echo_arrival", "raw_ms": 91.5, "processed_ms": 12.5, "ago_ms": 20}, {"kind": "graph_built", "ago_ms": 1}]})
    n = mvl._num
    assert caplog.records[0].getMessage() == (
        f"[VoiceLoop] raw feed moved from {n(43.3)} to {n(107.3)} ms within {n(9000)} ms: overload input {n(4000)} ms before; "
        f"echo_arrival raw_ms={n(91.5)} processed_ms={n(12.5)} {n(20)} ms before; graph_built {n(1)} ms before")


@pytest.mark.parametrize("state, level", [("cleared", logging.INFO), ("followed", logging.WARNING)])
def test_only_a_restart_that_helped_is_no_warning(state: str, level: int, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO, logger=mvl.logger.name):
        mvl._ONLY_LOGGED["raw_feed"]({"state": state, "reason": "restarted_both"})
    assert [r.levelno for r in caplog.records] == [level]
