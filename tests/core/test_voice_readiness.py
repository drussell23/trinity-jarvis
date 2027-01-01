"""The checklist's "Voice" line follows the voice (``backend/core/voice_readiness``).

2026-12-27: exercised once at boot, the voice was "not ready" on the
checklist for the whole session, while JARVIS answered aloud.
"""
from __future__ import annotations

import asyncio
import sys
import types

import pytest

from backend.core import flight_check as fc
from backend.core import health_snapshot as hs
from backend.core import policy_file, voice_readiness as vr

FAST = {"retry_first_s": 0.02, "retry_backoff": 2.0, "retry_max_s": 0.08}


@pytest.fixture(autouse=True)
def world(monkeypatch):
    hs.reset_for_tests()
    vr._changed.clear()
    held = {"policy": dict(FAST)}
    monkeypatch.setattr(policy_file, "section", lambda name: dict(held["policy"]) if name == "voice_readiness" else {})
    yield held
    hs.reset_for_tests()
    vr._changed.clear()


async def _never(_limit):
    raise AssertionError("not run")


def _boot_report(status=fc.Status.NO_GO):
    item = fc.Item("voice", "Voice", "my voice", _never, required=True)
    return fc.Report((fc.Result(item, fc.Outcome(status, "no voice engine can render JARVIS's voice"), 3.0),), 3.0)


def _probe(answers, asked):
    async def probe(limit):
        asked.append(asyncio.get_running_loop().time())
        return answers.pop(0) if len(answers) > 1 else answers[0]
    return probe


NO = fc.Outcome(fc.Status.NO_GO, "no voice engine can render JARVIS's voice")
GO = fc.Outcome(fc.Status.GO, "the audio service's voice is ready")


def test_a_voice_that_was_not_ready_at_boot_becomes_ready_on_the_checklist():
    hs.issues(0, 0, 0)
    hs.checked(_boot_report())
    assert hs.current().level == hs.DEGRADED and vr.needs_following(hs.current().report)
    said, asked = [], []
    passed = asyncio.run(vr.follow(_probe([NO, NO, GO], asked), limit=1.0, said=said.append))
    assert passed and said == [GO] and len(asked) == 3
    assert hs.current().level == hs.HEALTHY and hs.current().checklist == "ready"
    assert not vr.needs_following(hs.current().report)


def test_it_is_asked_at_once_when_the_audio_service_says_its_voice_changed(world):
    world["policy"] = {"retry_first_s": 30, "retry_backoff": 2.0, "retry_max_s": 60}     # no retry would come in time
    hs.checked(_boot_report())
    asked = []

    async def go():
        task = asyncio.ensure_future(vr.follow(_probe([GO], asked), limit=1.0))
        await asyncio.sleep(0.05)
        assert not asked, "asked before anything changed and before its wait"
        t0 = asyncio.get_running_loop().time()
        vr.voice_changed()
        passed = await asyncio.wait_for(task, timeout=1.0)
        return passed, asyncio.get_running_loop().time() - t0
    passed, took = asyncio.run(go())
    assert passed and took < 0.05 and hs.current().level == hs.HEALTHY


def test_the_wait_grows_to_its_ceiling_and_a_change_starts_it_over(monkeypatch):
    """Each wait is read where it is asked for, not timed between two probes:
    a busy machine made a 0.08 s wait 0.09 (GitHub's macOS, 2026-12-27)."""
    hs.checked(_boot_report())
    waits, real = [], vr._changed_within

    async def recorded(wait):
        waits.append(wait)
        if len(waits) == 5:
            vr.voice_changed()                                         # the voice changes during the fifth wait
        return await real(wait)
    monkeypatch.setattr(vr, "_changed_within", recorded)
    assert asyncio.run(vr.follow(_probe([NO] * 5 + [GO], []), limit=1.0))
    # 0.02 first, then x2, capped at 0.08; the change starts it over.
    assert waits == [0.02, 0.04, 0.08, 0.08, 0.08, 0.02]


def test_a_probe_that_raises_or_hangs_is_asked_again_not_believed():
    hs.checked(_boot_report())
    calls = []

    async def probe(limit):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("the engine fell over")
        if len(calls) == 2:
            await asyncio.sleep(10)                                     # past its limit
        return GO
    assert asyncio.run(vr.follow(probe, limit=0.05)) and len(calls) == 3
    assert hs.current().level == hs.HEALTHY


def test_a_voice_that_passed_or_was_skipped_is_not_followed():
    assert not vr.needs_following(_boot_report(fc.Status.GO))
    assert not vr.needs_following(_boot_report(fc.Status.SKIPPED))
    assert vr.needs_following(_boot_report(fc.Status.LIMITED))
    assert not vr.needs_following(None) and not vr.needs_following(fc.Report((), 0.0))


@pytest.mark.parametrize("imported_as", ["backend.audio.mac_audio_daemon", "audio.mac_audio_daemon"])
@pytest.mark.parametrize("health, state", [({"state": "ready"}, "ready"), ({"state": "degraded"}, "degraded"),
                                           ({}, ""), (None, "")])
def test_the_audio_services_own_word_is_read_without_starting_it(monkeypatch, imported_as, health, state):
    loop = types.SimpleNamespace(voice_health=health)
    monkeypatch.setitem(sys.modules, imported_as, types.SimpleNamespace(voice_loop=lambda: loop))
    assert vr.daemon_voice_state() == state


def test_no_audio_service_here_is_no_word(monkeypatch):
    for name in ("backend.audio.mac_audio_daemon", "audio.mac_audio_daemon"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    assert vr.daemon_voice_state() == ""


def test_the_checklists_voice_probe_takes_the_audio_services_word(monkeypatch):
    """The service that speaks says it can: that is the voice working (no second engine is asked)."""
    from backend.core import voice_mute
    monkeypatch.setattr(voice_mute, "voice_muted", lambda: False)
    monkeypatch.setattr(vr, "daemon_voice_state", lambda: "ready")
    outcome = asyncio.run(fc._probe_voice(1.0))
    assert outcome.status is fc.Status.GO and outcome.detail == "the audio service's voice is ready"


def test_the_voice_loop_says_when_the_daemons_voice_changes(monkeypatch):
    from backend.audio import mac_voice_loop as mvl
    told = []
    monkeypatch.setattr(vr, "voice_changed", lambda: told.append(1))
    loop = mvl.VoiceLoop.__new__(mvl.VoiceLoop)
    loop.voice_health = {}
    loop._on_voice_health({"health": {"state": "starting"}})
    loop._on_voice_health({"health": {"state": "starting"}})            # said again: no change
    loop._on_voice_health({"health": {"state": "ready", "ended_by": "quiet"}})
    assert len(told) == 2


def test_an_unreadable_policy_still_follows_the_voice(monkeypatch):
    def gone(name):
        raise OSError("no policy")
    monkeypatch.setattr(policy_file, "section", gone)
    assert vr.policy() == {"retry_first_s": 2.0, "retry_backoff": 2.0, "retry_max_s": 60.0}


def test_the_shipped_policy_declares_the_waits():
    import yaml
    from pathlib import Path
    path = Path(__file__).resolve().parents[2] / "backend/core/ouroboros/governance/brain_selection_policy.yaml"
    shipped = yaml.safe_load(path.read_text())
    assert set(shipped["voice_readiness"]) == {"retry_first_s", "retry_backoff", "retry_max_s"}
    assert set(shipped["voice_catalog"]) == {"timeout_s", "retry_first_s", "retry_backoff", "retry_max_s"}


# -- the kernel starts it ------------------------------------------------------------------------------------

def _kernel_method(name):
    import ast
    import textwrap
    from pathlib import Path
    source = (Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text()
    node = next(n for n in ast.walk(ast.parse(source))
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)
    return textwrap.dedent(ast.get_source_segment(source, node))


def test_the_kernel_follows_a_voice_that_did_not_pass_and_only_then(monkeypatch):
    scope, spawned, tracked = {"Any": object}, [], []

    def create_safe_task(coro, name):
        spawned.append(name)
        coro.close()
        return name
    scope["create_safe_task"] = create_safe_task
    exec(compile(_kernel_method("_follow_voice"), "<kernel _follow_voice>", "exec"), scope)   # noqa: S102
    kernel = types.SimpleNamespace(_track_background_task=lambda task, source: tracked.append(source),
                                   logger=types.SimpleNamespace(debug=lambda *a: None))
    passed, failed = _boot_report(fc.Status.GO), _boot_report(fc.Status.NO_GO)
    assert scope["_follow_voice"](kernel, passed) is passed and spawned == []
    assert scope["_follow_voice"](kernel, None) is None and spawned == []      # no checklist ran
    assert scope["_follow_voice"](kernel, failed) is failed
    assert spawned == ["voice_readiness"] and tracked == ["voice_readiness"]
    from pathlib import Path
    kernel_source = (Path(__file__).resolve().parents[2] / "unified_supervisor.py").read_text()
    assert "self._follow_voice(await self._run_flight_check())" in kernel_source

