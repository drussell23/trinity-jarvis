"""core.stop_looking: the stop happens first, then a 0600 audit line, then it is said.

Adversarial: settings missing or malformed (the stop still happens), an audit file that cannot be
written (said, never raised), a daemon that is not attached, a resume when nothing was stopped.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
from pathlib import Path
from typing import Any, Dict, List

import pytest

from backend.audio import mac_audio_daemon
from backend.core import capture_gate, event_spine, leases, stop_looking
from backend.hud import ipc_server

GOOD = {"hotkey": "ctrl+option+cmd+escape", "resume_hotkey": "ctrl+option+cmd+return",
        "confirm_line": "Stopped looking.", "resume_line": "Looking again.", "audit_file": "stop_looking.jsonl"}


@pytest.fixture
def world(monkeypatch, tmp_path):
    leases.SIGHT.reset_for_tests()
    capture_gate.reset_for_tests()
    heard: Dict[str, List[Any]] = {"spoken": [], "hud": [], "spine": []}
    audit = tmp_path / "sight" / "stop_looking.jsonl"

    def made(_found: stop_looking.Settings) -> Path:
        audit.parent.mkdir(exist_ok=True)
        return audit

    async def speak(text: str, **_kw: Any) -> bool:
        heard["spoken"].append(text)
        return True

    monkeypatch.setattr(stop_looking, "settings", lambda given=None: stop_looking.Settings(**GOOD))
    monkeypatch.setattr(stop_looking, "audit_path", made)
    monkeypatch.setattr(mac_audio_daemon, "speak", speak)
    monkeypatch.setattr(ipc_server, "publish", lambda kind, data: heard["hud"].append((kind, data)) or 1)
    monkeypatch.setattr(event_spine, "publish", lambda kind, say, **f: heard["spine"].append((kind, say, f)) or True)
    yield heard, audit
    leases.SIGHT.reset_for_tests()


async def _settled() -> None:
    await asyncio.gather(*list(stop_looking._SAYING), return_exceptions=True)


def _lines(path: Path) -> List[Dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


async def test_stop_looking_stops_then_keeps_a_private_line_then_says_so(world) -> None:
    heard, audit = world
    done = await stop_looking.stop_looking(source="hotkey")
    await _settled()
    assert leases.SIGHT.paused == "stop_looking" and done.epoch == 1
    with pytest.raises(capture_gate.CapturePaused):
        capture_gate.screencapture()
    assert stat.S_IMODE(os.stat(audit).st_mode) == 0o600
    [line] = _lines(audit)
    assert line["act"] == "stop" and line["source"] == "hotkey" and line["epoch"] == 1
    assert set(line) >= {"registries", "stopped", "halted", "failures", "elapsed_ms", "at", "pid", "reason"}
    assert heard["spoken"] == ["Stopped looking."]
    assert heard["hud"] == [("sight_stopped", {"epoch": 1, "source": "hotkey", "line": "Stopped looking."})]
    assert [(k, s) for k, s, _ in heard["spine"]] == [("sight.stopped", "Stopped looking.")]


async def test_look_again_resumes_keeps_and_says_once(world) -> None:
    heard, audit = world
    assert await stop_looking.look_again(source="hotkey") is False      # nothing was stopped
    assert not audit.exists() and heard["spoken"] == []
    await stop_looking.stop_looking(source="hotkey")
    assert await stop_looking.look_again(source="voice") is True
    await _settled()
    assert leases.SIGHT.paused is None and capture_gate.screencapture() == "screencapture"
    assert [(l["act"], l["source"]) for l in _lines(audit)] == [("stop", "hotkey"), ("resume", "voice")]
    assert heard["spoken"] == ["Stopped looking.", "Looking again."]
    assert [k for k, _ in heard["hud"]] == ["sight_stopped", "sight_resumed"]
    assert [k for k, _s, _f in heard["spine"]] == ["sight.stopped", "sight.resumed"]


async def test_settings_that_are_missing_still_stop_sight(world, monkeypatch, caplog) -> None:
    heard, audit = world

    def missing(given=None):
        raise ValueError("sight.stop_looking is not declared")
    monkeypatch.setattr(stop_looking, "settings", missing)
    caplog.set_level(logging.ERROR, logger="backend.core.stop_looking")
    await stop_looking.stop_looking(source="hotkey")
    assert leases.SIGHT.paused == "stop_looking"
    assert not audit.exists() and heard["spoken"] == []
    assert any("still stopped" in r.getMessage() for r in caplog.records)


async def test_an_audit_that_cannot_be_kept_is_said_not_raised(world, monkeypatch, caplog) -> None:
    heard, _audit = world

    def broken(_found):
        raise OSError("disk gone")
    monkeypatch.setattr(stop_looking, "audit_path", broken)
    caplog.set_level(logging.ERROR, logger="backend.core.stop_looking")
    await stop_looking.stop_looking(source="hotkey")
    await _settled()
    assert leases.SIGHT.paused == "stop_looking" and heard["spoken"] == ["Stopped looking."]
    assert any("not kept: disk gone" in r.getMessage() for r in caplog.records)


async def test_a_daemon_that_is_not_attached_is_said_in_the_log(world, monkeypatch, caplog) -> None:
    async def absent(text: str, **_kw: Any) -> bool:
        return False
    monkeypatch.setattr(mac_audio_daemon, "speak", absent)
    caplog.set_level(logging.WARNING, logger="backend.core.stop_looking")
    await stop_looking.stop_looking(source="hotkey")
    await _settled()
    assert any("not said aloud" in r.getMessage() for r in caplog.records)


async def test_a_hud_that_raises_never_undoes_the_stop(world, monkeypatch) -> None:
    def broken(kind, data):
        raise RuntimeError("socket gone")
    monkeypatch.setattr(ipc_server, "publish", broken)
    done = await stop_looking.stop_looking(source="hotkey")
    assert leases.SIGHT.paused == "stop_looking" and done.epoch == 1


# -- settings ------------------------------------------------------------------------------------

def test_settings_read_the_policy_shape() -> None:
    found = stop_looking.settings(GOOD)
    assert found == stop_looking.Settings(**GOOD)


def test_a_hotkey_may_be_absent_but_never_blank() -> None:
    without = {k: v for k, v in GOOD.items() if k != "resume_hotkey"}
    assert stop_looking.settings(without).resume_hotkey is None
    with pytest.raises(ValueError, match="resume_hotkey"):
        stop_looking.settings(dict(GOOD, resume_hotkey="  "))


@pytest.mark.parametrize("key", ["confirm_line", "resume_line", "audit_file"])
def test_each_required_setting_is_named_when_missing(key: str) -> None:
    with pytest.raises(ValueError, match=key):
        stop_looking.settings({k: v for k, v in GOOD.items() if k != key})


@pytest.mark.parametrize("name", ["../escape.jsonl", "sub/dir.jsonl", "..", "."])
def test_the_audit_file_is_a_plain_name(name: str) -> None:
    with pytest.raises(ValueError, match="plain file name"):
        stop_looking.settings(dict(GOOD, audit_file=name))


def test_an_undeclared_section_is_named() -> None:
    with pytest.raises(ValueError, match="not declared"):
        stop_looking.settings("not a mapping")  # type: ignore[arg-type]


def test_the_shipped_policy_is_well_formed() -> None:
    from backend.core import policy_file
    found = stop_looking.settings(policy_file.section(stop_looking.SECTION).get(stop_looking.KEY))
    assert found.hotkey and found.confirm_line and found.audit_file


async def test_a_voice_that_fails_is_said_in_the_log_and_the_stop_stands(world, monkeypatch, caplog) -> None:
    async def broken(text: str, **_kw: Any) -> bool:
        raise RuntimeError("speaker gone")
    monkeypatch.setattr(mac_audio_daemon, "speak", broken)
    caplog.set_level(logging.WARNING, logger="backend.core.stop_looking")
    await stop_looking.stop_looking(source="hotkey")
    await _settled()
    assert any("saying it failed: speaker gone" in r.getMessage() for r in caplog.records)
    assert leases.SIGHT.paused == "stop_looking" and not stop_looking._SAYING
